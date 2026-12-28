"""Runs the GPU server as its child, so that a stop always works. It is process 1.

vLLM can miss or survive a stop signal while it starts, and then holds the only GPU until
the grace period of 600 s is over (docs/verification/M5-vllm-stuck-while-terminating.txt).
So a server that has never answered is not asked to stop, it is killed: when process 1
ends, the kernel kills everything else in the container.

A server that has answered may have running answers. gpu_probe.py waits for those before
the signal arrives here, and then the server gets time to stop by itself.

It also hands the server the compile cache of an earlier pod, see compile_cache.py.
"""

import signal
import subprocess
import sys
import time

from compile_cache import CompileCache, from_env
from gpu_probe import marked

STOP_SECONDS = 60  # vLLM gives running answers 30 s (--shutdown-timeout)
KILLED = 128 + signal.SIGKILL


def run(command: list[str], cache: CompileCache | None = None) -> int:
    asked = False

    def stop(*_) -> None:
        nonlocal asked
        asked = True

    signal.signal(signal.SIGTERM, stop)
    if cache:
        cache.load()
    server, deadline = subprocess.Popen(command), None
    while True:
        try:
            code = server.wait(0.5)
            if cache and not asked and marked("answered") is None:
                cache.failed()
            return code if code >= 0 else 128 - code
        except subprocess.TimeoutExpired:
            pass
        # The mark also covers a signal that came before this process could handle one.
        if marked("never answered") is not None or (asked and marked("answered") is None):
            print("gpu_server: stopped before the first answer, killing the server", flush=True)
            return KILLED
        if cache and not cache.done and not asked and marked("answered") is not None:
            cache.save()
        if asked and deadline is None:
            deadline = time.monotonic() + STOP_SECONDS
            server.terminate()
        if deadline and time.monotonic() > deadline:
            print(f"gpu_server: still running after {STOP_SECONDS} s, killing it", flush=True)
            return KILLED


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:], from_env()))
