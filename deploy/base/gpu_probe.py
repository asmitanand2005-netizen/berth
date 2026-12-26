"""Probes for the GPU server, run by Kubernetes inside its container.

  ready   the server has written at least one real token, and is not draining
  live    it has written tokens since the last check, or can write one now
  drain   leave the Service, then wait for running answers to end. A server that has never
          answered has none, so gpu_server.py kills it at once

vLLM's /health only notices an engine that has died. It stays 200 for one that hangs, so
"live" looks for tokens. A busy server is never given extra work: its counter moves.
"""

import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

URL = "http://127.0.0.1:8000"
STATE = Path("/tmp/gpu-probe")
LEAVE_SECONDS = 10  # readiness fails, the Service drops the pod, the router notices
DRAIN_SECONDS = 500  # with LEAVE_SECONDS, less than the pod's grace period


def call(path: str, timeout: float, body: dict | None = None) -> bytes:
    data = json.dumps(body).encode() if body else None
    request = urllib.request.Request(URL + path, data, {"content-type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return reply.read()


def write_a_token(timeout: float) -> None:
    model = json.loads(call("/v1/models", 5))["data"][0]["id"]
    body = {"model": model, "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 1}
    reply = json.loads(call("/v1/chat/completions", timeout, body))
    if not reply["usage"]["completion_tokens"]:
        raise RuntimeError("the server answered without a token")


def tokens_written() -> float:
    found = re.findall(rb"^vllm:generation_tokens_total\S* (\S+)$", call("/metrics", 5), re.M)
    return sum(map(float, found))


def this_start() -> str:
    """Changes when the container restarts. /tmp can outlive a restart."""
    return Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()[19]


def mark(name: str, value: str = "") -> None:
    STATE.mkdir(exist_ok=True)
    # Other processes read the marks, and must never see half of one.
    temporary = STATE / f"{name}.{os.getpid()}"
    temporary.write_text(f"{this_start()} {value}")
    temporary.replace(STATE / name)


def marked(name: str) -> str | None:
    """The value of a mark made since the container started."""
    try:
        start, value = (STATE / name).read_text().split(" ", 1)
    except FileNotFoundError:
        return None
    return value if start == this_start() else None


def not_draining() -> None:
    if marked("draining") is not None:
        raise RuntimeError("draining")


def ready() -> None:
    not_draining()
    call("/health", 2)
    if marked("answered") is None:
        write_a_token(25)
        mark("answered")
    # Again, after the mark: a server that drain() found without it must never become ready.
    not_draining()


def live() -> None:
    written = tokens_written()
    if marked("written") == str(written):
        write_a_token(20)
        written = tokens_written()
    mark("written", str(written))


def drain() -> None:
    mark("draining")
    if marked("answered") is None:
        mark("never answered")
        return
    time.sleep(LEAVE_SECONDS)
    deadline, errors = time.monotonic() + DRAIN_SECONDS, 0
    while time.monotonic() < deadline and errors < 3:
        try:
            if json.loads(call("/load", 3))["server_load"] == 0:
                return
            errors = 0
        except OSError:
            errors += 1  # frozen or gone: there is nothing to wait for
        time.sleep(1)


if __name__ == "__main__":
    try:
        {"ready": ready, "live": live, "drain": drain}[sys.argv[1]]()
    except Exception as error:
        sys.exit(f"{sys.argv[1]}: {error!r}")  # one line for "kubectl describe"
