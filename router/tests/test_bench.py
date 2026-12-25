import importlib.util
import json
import math
import re
import sys
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[2] / "bench/fallback.py"
sys.path.insert(0, str(PATH.parent))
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


def test_the_deployment_matches_the_saved_result_that_plan_names():
    root = PATH.parents[1]
    name = re.search(r"bench/results/(\S+-fallback\.json)", (root / "PLAN.md").read_text())[1]
    result = json.loads((root / "bench/results" / name).read_text())
    [run] = [r for r in result["runs"] if r["summary"]["passes"]]
    assert run["summary"]["requests"] == 200
    assert run["concurrency"] == result["config"]["deciding_concurrency"]
    args = result["config"]["llama_args"]
    assert args[args.index("--parallel") + 1] == str(run["concurrency"])

    llama = (root / "deploy/base/llama-cpp.yaml").read_text()
    router = (root / "deploy/base/router.yaml").read_text()
    assert f"value: /models/{run['model']}.gguf" in llama
    assert f'limits: {{cpu: "{run["cpu_limit"]}"' in llama
    assert f'- --parallel\n            - "{run["concurrency"]}"' in llama
    assert f"CPU_MODEL, value: {run['model']}" in router
    assert f'CPU_MAX_CONCURRENT, value: "{run["concurrency"]}"' in router


def test_a_reused_prompt_cache_stops_the_run():
    good = {"prompt_tokens": 256, "output_tokens": 64, "cached_tokens": 0, "model": "m"}
    fallback.check_samples([sample(1.0) | good], "m")
    with pytest.raises(ValueError):
        fallback.check_samples([sample(1.0) | good | {"cached_tokens": 3}], "m")
