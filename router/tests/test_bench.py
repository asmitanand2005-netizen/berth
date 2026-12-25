import importlib.util
import json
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
    assert fallback.summarise(good + [sample(None, "x", 500)] * 5)["ttft_p95_s"] == 1.0
    bad = fallback.summarise(good[:94] + [sample(None, "x", 503)] * 6)
    assert (bad["ttft_p95_s"], bad["refused"]) == (None, 6)


@pytest.mark.parametrize(
    ("p95", "allowed"), [(1.93, 2), (2.12, 2), (2.5, 2), (2.5001, 1), (4.0, 1), (None, 1)]
)
def test_the_rule_for_the_t4_is_the_one_the_owner_fixed(p95, allowed):
    full = {"requests": 200, "planned_requests": 200, "piece_errors": []}
    runs = {
        "0.6B-2cpu-1at-once": full | {"ttft_p95_s": 0.1},
        "0.6B-2cpu-2at-once": full | {"ttft_p95_s": p95},
    }
    assert fallback.rule(runs, 256, True)["cpu_max_concurrent"] == allowed
    assert fallback.rule(runs, 256, True)["decides"]
    assert not fallback.rule(runs, 256, False)["decides"]
    assert fallback.rule(runs, 512, True) is None
    runs["0.6B-2cpu-2at-once"] |= {"requests": 50, "planned_requests": 50}
    assert not fallback.rule(runs, 256, True)["decides"]


@pytest.mark.parametrize(("error", "decides"), [("TimeoutError()", True), ("kubectl", False)])
def test_a_piece_out_of_time_means_one_and_a_broken_one_decides_nothing(error, decides):
    two = {"requests": 180, "planned_requests": 200, "ttft_p95_s": 2.4, "piece_errors": [error]}
    found = fallback.rule({"0.6B-2cpu-2at-once": two}, 256, True)
    assert (found["cpu_max_concurrent"], found["decides"]) == (1, decides)


def decided(results: Path) -> int:
    """What the first deciding run says. A second try for a better number does not count."""
    for path in sorted(results.glob("*-fallback-256/summary.json")):
        found = json.loads(path.read_text()).get("concurrency_rule")
        if found and found["decides"]:
            return found["cpu_max_concurrent"]
    return 2


def test_only_the_first_deciding_run_counts(tmp_path):
    def save(name, allowed, decides):
        (tmp_path / f"{name}-fallback-256").mkdir()
        found = {"concurrency_rule": {"cpu_max_concurrent": allowed, "decides": decides}}
        (tmp_path / f"{name}-fallback-256/summary.json").write_text(json.dumps(found))

    save("1", 1, False)
    assert decided(tmp_path) == 2
    save("2", 1, True)
    save("3", 2, True)
    assert decided(tmp_path) == 1


def test_the_deployment_matches_the_measured_setup_and_the_rule():
    root = PATH.parents[1]
    name = re.search(r"bench/results/(\S+-fallback\.json)", (root / "PLAN.md").read_text())[1]
    [run] = json.loads((root / "bench/results" / name).read_text())["runs"]
    assert run["summary"]["requests"] == 200

    llama = (root / "deploy/base/llama-cpp.yaml").read_text()
    router = (root / "deploy/base/router.yaml").read_text()
    assert f"value: /models/{run['model']}.gguf" in llama
    assert f'limits: {{cpu: "{run["cpu_limit"]}"' in llama
    assert f"CPU_MODEL, value: {run['model']}" in router
    # llama.cpp has as many slots as the router sends requests, each with 768 tokens.
    allowed = decided(root / "bench/results")
    assert f'- --parallel\n            - "{allowed}"' in llama
    assert f'- --ctx-size\n            - "{768 * allowed}"' in llama
    assert f'CPU_MAX_CONCURRENT, value: "{allowed}"' in router


def test_a_reused_prompt_cache_stops_the_run():
    good = {"prompt_tokens": 256, "output_tokens": 64, "cached_tokens": 0, "model": "m"}
    fallback.check_samples([sample(1.0) | good], "m")
    with pytest.raises(ValueError):
        fallback.check_samples([sample(1.0) | good | {"cached_tokens": 3}], "m")
