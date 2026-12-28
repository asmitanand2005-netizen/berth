"""Process 1 of the GPU pod, with a child that ignores SIGTERM, as vLLM did on the T4."""

import contextlib
import os
import shutil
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


# --- the compile cache --------------------------------------------------------

sys.path.insert(0, str(BASE))
from compile_cache import CompileCache  # noqa: E402


@pytest.fixture
def cache(tmp_path):
    """A new pod every time: an empty private folder and the same disk."""
    (tmp_path / "disk").mkdir()
    pods = iter(range(100))

    def pod() -> CompileCache:
        found = CompileCache(tmp_path / "disk", tmp_path / f"pod-{next(pods)}")
        found.load()
        return found

    return pod


def write(cache: CompileCache, text: str = "graph", name: str = "vllm/hash/index.py") -> None:
    path = cache.private / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_the_next_pod_gets_what_this_one_compiled(cache, capsys):
    first = cache()
    assert not first.loaded
    write(first)
    write(first, "kernel", "triton/k.bin")
    first.save()
    second = cache()
    assert second.loaded
    assert (second.private / "vllm/hash/index.py").read_text() == "graph"
    assert (second.private / "triton/k.bin").read_text() == "kernel"
    before = second.kept.stat().st_mtime_ns
    second.save()
    assert second.kept.stat().st_mtime_ns == before  # nothing new, so nothing written
    assert "nothing new" in capsys.readouterr().out


def damage_half(data: bytes) -> bytes:
    return data[: len(data) // 2]


def damage_one_byte(data: bytes) -> bytes:
    return data[:3000] + bytes([data[3000] ^ 1]) + data[3001:]


@pytest.mark.parametrize("damage", [damage_half, damage_one_byte, lambda _: b"", lambda _: b"x"])
def test_a_damaged_file_is_thrown_away_and_the_server_compiles(cache, damage):
    first = cache()
    write(first)
    first.save()
    first.kept.write_bytes(damage(first.kept.read_bytes()))
    second = cache()
    assert not second.loaded
    assert not second.kept.exists()
    assert not second.files()
    write(second)
    second.save()
    assert cache().loaded


def test_a_pod_killed_while_it_saves_leaves_the_old_file(cache):
    first = cache()
    write(first)
    first.save()
    half = first.kept.with_name("compile-cache.1-1.tmp")
    half.write_bytes(b"half")
    second = cache()
    assert second.loaded
    write(second, "more", "vllm/other")
    second.save()
    assert not half.exists()
    assert set(cache().files()) == {"vllm/hash/index.py", "vllm/other"}


def test_a_full_or_missing_disk_never_stops_the_server(tmp_path, capsys):
    found = CompileCache(tmp_path / "missing", tmp_path / "pod")
    found.load()
    write(found)
    found.save()
    assert "not saved" in capsys.readouterr().out


def served(tmp_path, child: str, answered: bool, stop_after: float | None = None):
    """Runs the real process 1 with a cache and returns its exit code and output."""
    (tmp_path / "disk").mkdir(exist_ok=True)
    code = f"""
import sys; sys.path.insert(0, {str(BASE)!r})
from pathlib import Path
import gpu_probe, gpu_server
from compile_cache import CompileCache
gpu_probe.STATE = Path({str(tmp_path / "state")!r})
gpu_probe.this_start = lambda: "first"
(gpu_probe.STATE / "answered").unlink(missing_ok=True)
if {answered}: gpu_probe.mark("answered")
cache = CompileCache(Path({str(tmp_path / "disk")!r}), Path({str(tmp_path)!r}, "private"))
sys.exit(gpu_server.run([sys.executable, "-c", {child!r}], cache))
"""
    shutil.rmtree(tmp_path / "private", ignore_errors=True)
    process = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, start_new_session=True
    )
    if stop_after:
        time.sleep(stop_after)
        process.send_signal(signal.SIGTERM)
    exit_code = process.wait(20)
    # In a container the kernel does this when process 1 ends.
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    return exit_code, process.communicate()[0]


def server(tmp_path, seconds: float, then: str = "") -> str:
    """Compiles for a moment, in place, as vLLM does. Half of its index stops the next start."""
    index = tmp_path / "private/index"
    return f"""
import pathlib, time
index = pathlib.Path({str(index)!r})
if index.exists() and index.read_text() != "complete": raise SystemExit(1)
index.parent.mkdir(exist_ok=True)
index.write_text("comp"); time.sleep({seconds}); index.write_text("complete")
{then}
"""


def test_only_a_server_that_has_answered_saves(tmp_path):
    kept = tmp_path / "disk/compile-cache"
    code, _ = served(tmp_path, server(tmp_path, 30), answered=False, stop_after=1.5)
    assert code == 137
    assert (tmp_path / "private/index").read_text() == "comp"  # half of it, left behind
    assert not kept.exists()
    code, out = served(tmp_path, server(tmp_path, 0, "time.sleep(1.5)"), answered=True)
    assert code == 0
    assert kept.exists(), out


def test_a_cache_the_server_cannot_start_with_is_thrown_away_once(tmp_path):
    bad = CompileCache(tmp_path / "disk", tmp_path / "bad")
    (tmp_path / "disk").mkdir()
    write(bad, "comp", "index")  # a good checksum, but the content stops the server
    bad.save()
    code, out = served(tmp_path, server(tmp_path, 0), answered=False)
    assert code == 1
    assert "throwing it away" in out
    code, _ = served(tmp_path, server(tmp_path, 0), answered=False)
    assert code == 0


def test_a_stop_while_starting_does_not_cost_the_cache(tmp_path):
    good = CompileCache(tmp_path / "disk", tmp_path / "good")
    (tmp_path / "disk").mkdir()
    write(good, "complete", "index")
    good.save()
    code, _ = served(tmp_path, server(tmp_path, 30), answered=False, stop_after=1.5)
    assert code == 137
    assert good.kept.exists()
