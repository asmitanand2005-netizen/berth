"""Cold starts, split by phase. One start per piece, see pieces.py.

The clock starts when a client sends one request while the GPU is at zero, and stops when
the GPU has answered a client. The CPU answers the first request. Kubernetes rounds its own
times to whole seconds, so the phases it reports can be off by one second.
"""

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from cluster import ROOT, backends, gpu_held_at_zero, gpu_state, kubectl
from pieces import RESULTS, Attempt, Piece
from pieces import main as run_pieces

sys.path.insert(0, str(ROOT / "tests"))
from scale import Traffic, is_cold  # noqa: E402

# Lines of vLLM v0.32.0, in their order. The mock only has the last one.
LOG_MARKS = {
    "first_line": r"\bversion \d+\.\d+",
    "config_read": r"Resolved architecture",
    "engine_process_up": r"Initializing a V1 LLM engine",
    "gpu_worker_up": r"Loading model from scratch",
    "model_built": r"Initializing model took ([\d.]+) seconds",
    "weights_loaded": r"Loading weights took ([\d.]+) seconds",
    "model_loaded": r"Model loading took .*? and ([\d.]+) seconds",
    "compiled": r"torch\.compile took ([\d.]+) s in total",
    # The second form comes with --kv-cache-memory-bytes, which skips the measurement.
    "kv_cache_sized": r"Available KV cache memory|reserved [\d.]+ GiB memory for KV Cache",
    "graphs_captured": r"Graph capturing finished in ([\d.]+) secs",
    "engine_started": r"init engine \(.*?\) took ([\d.]+) s",
    "server_started": r"Application startup complete",
}
# vLLM captures graphs twice. The first time belongs to measuring the memory.
ONLY_AFTER = {"graphs_captured": "kv_cache_sized"}
# Whether vLLM found the compiled model of an earlier pod. The mock says neither.
COMPILED = {
    "loaded": r"Directly load AOT compilation|mock: loaded what an earlier pod compiled",
    "damaged, compiled again": r"Compiling model again due to a load failure",
    "compiled": r"Starting torch\.compile",
}
# With the clean-up it stays under the limit of a piece.
START_LIMIT = 410
CACHE_LINE = " compile cache: "
FILL = "fill-the-cache"
PHASES = {
    "keda_reaction": ("sent", "scaled"),
    "scheduling_and_image": ("scaled", "container_started"),
    "python_imports": ("container_started", "first_line"),
    "read_config": ("first_line", "config_read"),
    "start_engine_process": ("config_read", "engine_process_up"),
    "start_gpu_worker": ("engine_process_up", "gpu_worker_up"),
    "build_model": ("gpu_worker_up", "model_built"),
    "load_weights": ("model_built", "weights_loaded"),
    "finish_model": ("weights_loaded", "model_loaded"),
    "compile": ("model_loaded", "compiled"),
    "measure_memory": ("compiled", "kv_cache_sized"),
    "warm_up_and_capture_graphs": ("kv_cache_sized", "graphs_captured"),
    "finish_engine": ("graphs_captured", "engine_started"),
    "server_start": ("engine_started", "server_started"),
    "warm_up_and_readiness": ("server_started", "ready"),
    "until_the_router_uses_it": ("ready", "gpu_answered"),
}


def epoch(text: str) -> float:
    # Container logs have nanoseconds, Python reads microseconds.
    return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", text)).timestamp()


def read_log(log: str) -> tuple[dict[str, float], dict[str, float]]:
    """When each mark was logged, and the durations that vLLM reports itself."""
    at, took = {}, {}
    for line in log.splitlines():
        stamp, _, text = line.partition(" ")
        for name, pattern in LOG_MARKS.items():
            if name in ONLY_AFTER and ONLY_AFTER[name] not in at:
                continue
            if name not in at and (found := re.search(pattern, text)):
                at[name] = epoch(stamp)
                if found.groups():
                    took[name] = float(found[1])
    return at, took


def compiled_model(log: str) -> str | None:
    return next((name for name, line in COMPILED.items() if re.search(line, log)), None)


def split(at: dict[str, float]) -> dict[str, float | None]:
    """Seconds per phase. A phase without its marks is None, never a guess."""
    return {
        phase: round(at[end] - at[start], 2) if start in at and end in at else None
        for phase, (start, end) in PHASES.items()
    }


def unattributed(total: float, phases: dict[str, float | None]) -> float:
    """What no stage covers, because a log line was missing."""
    return round(total - sum(v for v in phases.values() if v is not None), 2)


def container_use(pod: str) -> dict:
    """What the container used since it started. "stalled": seconds in which something waited."""
    script = "cd /sys/fs/cgroup; cat cpu.stat; echo memory_peak $(cat memory.peak); "
    script += "for r in cpu io memory; do echo $r $(grep some $r.pressure); done; "
    # The peak counts file cache too, which the kernel can drop. These tell them apart, and how
    # often the limit was reached.
    script += "echo memory_limit $(cat memory.max); grep -E '^(anon|file) ' memory.stat; "
    script += "sed 's/^/event_/' memory.events"
    try:
        lines = kubectl("exec", pod, "--", "sh", "-c", script).splitlines()
        found = {line.split()[0]: line.split()[1:] for line in lines if line.strip()}
        stalled = {
            r: round(int(found[r][-1].removeprefix("total=")) / 1e6, 2) if found[r] else None
            for r in ("cpu", "io", "memory")
        }
        return {
            "cpu_s": round(int(found["usage_usec"][0]) / 1e6, 2),
            "memory_peak_bytes": int(found["memory_peak"][0]) if found["memory_peak"] else None,
            "memory_limit_bytes": int(found["memory_limit"][0]),
            "memory_when_ready_bytes": {key: int(found[key][0]) for key in ("anon", "file")},
            "times_at_the_memory_limit": int(found["event_max"][0]),
            "killed_for_memory": int(found["event_oom_kill"][0]),
            "stalled_s": stalled,
        }
    except (RuntimeError, LookupError, ValueError) as error:
        return {"error": repr(error)}  # an extra, so it never fails a start


def quiet() -> bool:
    """At zero, and Prometheus sees no demand that could start the pod."""
    query = urllib.parse.quote("sum(increase(berth_demand_requests_total[1m]))")
    path = "/api/v1/namespaces/monitoring/services/prometheus-server:80/proxy/api/v1/query"
    found = json.loads(kubectl("get", "--raw", f"{path}?query={query}"))["data"]["result"]
    return is_cold(gpu_state()) and bool(found) and float(found[0]["value"][1]) == 0


async def before(*_) -> None:
    # Getting quiet takes about 100 s, and the start then runs in the next call, so that
    # even a slow one has nearly the whole time limit.
    if quiet():
        return
    with gpu_held_at_zero():
        await asyncio.sleep(75)  # until the last demand has left the 60 s window
    await asyncio.sleep(15)
    if not is_cold(gpu_state()):
        raise RuntimeError("the pod woke up without traffic")


def look_at_pod(at: dict[str, float]) -> tuple[dict, dict[str, float], dict]:
    """Adds to `at` what the pod and its log say. Returns the pod, vLLM's own times, the cache."""
    pod = json.loads(kubectl("get", "pods", "-l", "app=vllm", "-o", "json"))["items"][0]
    running = pod["status"]["containerStatuses"][0]["state"]["running"]
    at["container_started"] = epoch(running["startedAt"])
    log = kubectl("logs", pod["metadata"]["name"], "--timestamps")
    marks, took = read_log(log)
    at |= marks
    lines = [line.split("compile cache: ")[1] for line in log.splitlines() if CACHE_LINE in line]
    return pod, took, {"compiled_model": compiled_model(log), "compile_cache": lines}


def failed_start(at: dict[str, float], why: str) -> dict:
    """A start that did not finish still tells how far it got."""
    seconds, took, cache = round(time.time() - at["sent"], 2), {}, {}
    try:
        _, took, cache = look_at_pod(at)
    except (LookupError, TypeError, RuntimeError) as error:
        why += f". Its pod could not be read: {error!r}"
    return {
        "error": why,
        "gave_up_after_s": seconds,
        **cache,
        "phases_s": split(at),
        "reported_by_vllm_s": took,
        "checks": {"the_gpu_became_ready": False},
    }


async def cold_start(attempt: Attempt, _: dict, limit: float = START_LIMIT) -> dict:
    at = {"sent": time.time()}
    async with Traffic(attempt) as traffic:
        first = asyncio.create_task(traffic.ask(4, "wake"))
        while (found := await asyncio.to_thread(gpu_state))["wanted"] != 1:
            if time.time() - at["sent"] > limit:
                return failed_start(at, "KEDA did not start the pod")
            await asyncio.sleep(0.2)
        at["scaled"] = time.time()
        while (found := await asyncio.to_thread(gpu_state))["ready"] != 1:
            if found["wanted"] != 1:
                return failed_start(at, "KEDA removed the pod before it was ready")
            if time.time() - at["sent"] > limit:
                return failed_start(at, f"not ready after {limit} s")
            await asyncio.sleep(0.5)
        at["ready"] = time.time()
        while (last := await traffic.ask(4, "is it the GPU?"))["backends"] != [traffic.gpu]:
            await asyncio.sleep(0.2)
        at["gpu_answered"] = time.time()
        wake = await first
    pod, took, cache = look_at_pod(at)
    total, phases = at["gpu_answered"] - at["sent"], split(at)
    container = pod["status"]["containerStatuses"][0]
    name = pod["metadata"]["name"]
    # Exact words matter: "already present on machine" means the image was cached.
    selector = f"involvedObject.name={name},reason=Pulled"
    events = json.loads(kubectl("get", "events", "--field-selector", selector, "-o", "json"))
    return {
        "total_s": round(total, 2),
        "phases_s": phases,
        "unattributed_s": unattributed(total, phases),
        **cache,
        "container": container_use(pod["metadata"]["name"]),
        "reported_by_vllm_s": took,
        "image": [event["message"] for event in events["items"]],
        "restarts": container["restartCount"],
        "checks": {
            "the_cpu_answered_the_first_request": wake["problem"] is None
            and wake["backends"] == [traffic.cpu],
            "the_gpu_answered_completely": last["problem"] is None,
            "no_container_restarted": container["restartCount"] == 0,
        },
    }


def combine(_: Path, done: dict[str, dict], names: dict) -> dict:
    # Fills the compile cache. Its time is reported, but is not one of the measured starts.
    fill = done.get(FILL)
    done = {name: result for name, result in done.items() if name != FILL}
    # A start that failed has no total. It is listed, and never dropped quietly.
    good = [r for r in done.values() if r["passed"]]

    def spread(values: list[float | None]) -> dict | None:
        known = [v for v in values if v is not None]
        if not known:
            return None
        return {"median": round(statistics.median(known), 2), "worst": max(known), "n": len(known)}

    return {
        "backends": names,
        "starts": len(done),
        "successful": len(good),
        "total_s": spread([r["total_s"] for r in good]),
        "every_total_s": {n: r.get("total_s") for n, r in done.items()},
        "compiled_model": {n: r.get("compiled_model") for n, r in done.items()},
        "not_counted": {
            FILL: {k: fill.get(k) for k in ("total_s", "phases_s", "compiled_model", "passed")}
        }
        if fill
        else {},
        "unattributed_s": spread([r["unattributed_s"] for r in good]),
        "phases_s": {p: spread([r["phases_s"][p] for r in good]) for p in PHASES},
        "not_included": "the start-up of the Studio, the cluster and the image import",
        "checks": {"every_start_succeeded": len(good) == len(done)}
        # Otherwise the run would pass, and say nothing, although the cache never worked.
        | (
            {
                "every_counted_start_loaded_the_cache": all(
                    r.get("compiled_model") == "loaded" for r in done.values()
                )
            }
            if fill
            else {}
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--fill", action="store_true", help="first one start that is not counted")
    parser.add_argument("--out", type=Path, default=RESULTS)
    parser.add_argument("--new", action="store_true", help="do not continue an unfinished run")
    args = parser.parse_args()
    names = backends()
    run_pieces(
        "cold",
        {"count": args.count, "backends": names} | ({"fill": True} if args.fill else {}),
        [
            Piece(name, cold_start, before, 430)
            for name in [FILL] * args.fill + [f"start-{i}" for i in range(1, args.count + 1)]
        ],
        lambda folder, done: combine(folder, done, names),
        new=args.new,
        out=args.out,
    )


if __name__ == "__main__":
    main()
