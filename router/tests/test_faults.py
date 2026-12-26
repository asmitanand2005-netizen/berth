"""What the fault tests accept while the GPU is out: an answer or a justified 503."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "tests")]
import faults  # noqa: E402
import scale  # noqa: E402


class Traffic:
    cpu = "c"
    refused = scale.Traffic.refused


def answer(sent, ended, **changes):
    return {"sent": sent, "ended": ended, "status": 200, "problem": None, "backends": ["c"]} | (
        changes
    )


def refusal(sent, code="overloaded", took=0.01):
    return answer(sent, sent + took, status=503, problem="busy", code=code, backends=[])


def failed(*samples):
    found = faults.served(Traffic(), list(samples), list(samples))
    return {name for name, fine in found.items() if not fine}


def test_one_slot_two_clients():
    assert not failed(answer(0, 2), refusal(1), answer(3, 4))


def test_what_is_still_a_failure():
    clean = "the_others_got_a_clean_503"
    assert failed(refusal(1)) == {
        "new_requests_were_answered_from_cpu",
        "refused_only_while_the_cpu_slot_was_taken",
    }
    assert failed(answer(0, 2), refusal(5)) == {"refused_only_while_the_cpu_slot_was_taken"}
    assert failed(answer(0, 2), refusal(1, "backend_error")) == {clean}
    assert failed(answer(0, 2), answer(0, 2, problem="cut off")) == {clean}
    assert failed(answer(0, 2), answer(0, 2, backends=["g"])) == {clean}
    assert failed(answer(0, 5), refusal(1, took=2)) == {"refused_at_once"}
    assert failed(answer(0, 40)) == {"none_waited_longer_than_the_idle_limit"}
