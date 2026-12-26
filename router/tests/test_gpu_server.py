"""Process 1 of the GPU pod, with a child that ignores SIGTERM, as vLLM did on the T4."""

import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

BASE = Path(__file__).parents[2] / "deploy/base"
POLITE = "import signal, time; print('up', flush=True); time.sleep(60)"
DEAF = POLITE.replace("print", "signal.signal(15, signal.SIG_IGN); print")


@pytest.fixture
def start(tmp_path):
    """Runs the real script, with the marks and limits of a test."""
    running = []

    def go(child: str, answered: bool, seconds: float = 60) -> subprocess.Popen:
        code = f"""
import sys; sys.path.insert(0, {str(BASE)!r})
from pathlib import Path
import gpu_probe, gpu_server
gpu_probe.STATE = Path({str(tmp_path / "state")!r})
gpu_probe.this_start = lambda: "first"
if {answered}: gpu_probe.mark("answered")
gpu_server.STOP_SECONDS = {seconds}
sys.exit(gpu_server.run([sys.executable, "-c", {child!r}]))
"""
        process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        running.append(process)
        assert process.stdout.readline() == "up\n"
        return process

    yield go
    for process in running:
        process.kill()


def test_a_server_that_never_answered_is_killed_although_it_ignores_the_signal(start):
    process = start(DEAF, answered=False)
    process.send_signal(signal.SIGTERM)
    assert process.wait(3) == 137


def test_the_mark_alone_is_enough_when_the_signal_was_lost(start, tmp_path):
    process = start(DEAF, answered=False)
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state/never answered").write_text("first ")
    assert process.wait(3) == 137


def test_a_server_that_has_answered_is_asked_first_and_killed_later(start):
    process = start(DEAF, answered=True, seconds=2)
    process.send_signal(signal.SIGTERM)
    time.sleep(1.2)
    assert process.poll() is None
    assert process.wait(4) == 137


def test_a_server_that_listens_stops_by_itself(start):
    process = start(POLITE, answered=True)
    process.send_signal(signal.SIGTERM)
    assert process.wait(3) == 128 + signal.SIGTERM


def test_a_crash_ends_the_container_with_the_same_code(start):
    assert start("print('up', flush=True); raise SystemExit(3)", answered=False).wait(3) == 3
