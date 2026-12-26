"""What the benchmarks and cluster tests share."""

import contextlib
import json
import os
import platform
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = Path(os.environ.get("BERTH_CACHE", Path.home() / "berth-cache"))
CPU_FLAGS = ("avx2", "avx512f", "avx512_vnni", "avx512_bf16", "amx_int8", "amx_bf16")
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


def gpu_hardware() -> str | None:
    if not shutil.which("nvidia-smi"):
        return None
    query = "--query-gpu=name,driver_version,memory.total"
    return sh("nvidia-smi", query, "--format=csv,noheader")


def gpu_memory() -> int | None:
    """MiB in use on the GPU, by anyone. None without a GPU."""
    if not gpu_hardware():
        return None
    return int(sh("nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"))


def hardware() -> dict:
    info = Path("/proc/cpuinfo").read_text()
    field = lambda name: next(  # noqa: E731
        line.split(":", 1)[1].strip() for line in info.splitlines() if line.startswith(name)
    )
    flags = field("flags").split()
    return {
        "cpu_model": field("model name"),
        "vcpus": os.cpu_count(),
        "cpu_flags": [f for f in CPU_FLAGS if f in flags],
        "memory_bytes": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"),
        "kernel": platform.release(),
        "gpu": gpu_hardware(),
    }


def backends() -> dict:
    """Which models answer right now, and whether the GPU is real."""
    router = json.loads(kubectl("get", "deployment/router", "-o", "json"))
    env = {e["name"]: e.get("value") for e in _container(router)["env"]}
    image = _container(json.loads(kubectl("get", "deployment/vllm", "-o", "json")))["image"]
    mock = image.startswith("mock-gpu:")
    if mock and gpu_hardware():
        # The known-good node image and BERTH_MACHINE=local both deploy the mock on a T4.
        raise SystemExit("this machine has a GPU, but the cluster runs the mock, not vLLM")
    return {
        "cpu_model": env["CPU_MODEL"],
        "gpu_model": env["GPU_MODEL"],
        "gpu_image": image,
        "gpu": "mock GPU, not a real one" if mock else "real vLLM",
    }


def _container(deployment: dict) -> dict:
    return deployment["spec"]["template"]["spec"]["containers"][0]


def gpu_state() -> dict:
    """Wanted replicas, ready pods and all pods (including terminating ones)."""
    deployment = json.loads(kubectl("get", "deployment/vllm", "-o", "json"))
    pods = json.loads(kubectl("get", "pods", "-l", "app=vllm", "-o", "json"))["items"]
    return {
        "uid": deployment["metadata"]["uid"],
        # Goes up with every change of the spec, so with every scaling too.
        "generation": deployment["metadata"]["generation"],
        "wanted": deployment["spec"]["replicas"],
        "ready": deployment["status"].get("readyReplicas", 0),
        "pods": len(pods),
        "restarts": sum(
            c["restartCount"] for p in pods for c in p["status"].get("containerStatuses", [])
        ),
    }


@contextlib.contextmanager
def gpu_held_at_zero(seconds: float = 700) -> Iterator[None]:
    """Measure the CPU path alone: KEDA pauses at 0, so requests do not wake the GPU.

    If the test is killed, "make studio-up" removes the pause.
    """
    kubectl("annotate", "scaledobject/vllm", f"{PAUSE}=0", "--overwrite")
    try:
        deadline = time.monotonic() + seconds  # the pod may finish a long answer first
        while (state := gpu_state())["wanted"] or state["pods"]:
            if time.monotonic() > deadline:
                raise RuntimeError(f"the GPU pod did not go away: {state}")
            time.sleep(1)
        time.sleep(2)  # the router polls once a second
        yield
    finally:
        kubectl("annotate", "scaledobject/vllm", f"{PAUSE}-")


def _automated(app: str, enabled: bool) -> None:
    change = json.dumps({"spec": {"syncPolicy": {"automated": {"enabled": enabled}}}})
    kubectl("patch", f"application/{app}", "--type=merge", "-p", change, namespace="argocd")


def refresh(app: str) -> dict:
    """Make Argo CD compare Git and the cluster now, and return the fresh status."""
    mark = "argocd.argoproj.io/refresh"
    kubectl("annotate", f"application/{app}", f"{mark}=normal", "--overwrite", namespace="argocd")
    for _ in range(120):
        found = json.loads(kubectl("get", f"application/{app}", "-o", "json", namespace="argocd"))
        if mark not in found["metadata"].get("annotations", {}):
            return found["status"]
        time.sleep(0.5)
    raise RuntimeError(f"Argo CD did not refresh {app}")


@contextlib.contextmanager
def argo_paused(app: str) -> Iterator[None]:
    """Let a test change what Argo CD manages. Afterwards Argo CD puts Git's version back.

    The root goes first, because it would switch the app's syncing on again. If the test
    is killed, "make studio-up" switches the root on, and the root repairs the rest.
    """
    try:
        for name in ("root", app):
            _automated(name, False)
        yield
    finally:
        for name in (app, "root"):
            _automated(name, True)
        deadline = time.monotonic() + 180
        while (status := refresh(app))["sync"]["status"] != "Synced":
            if time.monotonic() > deadline:
                raise RuntimeError(f"Argo CD did not restore {app}: {status['sync']['status']}")
            time.sleep(2)
