import importlib.util
import math
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[2] / "bench/fallback.py"
spec = importlib.util.spec_from_file_location("fallback", PATH)
fallback = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fallback)


def sample(ttft, error=None, status=200):
    return {"ttft_s": ttft, "total_s": 5.0, "error": error, "status": status}


def test_percentile_is_a_measured_value():
    assert fallback.percentile([float(i) for i in range(1, 201)], 95) == 190
    assert fallback.percentile([3.0], 95) == 3


def test_failures_count_against_p95():
    good = [sample(1.0) for _ in range(95)]
    assert fallback.summarise(good + [sample(None, "x", 500)] * 5)["passes"]
    bad = fallback.summarise(good[:94] + [sample(None, "x", 503)] * 6)
    assert (bad["passes"], bad["ttft_p95_s"], bad["refused"]) == (False, None, 6)
    assert not fallback.summarise([sample(2.0)])["passes"]
    assert math.isclose(fallback.summarise([sample(1.9999)])["ttft_p95_s"], 1.9999)


def test_a_run_stops_early_only_when_a_pass_is_impossible():
    slow, fast = sample(2.0), sample(1.0)
    assert not fallback.cannot_pass([slow] * 39, 200)
    assert not fallback.cannot_pass([slow] * 10 + [fast] * 100, 200)
    assert fallback.cannot_pass([slow] * 11 + [fast] * 100, 200)
    assert not fallback.summarise([slow] * 11 + [fast] * 189)["passes"]
    assert fallback.summarise([slow] * 10 + [fast] * 190)["passes"]


def test_a_reused_prompt_cache_stops_the_run():
    good = {"prompt_tokens": 256, "output_tokens": 64, "cached_tokens": 0, "model": "m"}
    fallback.check_samples([sample(1.0) | good], "m")
    with pytest.raises(SystemExit):
        fallback.check_samples([sample(1.0) | good | {"cached_tokens": 3}], "m")
