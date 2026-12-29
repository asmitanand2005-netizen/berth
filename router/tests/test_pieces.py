"""Long tests in pieces: nothing may get lost, repeated or mixed."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "tests")]
import cold  # noqa: E402
import fallback  # noqa: E402
import pieces  # noqa: E402
import scale  # noqa: E402
from pieces import Piece  # noqa: E402

GOOD = {"checks": {"fine": True}}


@pytest.fixture
def run(tmp_path, monkeypatch):
    here = {"code": "a", "cluster": "c1"}
    monkeypatch.setattr(pieces, "code_hash", lambda: here["code"])
    monkeypatch.setattr(pieces, "cluster_id", lambda: here["cluster"])
    monkeypatch.setattr(pieces, "CACHE", tmp_path)

    def call(plan, config=None, **options):
        def combine(folder, done):
            return {"checks": {}, "seen": sorted(done)}

        with pytest.raises(SystemExit) as end:
            pieces.main("t", config or {}, plan, combine, out=tmp_path / "out", **options)
        return end.value.code

    call.here, call.out = here, tmp_path / "out"
    return call


def step(name, *results, before=None):
    """A piece that returns or raises the given results, one per attempt."""
    left = list(results)

    async def go(attempt, done):
        n = attempt.sent("x")
        result = left.pop(0)
        if isinstance(result, BaseException):
            raise result
        attempt.ended(n, {"ok": True})
        return result

    return Piece(name, go, before, 0)


def summary(run):
    (path,) = run.out.glob("*/summary.json")
    return json.loads(path.read_text())


def test_one_call_runs_one_piece_and_the_next_call_continues(run):
    plan = [step("a", GOOD), step("b", GOOD)]
    assert (run(plan), run(plan)) == (3, 0)
    assert summary(run)["passed"] and summary(run)["seen"] == ["a", "b"]


def test_a_failed_piece_counts_and_is_not_repeated(run):
    plan = [step("a", RuntimeError("no"), GOOD), step("b", GOOD)]
    assert (run(plan), run(plan)) == (3, 1)
    assert summary(run)["failed_pieces"] == ["a"]


def test_an_interrupted_piece_is_repeated_and_its_lost_requests_are_counted(run):
    plan = [step("a", KeyboardInterrupt(), GOOD)]
    with pytest.raises(KeyboardInterrupt):
        run(plan)
    assert run(plan) == 0
    found = summary(run)
    assert found["passed"]
    assert (found["interrupted_attempts"], found["requests_cut_off_by_interruptions"]) == (1, 1)


def test_files_of_an_interrupted_run_do_not_count_as_changed_code(tmp_path, monkeypatch):
    git = lambda *args: pieces.sh("git", "-C", str(tmp_path), *args)  # noqa: E731
    monkeypatch.setattr(pieces, "git", git)
    git("init", "--quiet")
    (tmp_path / "bench/results").mkdir(parents=True)
    (tmp_path / "bench/results/left.json").write_text("{}")
    assert not git("status", "--porcelain", "--", *pieces.CODE_PATHS)
    (tmp_path / "bench/new.py").write_text("")
    assert git("status", "--porcelain", "--", *pieces.CODE_PATHS)


def test_a_half_written_last_line_is_ignored(tmp_path):
    (tmp_path / "a.1.jsonl").write_text('{"n": 1, "tag": "x"}\n{"n": 1, "sam')
    assert pieces.requests(tmp_path, "a", 1) == ([], 1)


def test_pieces_of_different_code_are_never_mixed(run):
    plan = [step("a", GOOD), step("b", GOOD)]
    run(plan)
    run.here["code"] = "b"
    assert "another code" in run(plan)
    assert run([step("a", GOOD), step("b", GOOD)], new=True) == 3
    assert len(list(run.out.glob("*/run.json"))) == 2


def test_another_config_is_another_run(run):
    assert run([step("a", GOOD), step("b")], {"n": 1}) == 3
    assert run([step("a", GOOD)], {"n": 2}) == 0


def test_a_piece_that_needs_the_old_cluster_repeats_the_earlier_one(run):
    async def same(setup, done):
        if done["a"]["cluster"] != run.here["cluster"]:
            raise pieces.Redo("a", "gone")

    plan = [step("a", GOOD, GOOD), step("b", GOOD, before=same)]
    run(plan)
    run.here["cluster"] = "c2"
    assert [run(plan) for _ in range(3)] == [3, 3, 0]
    assert summary(run)["interrupted_attempts"] == 1


def test_a_piece_over_the_time_limit_fails(run):
    async def slow(attempt, done):
        await asyncio.sleep(5)

    assert run([Piece("a", slow, None, 0)], limit=0.1) == 1


def test_a_long_preparation_leaves_the_piece_for_the_next_call(run):
    async def before(setup, done):
        await asyncio.sleep(0.1)

    async def go(attempt, done):
        return GOOD

    assert run([Piece("a", go, before, 10)], limit=10) == 3
    assert not list(run.out.glob("*/a.*.json"))


def test_p95_comes_from_all_requests_not_from_the_pieces(tmp_path):
    done = {}
    # 11 slow requests in 200 decide the p95, although one piece alone is fine.
    for number, slow in ((1, 0), (2, 11)):
        name = f"m-{number}"
        attempt = pieces.Attempt(tmp_path / f"{name}.1.jsonl")
        for i in range(100):
            sample = {"ttft_s": 3.0 if i < slow else 1.0, "total_s": 4.0}
            sample |= {"error": None, "status": 200, "tag": "measured"}
            attempt.ended(attempt.sent("measured"), sample)
        attempt.ended(attempt.sent("warm-up"), {"tag": "warm-up"})
        done[name] = {"attempt": 1, "checks": {}}
    fallback.versions = dict
    found = fallback.combine(tmp_path, done, 256, 200)
    (result,) = found["runs"].values()
    assert (result["requests"], result["ttft_p95_s"]) == (200, 3.0)
    assert all(found["checks"].values())  # slow is a result, not a failure


def test_cold_start_phases_add_up_and_missing_ones_are_not_guessed():
    log = (
        "2026-12-25T10:00:20.123456789Z (EngineCore) INFO Loading weights took 7.51 seconds\n"
        "2026-12-25T10:00:50.5Z INFO init engine (profile, create kv cache, warmup model) "
        "took 28.10 s (compilation: 9.00 s)\n"
        "2026-12-25T10:00:52Z INFO:     Application startup complete.\n"
    )
    marks, took = cold.read_log(log)
    assert took == {"weights_loaded": 7.51, "engine_started": 28.1}
    start = cold.epoch("2026-12-25T10:00:00Z")
    at = marks | {"sent": start, "scaled": start + 5, "container_started": start + 7}
    at |= {"ready": start + 55, "gpu_answered": start + 56}
    phases = cold.split(at)
    # Stages whose lines are missing are None, and what they hide is still reported.
    assert phases["compile"] is None
    assert cold.unattributed(56, phases) == pytest.approx(43.5, abs=0.05)


def test_the_stages_of_a_real_start_on_the_t4_leave_no_gap():
    text = (ROOT / "docs/verification/M5-vllm-first-start.txt").read_text()
    marks, took = cold.read_log(text)
    assert list(marks) == list(cold.LOG_MARKS)  # all found, in this order
    assert took["weights_loaded"] == 13.83 and took["compiled"] == 47.31
    assert took["graphs_captured"] == 9  # the second time, not the 15 s while measuring memory
    at = {"container_started": marks["first_line"] - 15, "ready": marks["server_started"] + 5}
    at |= marks | {"sent": at["container_started"] - 8, "scaled": at["container_started"] - 1}
    at["gpu_answered"] = at["ready"] + 1
    phases = cold.split(at)
    assert None not in phases.values() and min(phases.values()) >= 0
    total = at["gpu_answered"] - at["sent"]
    assert cold.unattributed(total, phases) == pytest.approx(0, abs=0.1)


def test_a_container_without_pressure_files_does_not_fail_the_start(monkeypatch):
    full = "usage_usec 2500000\nuser_usec 1\nmemory_peak 7\n"
    full += "cpu some avg10=0.00 avg60=0.00 avg300=0.00 total=1500000\nio\nmemory\n"
    full += "memory_limit 9\nanon 4\nfile 3\nevent_low 0\nevent_max 2\n"
    full += "event_oom 0\nevent_oom_kill 0"
    monkeypatch.setattr(cold, "kubectl", lambda *_: full)
    assert cold.container_use("p") == {
        "cpu_s": 2.5,
        "memory_peak_bytes": 7,
        "memory_limit_bytes": 9,
        "memory_when_ready_bytes": {"anon": 4, "file": 3},
        "times_at_the_memory_limit": 2,
        "killed_for_memory": 0,
        "stalled_s": {"cpu": 1.5, "io": None, "memory": None},
    }

    def broken(*_):
        raise RuntimeError("no such pod")

    monkeypatch.setattr(cold, "kubectl", broken)
    assert "no such pod" in cold.container_use("p")["error"]


def test_a_lost_answer_is_never_clean():
    ok = {"status": 200, "problem": None, "backends": ["c"]}
    assert scale.clean(scale.summarise([ok], "c", "g"))
    for bad in (
        ok | {"problem": "cut off"},
        ok | {"status": None},
        ok | {"status": 503, "code": "gpu_stalled"},
        ok | {"status": 500},
    ):
        assert not scale.clean(scale.summarise([ok, bad], "c", "g"))
    refused = ok | {"status": 503, "code": "overloaded"}
    assert scale.clean(scale.summarise([refused], "c", "g"))


def test_a_failed_cold_start_keeps_the_phases_it_reached(tmp_path, monkeypatch):
    class Quiet:
        cpu, gpu = "c", "g"

        def __init__(self, _):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def ask(self, *_):
            return {"problem": None, "backends": ["c"]}

    states = [{"wanted": 1, "ready": 0}] * 3 + [{"wanted": 0, "ready": 0}]
    monkeypatch.setattr(cold, "Traffic", Quiet)
    monkeypatch.setattr(cold, "gpu_state", lambda: states.pop(0))

    def look(at):
        at["container_started"] = at["scaled"] + 2
        return {}, {}, {}

    monkeypatch.setattr(cold, "look_at_pod", look)
    result = asyncio.run(cold.cold_start(None, {}))
    assert "KEDA removed" in result["error"] and not all(result["checks"].values())
    assert result["phases_s"]["scheduling_and_image"] == 2
    assert result["phases_s"]["compile"] is None
    done = {"start-1": result | {"passed": False}}
    assert cold.combine(tmp_path, done, {})["successful"] == 0


def test_a_start_with_a_compiled_model_and_a_fixed_kv_cache_keeps_its_stages():
    """The saved log of a real start, with the lines of vLLM 0.32.0 that would replace others."""
    text = (cold.ROOT / "docs/verification/M6-B-vllm-start-log.txt").read_text()
    assert cold.compiled_model(text) == "compiled"
    lines = [
        line
        for line in text.splitlines()
        if "Starting torch.compile" not in line and "finished in 13 secs" not in line
    ]
    text = "\n".join(lines).replace(
        "Available KV cache memory: 7.95 GiB",
        "Initial free memory 14.46 GiB, reserved 7.67 GiB memory for KV Cache as specified by",
    )
    text = text.replace("saved AOT compiled function to", "Directly load AOT compilation from path")
    assert cold.compiled_model(text) == "loaded"
    marks, took = cold.read_log(text)
    assert list(marks) == list(cold.LOG_MARKS)
    assert took["graphs_captured"] == 9


def test_the_start_that_fills_the_cache_is_reported_but_not_counted(tmp_path):
    def start(total, model="loaded"):
        phases = dict.fromkeys(cold.PHASES, 1.0)
        found = {"passed": True, "total_s": total, "unattributed_s": 0, "phases_s": phases}
        return found | {"compiled_model": model}

    done = {cold.FILL: start(200.0, "compiled"), "start-1": start(100.0), "start-2": start(120.0)}
    found = cold.combine(tmp_path, done, {})
    assert found["total_s"] == {"median": 110.0, "worst": 120.0, "n": 2}
    assert found["starts"] == 2
    assert found["not_counted"][cold.FILL]["total_s"] == 200.0
    assert all(found["checks"].values())
    # A start that compiled again still counts, but the run does not pass.
    found = cold.combine(tmp_path, done | {"start-2": start(120.0, "compiled")}, {})
    assert found["total_s"]["n"] == 2
    assert not found["checks"]["every_counted_start_loaded_the_cache"]
    # Without a fill nothing was promised about the cache.
    alone = cold.combine(tmp_path, {"start-1": start(200.0, "compiled")}, {})
    assert alone["checks"] == {"every_start_succeeded": True}


@pytest.mark.parametrize(
    ("ready", "used", "failed"),
    [
        (0, 4315, set()),
        (0, 0, {"the_gpu_memory_was_in_use"}),
        (1, 4315, {"it_had_never_answered"}),
    ],
)
def test_the_late_stop_must_hit_a_loaded_pod_that_never_answered(ready, used, failed, monkeypatch):
    class Quiet:
        gpu = "Qwen3-1.7B"

        def __init__(self, _):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def ask(self, *_):
            pass

    async def to_zero(_):
        return scale.time.time(), 0

    running = {"containerStatuses": [{"state": {"running": {"startedAt": "2026-01-01T00:00:00Z"}}}]}
    pods = json.dumps({"items": [{"status": running}]})
    monkeypatch.setattr(scale, "Traffic", Quiet)
    monkeypatch.setattr(scale, "kubectl", lambda *_: pods)
    monkeypatch.setattr(scale, "state", lambda: {"pods": 1, "ready": ready})
    monkeypatch.setattr(scale, "gpu_memory", lambda: used)
    monkeypatch.setattr(scale, "go_to_zero", to_zero)
    checks = asyncio.run(scale.stop_while_starting(None, 70, loaded=True))["checks"]
    assert {name for name, ok in checks.items() if not ok} == failed


def test_the_stop_test_on_vllm_ends_with_a_stop_during_an_answer(monkeypatch):
    seen = []
    monkeypatch.setattr(scale, "run_pieces", lambda test, config, plan, *_, **__: seen.extend(plan))
    monkeypatch.setattr(scale, "backends", lambda: {"gpu_model": "g", "cpu_model": "c"})
    in_git = json.dumps({"spec": {"cooldownPeriod": 300}})
    monkeypatch.setattr(scale, "kubectl", lambda *_: in_git)
    monkeypatch.setattr(sys, "argv", ["scale", "stop"])
    scale.main()
    starting = [f"starting-{s}s" for s in (3, 20, 35, 50, 70)]
    assert [piece.name for piece in seen] == [*starting, "answering"]


@pytest.mark.parametrize("cooldown", [300, 420, 500])
def test_the_idle_test_fits_any_cooldown_the_runbook_allows(cooldown, run, monkeypatch):
    seen = {}

    def stop(test, config, plan, combine, **_):
        seen.update({p.name: p for p in plan})

    monkeypatch.setattr(scale, "run_pieces", stop)
    monkeypatch.setattr(scale, "backends", lambda: {"gpu_model": "g", "cpu_model": "c"})
    in_git = json.dumps({"spec": {"cooldownPeriod": cooldown}})
    monkeypatch.setattr(scale, "kubectl", lambda *_: in_git)
    monkeypatch.setattr(sys, "argv", ["scale", "idle"])
    scale.main()
    assert list(seen) == ["quiet", "idle", "zero-1", "zero-2"]
    # The preparation is instant on a warm GPU, and to_zero sees the rest of the cooldown.
    assert seen["quiet"].seconds + 30 < pieces.LIMIT_SECONDS
    assert cooldown + 60 - (seen["quiet"].seconds - 20) < pieces.LIMIT_SECONDS


def test_a_scale_down_before_the_cooldown_fails_and_a_missed_one_is_repeated(monkeypatch):
    monkeypatch.setattr(scale, "cluster_id", lambda: "c1")
    zero = {"wanted": 0, "uid": "u", "generation": 2}
    monkeypatch.setattr(scale, "state", lambda: zero)

    def quiet(ago):
        return {"quiet": {"cluster": "c1", "last_request_ended": scale.time.time() - ago}}

    asyncio.run(scale.before_zero(300, None, quiet(100)))
    result = asyncio.run(scale.to_zero(quiet(100), 300))
    assert not result["checks"]["returned_to_zero_after_the_cooldown"]
    with pytest.raises(pieces.Redo):
        asyncio.run(scale.before_zero(300, None, quiet(400)))


def test_a_new_pod_has_not_taken_over_while_the_old_one_still_answers(monkeypatch):
    monkeypatch.setattr(scale, "backends", lambda: {"gpu_model": "g", "cpu_model": "c"})
    answers = [(["g"], ["old"]), (["c"], ["cpu"]), (["g"], ["new"])]

    async def go():
        async with scale.Traffic(None) as traffic:

            async def ask(*_):
                models, pods = answers.pop(0)
                return {"backends": models, "pods": pods}

            traffic.ask = ask
            await traffic.wake(old_pods=frozenset({"old"}))

    async def at_once(_):
        pass

    monkeypatch.setattr(scale.asyncio, "sleep", at_once)
    asyncio.run(go())
    assert not answers
