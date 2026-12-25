"""What the benchmarks and cluster tests share."""

import contextlib
import json
import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = Path(os.environ.get("BERTH_CACHE", Path.home() / "berth-cache"))
PAUSE = "autoscaling.keda.sh/paused-replicas"


def sh(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()


def git(*args: str) -> str:
    return sh("git", "-C", str(ROOT), *args)


def kubectl(*args: str, namespace: str = "berth") -> str:
    env = os.environ | {"KUBECONFIG": str(CACHE / "kubeconfig")}
    command = [str(CACHE / "bin/kubectl"), "-n", namespace, *args]
    done = subprocess.run(command, capture_output=True, text=True, env=env)
    if done.returncode:
        raise RuntimeError(f"kubectl {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


def gpu_state() -> dict:
    """Wanted replicas, ready pods and all pods (including terminating ones)."""
    deployment = json.loads(kubectl("get", "deployment/vllm", "-o", "json"))
    pods = json.loads(kubectl("get", "pods", "-l", "app=vllm", "-o", "json"))["items"]
    return {
        "wanted": deployment["spec"]["replicas"],
        "ready": deployment["status"].get("readyReplicas", 0),
        "pods": len(pods),
        "restarts": sum(
            c["restartCount"] for p in pods for c in p["status"].get("containerStatuses", [])
        ),
    }


@contextlib.contextmanager
def gpu_held_at_zero() -> Iterator[None]:
    """Measure the CPU path alone: KEDA pauses at 0, so requests do not wake the GPU."""
    kubectl("annotate", "scaledobject/vllm", f"{PAUSE}=0", "--overwrite")
    try:
        deadline = time.monotonic() + 700  # the pod may finish a long answer first
        while (state := gpu_state())["wanted"] or state["pods"]:
            if time.monotonic() > deadline:
                raise RuntimeError(f"the GPU pod did not go away: {state}")
            time.sleep(1)
        time.sleep(2)  # the router polls once a second
        yield
    finally:
        kubectl("annotate", "scaledobject/vllm", f"{PAUSE}-")
