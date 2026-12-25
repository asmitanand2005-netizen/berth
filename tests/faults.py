"""Three faults on the running cluster, with the mock GPU. New requests must keep working.

  crash     SIGKILL the GPU server while it is streaming, as the OOM killer would
  delete    delete the GPU pod under the same load, with one second of grace
  start-up  the GPU server exits during start-up, again and again
  keda      KEDA's operator is stopped while the GPU is at zero

Writes bench/results/<date>-<sha>-faults.json. A stream that has started cannot move to
another backend, so the streams a kill cuts off are counted, not hidden.
"""

import asyncio
import contextlib
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
from scale import CPU_MODEL, GPU_MODEL, ask, log, now, state, summarise, until

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench"))
from cluster import ROOT, argo_paused, git, gpu_held_at_zero, kubectl  # noqa: E402

STREAMS = 8
SETTLE = 5  # seconds in which a request may still meet the dying pod


@contextlib.asynccontextmanager
async def new_requests(client: httpx.AsyncClient, samples: list[dict]):
    """Two clients that keep asking. CPU has two slots, so a refusal would be a fault."""
    stop = asyncio.Event()

    async def worker() -> None:
        while not stop.is_set():
            samples.append(await ask(client, 24, "new"))
            await asyncio.sleep(0.2)

    tasks = [asyncio.create_task(worker()) for _ in range(2)]
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(*tasks)


async def gpu_answers(client: httpx.AsyncClient, seconds: float = 300) -> float:
    """Keep asking until the GPU answers. This also wakes it."""
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        if (await ask(client, 4, "waiting for the GPU"))["backends"] == [GPU_MODEL]:
            return now()
        await asyncio.sleep(1)
    raise SystemExit("the GPU did not come back")


def crash() -> None:
    """Kill the process from the node, because PID 1 ignores SIGKILL from inside."""
    script = (
        "set -e; id=$(crictl ps --state Running --label io.kubernetes.container.name=vllm -q); "
        "kill -9 $(crictl inspect -o go-template --template '{{.info.pid}}' $id)"
    )
    subprocess.run(["docker", "exec", "k3d-berth-server-0", "sh", "-c", script], check=True)


def delete() -> None:
    kubectl("delete", "pod", "-l", "app=vllm", "--grace-period=1", "--wait=false")


def gpu_again(samples: list[dict], after: float) -> float | None:
    """When the first request sent after that time and answered by the GPU was sent."""
    return min(
        (s["sent"] for s in samples if s["sent"] > after and s["backends"] == [GPU_MODEL]),
        default=None,
    )


async def kill_under_load(client: httpx.AsyncClient, kill) -> dict:
    await gpu_answers(client)
    streams = [asyncio.create_task(ask(client, 600, "stream")) for _ in range(STREAMS)]
    samples: list[dict] = []
    async with new_requests(client, samples):
        await asyncio.sleep(10)
        killed = now()
        await asyncio.to_thread(kill)
        log("killed the GPU")
        cut = await asyncio.gather(*streams)
        # Watch the two clients instead of adding a third: CPU has only two slots.
        deadline = time.perf_counter() + 300
        while not (back := gpu_again(samples, killed + SETTLE)):
            if time.perf_counter() > deadline:
                raise SystemExit("the GPU did not come back")
            await asyncio.sleep(0.5)
    everything = [*cut, *samples]
    after = [s for s in samples if s["sent"] >= killed]
    early = [s for s in after if s["sent"] < killed + SETTLE]
    late = [s for s in after if s["sent"] >= killed + SETTLE]
    down = [s for s in late if s["sent"] < back]
    return {
        "killed_at": killed,
        "gpu_back_after_s": round(back - killed, 2),
        "streams_started": len(cut),
        "streams_lost": sum(s["problem"] is not None for s in cut),
        "streams_completed": sum(s["problem"] is None for s in cut),
        "all_requests_lost": sum(
            s["status"] != 503 and s["problem"] is not None for s in everything
        ),
        "tokens_before_loss": [s["tokens"] for s in cut],
        "new_requests_running_at_the_kill": summarise(
            [s for s in samples if s["sent"] < killed <= s["ended"]]
        ),
        f"new_requests_first_{SETTLE}_s": summarise(early),
        "new_requests_after_that": summarise(late),
        "new_requests_while_down": summarise(down),
        "samples": everything,
        "checks": {
            "streams_were_running_on_the_gpu": all(s["backends"] == [GPU_MODEL] for s in cut),
            "new_requests_were_answered_from_cpu": bool(down)
            and all(s["problem"] is None and s["backends"] == [CPU_MODEL] for s in down),
            "no_new_request_failed_after_that": all(s["problem"] is None for s in late),
        },
    }


async def cpu_only(client: httpx.AsyncClient, seconds: float) -> tuple[list[dict], bool]:
    samples: list[dict] = []
    async with new_requests(client, samples):
        await asyncio.sleep(seconds)
    fine = all(s["problem"] is None and s["backends"] == [CPU_MODEL] for s in samples)
    return samples, bool(samples) and fine


async def failed_start(client: httpx.AsyncClient) -> dict:
    with argo_paused("berth"):
        with gpu_held_at_zero():
            env = [{"name": "START_SECONDS", "value": "broken"}]
            spec = {"containers": [{"name": "vllm", "env": env}]}
            patch = json.dumps({"spec": {"template": {"spec": spec}}})
            kubectl("patch", "deployment/vllm", "-p", patch)
        samples, fine = await cpu_only(client, 75)
        pods = json.loads(kubectl("get", "pods", "-l", "app=vllm", "-o", "json"))["items"]
        statuses = [c for p in pods for c in p["status"].get("containerStatuses", [])]
    restored = now()
    back = await gpu_answers(client)
    return {
        "restarts": [c["restartCount"] for c in statuses],
        "last_exit_codes": [
            (c["lastState"].get("terminated") or c["state"].get("terminated") or {}).get("exitCode")
            for c in statuses
        ],
        "gpu_back_after_repair_s": round(back - restored, 2),
        "new_requests": summarise(samples),
        "samples": samples,
        "checks": {
            "the_server_kept_crashing": any(c["restartCount"] >= 2 for c in statuses)
            and not any(c["ready"] for c in statuses),
            "new_requests_were_answered_from_cpu": fine,
        },
    }


async def keda_stopped(client: httpx.AsyncClient) -> dict:
    with argo_paused("keda"):
        with gpu_held_at_zero():
            kubectl("scale", "deployment/keda-operator", "--replicas=0", namespace="keda")
            wait = ("wait", "pod", "-l", "app=keda-operator", "--for=delete", "--timeout=60s")
            kubectl(*wait, namespace="keda")
        samples, fine = await cpu_only(client, 60)
        at_zero = state()
    restored = now()
    back = await gpu_answers(client)
    return {
        "gpu_back_after_repair_s": round(back - restored, 2),
        "gpu_during_the_fault": at_zero,
        "new_requests": summarise(samples),
        "samples": samples,
        "checks": {
            "demand_did_not_start_the_gpu": at_zero["wanted"] == 0,
            "new_requests_were_answered_from_cpu": fine,
        },
    }


async def run(result: dict) -> None:
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8080", timeout=300) as client:
        faults = {
            "crash": lambda: kill_under_load(client, crash),
            "delete": lambda: kill_under_load(client, delete),
            "start-up": lambda: failed_start(client),
            "keda": lambda: keda_stopped(client),
        }
        for name, fault in faults.items():
            log(f"--- {name}")
            done = await fault()
            result["faults"][name] = done
            log(json.dumps({k: v for k, v in done.items() if k != "samples"}, indent=1))
            for bad in (s for s in done["samples"] if s["problem"]):
                log(f"  not completed: {bad}")
        await until(lambda s: s["ready"] == 1, 60, "a healthy GPU pod at the end")


def main() -> None:
    if git("status", "--porcelain", "--untracked-files=no"):
        sys.exit("commit your changes first: a published result must name the code that made it")
    sha = git("rev-parse", "--short", "HEAD")
    started = datetime.now(UTC)
    path = ROOT / f"bench/results/{started:%Y-%m-%dT%H%M}-{sha}-faults.json"
    result: dict = {
        "test": "faults",
        "backend": "mock GPU, not a real one",
        "started": started.isoformat(timespec="seconds"),
        "git_sha": sha,
        "completed": False,
        "faults": {},
    }
    try:
        asyncio.run(run(result))
        result["completed"] = True
    finally:
        path.write_text(json.dumps(result, indent=1) + "\n")
    checks = {f"{n}: {c}": ok for n, f in result["faults"].items() for c, ok in f["checks"].items()}
    log(json.dumps(checks, indent=1))
    print(f"{'PASSED' if all(checks.values()) else 'FAILED'}, wrote {path}")
    sys.exit(not all(checks.values()))


if __name__ == "__main__":
    main()
