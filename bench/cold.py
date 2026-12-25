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
from datetime import datetime
from pathlib import Path

from cluster import ROOT, backends, gpu_held_at_zero, gpu_state, kubectl
from pieces import RESULTS, Attempt, Piece
from pieces import main as run_pieces

sys.path.insert(0, str(ROOT / "tests"))
from scale import Traffic, is_cold  # noqa: E402

# Lines of vLLM v0.32.0. The mock only has the last one.
LOG_MARKS = {
    "weights_loaded": r"Loading weights took ([\d.]+) seconds",
    "engine_started": r"init engine \(.*?\) took ([\d.]+) s",
    "server_started": r"Application startup complete",
}
PHASES = {
    "keda_reaction": ("sent", "scaled"),
    "scheduling_and_image": ("scaled", "container_started"),
    "imports_and_weights": ("container_started", "weights_loaded"),
    "engine_start": ("weights_loaded", "engine_started"),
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
            if name not in at and (found := re.search(pattern, text)):
                at[name] = epoch(stamp)
                if found.groups():
                    took[name] = float(found[1])
    return at, took


def split(at: dict[str, float]) -> dict[str, float | None]:
    """Seconds per phase. A phase without its marks is None, never a guess."""
    return {
        phase: round(at[end] - at[start], 2) if start in at and end in at else None
        for phase, (start, end) in PHASES.items()
    }


async def before(*_) -> None:
    with gpu_held_at_zero():
        await asyncio.sleep(75)  # until the last demand has left the 60 s window
    await asyncio.sleep(15)
    if not is_cold(gpu_state()):
        raise RuntimeError("the pod woke up without traffic")


async def cold_start(attempt: Attempt, _: dict) -> dict:
    at = {"sent": time.time()}
    async with Traffic(attempt) as traffic:
        first = asyncio.create_task(traffic.ask(4, "wake"))
        while (found := await asyncio.to_thread(gpu_state))["wanted"] != 1:
            await asyncio.sleep(0.2)
        at["scaled"] = time.time()
        while (found := await asyncio.to_thread(gpu_state))["ready"] != 1:
            if found["wanted"] != 1:
                raise RuntimeError("KEDA removed the pod before it was ready")
            await asyncio.sleep(0.5)
        at["ready"] = time.time()
        while (last := await traffic.ask(4, "is it the GPU?"))["backends"] != [traffic.gpu]:
            await asyncio.sleep(0.2)
        at["gpu_answered"] = time.time()
        wake = await first
    pod = json.loads(kubectl("get", "pods", "-l", "app=vllm", "-o", "json"))["items"][0]
    container = pod["status"]["containerStatuses"][0]
    at["container_started"] = epoch(container["state"]["running"]["startedAt"])
    name = pod["metadata"]["name"]
    # Exact words matter: "already present on machine" means the image was cached.
    selector = f"involvedObject.name={name},reason=Pulled"
    events = json.loads(kubectl("get", "events", "--field-selector", selector, "-o", "json"))
    marks, took = read_log(kubectl("logs", name, "--timestamps"))
    at |= marks
    return {
        "total_s": round(at["gpu_answered"] - at["sent"], 2),
        "phases_s": split(at),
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
        "phases_s": {p: spread([r["phases_s"][p] for r in good]) for p in PHASES},
        "not_included": "the start-up of the Studio, the cluster and the image import",
        "checks": {"every_start_succeeded": len(good) == len(done)},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--out", type=Path, default=RESULTS)
    parser.add_argument("--new", action="store_true", help="do not continue an unfinished run")
    args = parser.parse_args()
    names = backends()
    run_pieces(
        "cold",
        {"count": args.count, "backends": names},
        [Piece(f"start-{i}", cold_start, before) for i in range(1, args.count + 1)],
        lambda folder, done: combine(folder, done, names),
        new=args.new,
        out=args.out,
    )


if __name__ == "__main__":
    main()
