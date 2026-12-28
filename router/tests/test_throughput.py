"""The rules of bench/M6_PLAN.md, on made-up samples."""

import json
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "tests")]
import fallback  # noqa: E402
import pieces  # noqa: E402
import quality  # noqa: E402
import throughput  # noqa: E402

NAMES = {"cpu_model": "c", "gpu_model": "g", "gpu": "real vLLM"}


def sample(ttft=0.2, error=None, status=200):
    found = {"ttft_s": ttft, "total_s": 3.0, "error": error, "status": status, "tag": "measured"}
    return found | {"model": "g", "output_tokens": 128, "prompt_tokens": 256}


def level(rate, p99, ok=300):
    return {"output_tokens_per_s": rate, "ttft_p99_s": p99, "ok": ok, "requests": 300}


def test_p99_of_300_is_the_4th_worst_and_failures_count_as_the_slowest():
    good = [sample(0.2) for _ in range(296)]
    slow = [sample(9.0 + i) for i in range(3)]
    assert throughput.summarise([*good, sample(5.0), *slow], 10)["ttft_p99_s"] == 5.0
    bad = throughput.summarise(good + [sample(None, "x", 503)] * 2 + [sample(None, "x")] * 2, 10)
    assert (bad["ttft_p99_s"], bad["refused"], bad["failed"]) == (None, 2, 2)
    # Only complete answers bring tokens.
    assert bad["output_tokens_per_s"] == 296 * 128 / 10


def test_the_headline_is_the_fastest_level_within_the_limit():
    levels = {"1": level(47, 0.3), "4": level(110, 1.0), "8": level(150, 1.01)}
    assert throughput.headline(levels)["clients"] == 4
    levels["4"]["ok"] = 299
    assert throughput.headline(levels)["clients"] == 1
    assert throughput.headline({"8": level(150, None)})["clients"] is None


def test_levels_use_every_request_and_the_time_of_all_blocks(tmp_path):
    done = {}
    for number, ttft in ((1, 0.2), (2, 0.9)):
        name = f"8clients-{number}"
        attempt = pieces.Attempt(tmp_path / f"{name}.1.jsonl")
        for tag in ("warm-up", "measured", "measured"):
            attempt.ended(attempt.sent(tag), sample(ttft) | {"tag": tag})
        done[name] = {"attempt": 1, "seconds": 2.0}
    found = throughput.combine(tmp_path, done, NAMES, 4)
    assert found["levels"]["8"]["requests"] == 4
    assert found["levels"]["8"]["output_tokens_per_s"] == 4 * 128 / 4
    assert found["levels"]["8"]["ttft_p99_s"] == 0.9
    assert all(found["checks"].values())
    # A block that broke has no time and fewer requests. It must not look like a fast one.
    done["8clients-2"] = {"attempt": 9, "error": "TimeoutError()"}
    found = throughput.combine(tmp_path, done, NAMES, 4)
    assert not all(found["checks"].values())


def test_an_answer_from_the_cpu_or_of_another_size_is_noticed():
    assert throughput.right_size(sample(), "g", 128, True)
    for wrong in ({"model": "c"}, {"output_tokens": 127}, {"prompt_tokens": 255}):
        assert not throughput.right_size(sample() | wrong, "g", 128, True)
    assert throughput.right_size(sample() | {"prompt_tokens": 9}, "g", 128, False)


def test_vllm_counters_are_summed_and_the_mock_has_none(monkeypatch):
    text = (
        'vllm:prefix_cache_queries_total{engine="0"} 100.0\n'
        'vllm:prefix_cache_hits_total{engine="0"} 16.0\n'
        'vllm:external_prefix_cache_hits_total{engine="0"} 5.0\n'
    )
    monkeypatch.setattr(throughput, "kubectl", lambda *_: text)
    assert throughput.vllm_counters() == {"queries": 100.0, "hits": 16.0}
    monkeypatch.setattr(throughput, "kubectl", lambda *_: "vllm:generation_tokens_total 1.0")
    assert throughput.vllm_counters() == {}


@pytest.mark.parametrize("details", [None, {"cached_tokens": 0}])
def test_a_missing_cache_count_is_not_a_failed_request(details):
    usage = {"prompt_tokens": 256, "completion_tokens": 1, "prompt_tokens_details": details}
    events = [
        {"model": "g", "choices": [{"delta": {"content": "x"}}]},
        {"model": "g", "choices": [], "usage": usage},
    ]
    text = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"

    async def go():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, text=text))
        async with httpx.AsyncClient(transport=transport, base_url="http://x") as client:
            return await fallback.ask(client, "p", 1)

    found = throughput.asyncio.run(go())
    assert found["error"] is None and found["output_tokens"] == 1
    assert found["cached_tokens"] == (details and 0)


def test_the_letter_rule():
    texts = ("B", "**C**.", "Answer: D", "A. Because", "The correct answer is: **D. Heat**")
    assert [quality.letter(t) for t in texts] == list("BCDAD")
    assert quality.letter("A is wrong. The answer is B") == "B"
    assert quality.letter("A carbon atom has protons") is None
    assert quality.letter("Because of heat") is None
    assert quality.letter("t0 t1") is None


def test_quality_counts_failures_as_wrong_and_pairs_the_answers():
    questions = [{"id": str(i), "answer": "A"} for i in range(4)]
    good = {"error": None, "answer": "A"}
    answers = {
        "gpu": {str(i): good for i in range(4)},
        "cpu": {"0": good, "1": good | {"answer": "B"}, "2": {"error": "x"}},
    }
    found = quality.score(answers, questions)
    assert found["correct_share"] == {"cpu": 0.25, "gpu": 1.0}
    assert (found["only_gpu_right"], found["only_cpu_right"]) == (3, 0)
    assert found["failed"] == {"gpu": 0, "cpu": 1}
    low, high = found["gpu_minus_cpu_95_percent_interval"]
    assert 0 <= low <= found["gpu_minus_cpu"] <= high <= 1


def test_the_questions_are_200_different_ones_that_fit_the_cpu():
    questions = json.loads(quality.QUESTIONS.read_text())["questions"]
    assert len({q["id"] for q in questions}) == 200
    assert all(q["answer"] in "ABCD" and len(q["choices"]) == 4 for q in questions)
    # A token has at least one character, and most have four. 512 tokens is the CPU's limit.
    assert max(len(quality.prompt(q)) for q in questions) < 4 * 512
