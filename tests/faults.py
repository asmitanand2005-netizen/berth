"""Faults on the running cluster, with the mock GPU. New requests must keep working.

  crash     SIGKILL the GPU server while it is streaming, as the OOM killer would
  delete    delete the GPU pod under the same load, with one second of grace
  freeze    stop the GPU server's process without ending it: connections stay open
  start-up  the GPU server exits during start-up, again and again
  keda      KEDA's operator is stopped while the GPU is at zero

One call runs one fault. See bench/pieces.py. A stream that has started cannot move to
another backend, so the streams a kill cuts off are counted, not hidden.
"""

import asyncio
import contextlib
import json
import random
import subprocess
import sys
import time
from pathlib import Path

from scale import Traffic, combine, log, now, state, until, warm

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench"))
from cluster import argo_paused, backends, gpu_held_at_zero, kubectl  # noqa: E402
from pieces import Attempt, Piece  # noqa: E402
from pieces import main as run_pieces  # noqa: E402

STREAMS = 8
SETTLE = 5  # seconds in which a request may still meet the dying pod
IDLE_LIMIT = 30  # GPU_IDLE_SECONDS in deploy/base/router.yaml
OVERLAP = 0.5  # seconds between a client seeing its last byte and the router freeing the slot


@contextlib.asynccontextmanager
async def new_requests(traffic: Traffic, samples: list[dict]):
    """Two clients that keep asking. The CPU takes one at a time, so the other may be refused.

    served() says which refusals are right."""
    stop = asyncio.Event()

    async def worker() -> None:
        while not stop.is_set():
            samples.append(await traffic.ask(24, "new"))
            # Both would otherwise keep in step, and always the same one be refused.
            await asyncio.sleep(random.uniform(0.2, 0.6))

    tasks = [asyncio.create_task(worker()) for _ in range(2)]
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(*tasks)


def served(traffic: Traffic, samples: list[dict], everything: list[dict]) -> dict[str, bool]:
    """Every request was answered in full on the CPU or refused at once, for a good reason."""
    answered = [s for s in samples if s["problem"] is None and s["backends"] == [traffic.cpu]]
    refused = [s for s in samples if traffic.refused(s)]
    on_cpu = [s for s in everything if s["backends"] == [traffic.cpu]]

    def slot_was_taken(sample: dict) -> bool:
        return any(
            s["sent"] <= sample["ended"] and s["ended"] >= sample["sent"] - OVERLAP for s in on_cpu
        )

    return {
        "new_requests_were_answered_from_cpu": bool(answered),
        "the_others_got_a_clean_503": len(answered) + len(refused) == len(samples),
        "refused_only_while_the_cpu_slot_was_taken": all(map(slot_was_taken, refused)),
        "refused_at_once": all(s["ended"] - s["sent"] < 1 for s in refused),
        "none_waited_longer_than_the_idle_limit": all(
            s["ended"] - s["sent"] <= IDLE_LIMIT + 2 for s in samples
        ),
    }


def signal_server(name: str) -> None:
    """To the server itself, not to process 1, which only watches it (gpu_server.py)."""
    script = (
        "set -e; id=$(crictl ps --state Running --label io.kubernetes.container.name=vllm -q); "
        "first=$(crictl inspect -o go-template --template '{{.info.pid}}' $id); "
        f"kill -{name} $(cat /proc/$first/task/$first/children)"
    )
    subprocess.run(["docker", "exec", "k3d-berth-server-0", "sh", "-c", script], check=True)


def delete() -> None:
    kubectl("delete", "pod", "-l", "app=vllm", "--grace-period=1", "--wait=false")


def crash() -> None:
    signal_server("KILL")


def freeze() -> None:
    signal_server("STOP")


def gpu_again(samples: list[dict], after: float, gpu: str) -> float | None:
    """When the first request sent after that time and answered by the GPU was sent."""
    return min(
        (s["sent"] for s in samples if s["sent"] > after and s["backends"] == [gpu]),
        default=None,
    )


async def kill_under_load(traffic: Traffic, kill) -> dict:
    summarise = traffic.summarise
    streams = [asyncio.create_task(traffic.ask(600, "stream")) for _ in range(STREAMS)]
    samples: list[dict] = []
    async with new_requests(traffic, samples):
        await asyncio.sleep(10)
        killed = now()
        await asyncio.to_thread(kill)
        log("the fault is in place")
        cut = await asyncio.gather(*streams)
        # Watch the two clients instead of adding a third, which would only be refused.
        deadline = time.perf_counter() + 300
        while not (back := gpu_again(samples, killed + SETTLE, traffic.gpu)):
            if time.perf_counter() > deadline:
                raise RuntimeError("the GPU did not come back")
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
        "chunks_before_loss": [s["chunks"] for s in cut],
        "new_requests_running_at_the_kill": summarise(
            [s for s in samples if s["sent"] < killed <= s["ended"]]
        ),
        f"new_requests_first_{SETTLE}_s": summarise(early),
        "new_requests_after_that": summarise(late),
        "new_requests_while_down": summarise(down),
        "longest_wait_after_the_fault_s": round(
            max(s["ended"] - max(killed, s["sent"]) for s in everything if s["problem"]), 2
        ),
        "checks": {
            "streams_were_running_on_the_gpu": all(s["backends"] == [traffic.gpu] for s in cut),
            **served(traffic, down, samples),
            "no_new_request_failed_after_that": all(
                s["problem"] is None or traffic.refused(s) for s in late
            ),
        },
    }


async def cpu_only(traffic: Traffic, seconds: float) -> tuple[list[dict], dict[str, bool]]:
    samples: list[dict] = []
    async with new_requests(traffic, samples):
        await asyncio.sleep(seconds)
    return samples, served(traffic, samples, samples)


async def failed_start(traffic: Traffic) -> dict:
    with argo_paused("berth"):
        with gpu_held_at_zero():
            env = [{"name": "START_SECONDS", "value": "broken"}]
            spec = {"containers": [{"name": "vllm", "env": env}]}
            patch = json.dumps({"spec": {"template": {"spec": spec}}})
            kubectl("patch", "deployment/vllm", "-p", patch)
        samples, fine = await cpu_only(traffic, 75)
        pods = json.loads(kubectl("get", "pods", "-l", "app=vllm", "-o", "json"))["items"]
        statuses = [c for p in pods for c in p["status"].get("containerStatuses", [])]
    restored = now()
    await traffic.wake()
    back = now()
    return {
        "restarts": [c["restartCount"] for c in statuses],
        "last_exit_codes": [
            (c["lastState"].get("terminated") or c["state"].get("terminated") or {}).get("exitCode")
            for c in statuses
        ],
        "gpu_back_after_repair_s": round(back - restored, 2),
        "new_requests": traffic.summarise(samples),
        "checks": {
            "the_server_kept_crashing": any(c["restartCount"] >= 2 for c in statuses)
            and not any(c["ready"] for c in statuses),
            **fine,
        },
    }


async def keda_stopped(traffic: Traffic) -> dict:
    with argo_paused("keda"):
        with gpu_held_at_zero():
            kubectl("scale", "deployment/keda-operator", "--replicas=0", namespace="keda")
            wait = ("wait", "pod", "-l", "app=keda-operator", "--for=delete", "--timeout=60s")
            kubectl(*wait, namespace="keda")
        samples, fine = await cpu_only(traffic, 60)
        at_zero = state()
    restored = now()
    await traffic.wake()
    back = now()
    return {
        "gpu_back_after_repair_s": round(back - restored, 2),
        "gpu_during_the_fault": at_zero,
        "new_requests": traffic.summarise(samples),
        "checks": {
            "demand_did_not_start_the_gpu": at_zero["wanted"] == 0,
            **fine,
        },
    }


async def frozen(traffic: Traffic) -> dict:
    """Waiting requests must be given up, and Kubernetes must restart the server."""
    done = await kill_under_load(traffic, freeze)
    done["restarts"] = state()["restarts"]
    done["checks"] |= {
        # Two seconds for the router to act, on top of its limit.
        "nobody_waited_longer_than_the_idle_limit": done["longest_wait_after_the_fault_s"]
        <= IDLE_LIMIT + 2,
        "the_server_was_restarted": done["restarts"] >= 1,
    }
    return done


FAULTS = {
    "crash": lambda traffic: kill_under_load(traffic, crash),
    "delete": lambda traffic: kill_under_load(traffic, delete),
    "freeze": frozen,
    "start-up": failed_start,
    "keda": keda_stopped,
}


def main() -> None:
    names = backends()
    if names["gpu_model"] != "mock-gpu":
        sys.exit("these faults use settings that only the mock GPU has")

    def piece(name: str) -> Piece:
        async def go(attempt: Attempt, _: dict) -> dict:
            async with Traffic(attempt) as traffic:
                result = await FAULTS[name](traffic)
                for bad in (s for s in traffic.samples if s["problem"] and not traffic.refused(s)):
                    log(f"  not completed: {bad}")
            await until(lambda s: s["ready"] == 1, 60, "a healthy GPU pod at the end")
            return result

        # Only the faults that hit a running server need one.
        return Piece(name, go, warm if name in ("crash", "delete", "freeze") else None)

    wanted = [name for name in FAULTS if name in sys.argv[1:]] or list(FAULTS)
    run_pieces(
        "faults",
        {"backends": names, "faults": wanted},
        [piece(name) for name in wanted],
        lambda folder, done: combine(folder, done, names),
        new="--new" in sys.argv,
    )


if __name__ == "__main__":
    main()
