"""Scale-to-zero checks against the running cluster, with the mock GPU or real vLLM.

  cycles: cold -> warm -> cold, many times, with a short cooldown and traffic during
          every switch of backend, then requests that arrive while the pod is draining
  long:   answers that take longer than the demand window plus the cooldown
  stop:   a pod that is stopped while it starts must be gone within 30 s, and one that is
          stopped while it answers must finish its answer
  idle:   back to zero at the cooldown in Git, then ten quiet minutes at zero. Waiting for
          the cooldown is two pieces, so that a longer cooldown fits too

One call runs one piece of at most eight minutes. See bench/pieces.py.
"""

import argparse
import asyncio
import contextlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench"))
from cluster import argo_paused, backends, gpu_held_at_zero, gpu_memory, kubectl  # noqa: E402
from cluster import gpu_state as state  # noqa: E402
from pieces import RESULTS, Attempt, Piece, Redo, cluster_id, requests, setup_requests  # noqa: E402
from pieces import main as run_pieces  # noqa: E402

# The only refusals the router should give this traffic: the CPU slots are taken, or only
# the GPU could take the prompt. Any other error is a failure.
ALLOWED_REFUSALS = {"overloaded", "prompt_too_long"}
SCRAPE = 5  # seconds between two scrapes, in deploy/platform/prometheus.yaml
WINDOW = 60  # the demand window in deploy/base/scaledobject.yaml
# The demand window runs before the cooldown. Prometheus can see the last request up to
# 10 s before the test does, and an increase needs two scrapes.
WINDOW_MARGIN = 45
STOP_LIMIT = 30  # seconds in which a pod that has never answered must be gone
URL = "http://127.0.0.1:8080"
STARTED = time.perf_counter()


def now() -> float:
    return round(time.perf_counter() - STARTED, 2)


def log(text: str) -> None:
    print(f"{now():8.1f}s  {text}", flush=True)


async def until(condition, seconds: float, what: str) -> float:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        if condition(await asyncio.to_thread(state)):
            return now()
        await asyncio.sleep(0.5)
    raise RuntimeError(f"timed out after {seconds:.0f} s waiting for {what}: {state()}")


def is_cold(s: dict) -> bool:
    return s["wanted"] == 0 and s["pods"] == 0


class Traffic:
    """Sends requests and writes every one of them down."""

    def __init__(self, attempt: Attempt) -> None:
        self.attempt = attempt
        self.samples: list[dict] = []
        names = backends()
        self.cpu, self.gpu = names["cpu_model"], names["gpu_model"]
        self.client = httpx.AsyncClient(base_url=URL, timeout=900)

    async def __aenter__(self) -> Traffic:
        return self

    async def __aexit__(self, *_) -> None:
        await self.client.aclose()

    async def ask(self, max_tokens: int, tag: str) -> dict:
        n = self.attempt.sent(tag)
        sample = await self._ask(max_tokens, tag)
        self.samples.append(sample)
        self.attempt.ended(n, sample)
        return sample

    async def _ask(self, max_tokens: int, tag: str) -> dict:
        """One streamed request. `problem` is set unless it ended where it began."""
        sample = {
            "tag": tag,
            "sent": now(),
            "status": None,
            "problem": None,
            "tokens": 0,
            "chunks": 0,
        }
        body = {
            "model": "berth",
            "messages": [{"role": "user", "content": "Tell me about harbours."}],
            "max_tokens": max_tokens,
            "ignore_eos": True,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        models, pods, done, finish = set(), set(), False, None
        try:
            async with self.client.stream("POST", "/v1/chat/completions", json=body) as reply:
                sample["status"] = reply.status_code
                if reply.status_code != 200:
                    sample["problem"] = (await reply.aread()).decode()[:200]
                    sample["code"] = json.loads(sample["problem"]).get("error", {}).get("code")
                else:
                    async for line in reply.aiter_lines():
                        if line == "data: [DONE]":
                            done = True
                        elif line.startswith("data: {"):
                            event = json.loads(line[6:])
                            models.add(event["model"])
                            # vLLM names its pod only at the end, the mock in every chunk.
                            if pod := event.get("system_fingerprint"):
                                pods.add(pod)
                            for choice in event["choices"]:
                                if choice["delta"].get("content"):
                                    sample["chunks"] += 1  # all we know of a cut stream
                                    sample.setdefault("first_token", now())
                                finish = choice["finish_reason"] or finish
                            if event.get("usage"):
                                # Not the number of chunks: vLLM may put several tokens in one.
                                sample["tokens"] = event["usage"]["completion_tokens"]
        except (httpx.HTTPError, LookupError, ValueError) as error:
            sample["problem"] = repr(error)
        sample |= {"ended": now(), "backends": sorted(models), "pods": sorted(pods)}
        if sample["problem"] is None:
            if len(models) != 1 or len(pods) != 1:
                sample["problem"] = f"answered by {sorted(models)}, {sorted(pods)}"
            elif not done or finish != "length":
                sample["problem"] = f"cut off: done={done}, finish_reason={finish}"
            elif sample["tokens"] != max_tokens:
                sample["problem"] = f"{sample['tokens']} of {max_tokens} tokens arrived"
        return sample

    def refused(self, sample: dict) -> bool:
        return sample["status"] == 503 and sample.get("code") in ALLOWED_REFUSALS

    def summarise(self, samples: list[dict]) -> dict:
        return summarise(samples, self.cpu, self.gpu)

    async def wake(self, seconds: float = 420, old_pods: frozenset = frozenset()) -> None:
        """Keep asking until the GPU answers, and not from one of the old pods."""
        deadline = time.perf_counter() + seconds
        while (sample := await self.ask(4, "waking the GPU"))["backends"] != [self.gpu] or (
            old_pods & set(sample["pods"])
        ):
            if time.perf_counter() > deadline:
                raise RuntimeError("the GPU did not wake up")
            await asyncio.sleep(1)


def summarise(samples: list[dict], cpu: str, gpu: str) -> dict:
    admitted = [s for s in samples if s["status"] == 200]
    refused = [s for s in samples if s["status"] == 503 and s.get("code") in ALLOWED_REFUSALS]
    answered = [s for s in samples if s["status"] is not None]
    return {
        "requests": len(samples),
        "admitted": len(admitted),
        "refused_503": len(refused),
        "failed_with_error": len(answered) - len(admitted) - len(refused),
        "admitted_with_problem": sum(s["problem"] is not None for s in admitted),
        "no_answer": len(samples) - len(answered),
        "on_cpu": sum(s["backends"] == [cpu] for s in admitted),
        "on_gpu": sum(s["backends"] == [gpu] for s in admitted),
    }


def clean(summary: dict) -> bool:
    return not (
        summary["admitted_with_problem"] or summary["no_answer"] or summary["failed_with_error"]
    )


async def cold(*_) -> None:
    await until(is_cold, 440, "a cold start")
    # A request in the last demand window would wake the pod within one KEDA poll.
    await asyncio.sleep(25)
    if not is_cold(state()):
        raise RuntimeError("the pod woke up without traffic")


async def warm(setup: Attempt, *_) -> None:
    async with Traffic(setup) as traffic:
        await traffic.wake()


async def cycle(attempt: Attempt, cooldown: int) -> dict:
    """Start cold, wake with one request, keep traffic up through the switch, go cold."""
    async with Traffic(attempt) as traffic:
        wake = await traffic.ask(4, "wake")
        scaled = await until(lambda s: s["wanted"] == 1, 120, "scale-up")
        # No more traffic until the pod is nearly up, to prove one request was enough.
        await asyncio.sleep(75)
        on_gpu = asyncio.Event()
        first: list[float] = []

        async def worker(number: int) -> None:
            while not on_gpu.is_set():
                sample = await traffic.ask(48, f"during wake {number}")
                if sample["backends"] == [traffic.gpu]:
                    first.append(sample["sent"])
                    on_gpu.set()
                elif traffic.refused(sample):
                    await asyncio.sleep(1)  # with one CPU slot, one worker is always refused

        await asyncio.gather(*(worker(n) for n in range(2)))
        await asyncio.gather(*(traffic.ask(30, "warm") for _ in range(4)))
        quiet, restarts = now(), state()["restarts"]
        zero = await until(lambda s: s["wanted"] == 0, 400, "scale-down")
        await until(is_cold, 90, "the pod to go")
        summary = traffic.summarise(traffic.samples)
    return {
        "summary": summary,
        "wake_request_s": round(wake["ended"] - wake["sent"], 2),
        "reaction_s": round(scaled - wake["sent"], 2),
        "first_gpu_answer_s": round(min(first) - wake["sent"], 2),
        "idle_before_zero_s": round(zero - quiet, 2),
        "checks": {
            "every_admitted_request_finished_where_it_started": clean(summary),
            "no_container_restarted": restarts == 0,
            # Shorter than a scrape interval, so Prometheus may never have seen it in flight.
            "one_cpu_request_shorter_than_a_scrape_woke_the_pod": wake["ended"] - wake["sent"]
            < SCRAPE
            and wake["backends"] == [traffic.cpu],
            "not_scaled_down_before_the_cooldown": zero - quiet >= cooldown + WINDOW_MARGIN,
        },
    }


async def drain(attempt: Attempt) -> dict:
    """Requests that arrive while the old pod is draining must survive, and wake a new one."""
    async with Traffic(attempt) as traffic:
        await traffic.ask(4, "warm")
        await until(lambda s: s["wanted"] == 0, 400, "scale-down")
        draining = state()["pods"]
        for _ in range(4):
            await traffic.ask(8, "during drain")
        await until(lambda s: s["wanted"] == 1, 120, "scale-up")
        started_on = {pod for s in traffic.samples if s["tag"] == "warm" for pod in s["pods"]}
        # The old pod may answer for a few seconds more.
        await traffic.wake(old_pods=frozenset(started_on))
        summary = traffic.summarise(traffic.samples)
        ended_on = set(traffic.samples[-1]["pods"])
    return {
        "summary": summary,
        "checks": {
            "a_pod_was_draining": draining == 1,
            "every_admitted_request_finished_where_it_started": clean(summary),
            "a_new_pod_took_over": bool(started_on) and not started_on & ended_on,
        },
    }


async def long_streams(attempt: Attempt, cooldown: int, streams: int, tokens: int) -> dict:
    """All sent at once, so that only the in-flight trigger holds the pod later on."""
    async with Traffic(attempt) as traffic:
        answers = await asyncio.gather(*(traffic.ask(tokens, "long") for _ in range(streams)))
        at_the_end = state()
    longest = max(s["ended"] - s["sent"] for s in answers)
    return {
        "summary": traffic.summarise(answers),
        "longest_s": round(longest, 2),
        "shortest_s": round(min(s["ended"] - s["sent"] for s in answers), 2),
        "checks": {
            "no_stream_was_cut": all(s["problem"] is None for s in answers),
            "all_on_the_gpu": all(s["backends"] == [traffic.gpu] for s in answers),
            "longer_than_window_plus_cooldown": longest > WINDOW + cooldown,
            "the_pod_was_still_wanted": at_the_end["wanted"] == 1,
        },
    }


async def go_to_zero(seconds: float) -> tuple[float, int | None]:
    """Scale down now. Returns when the pod was gone, and the GPU memory still in use then."""

    def hold() -> tuple[float, int | None]:
        with gpu_held_at_zero(seconds):
            gone, memory = time.time() - 2, gpu_memory()  # it waits 2 s more for the router
            time.sleep(WINDOW + 15)  # or the demand still in the window starts a new pod
        return gone, memory

    return await asyncio.to_thread(hold)


async def stop_while_starting(attempt: Attempt, after: float, loaded: bool = False) -> dict:
    """Scale down a pod whose server has run for `after` seconds and never answered.

    `loaded`: it must hold GPU memory by then, or the stop came too early to test that.
    """
    async with Traffic(attempt) as traffic:
        await traffic.ask(4, "wake")

    def running_for() -> float:
        pods = json.loads(kubectl("get", "pods", "-l", "app=vllm", "-o", "json"))["items"]
        for status in (c for p in pods for c in p["status"].get("containerStatuses", [])):
            if at := status["state"].get("running"):
                return time.time() - datetime.fromisoformat(at["startedAt"]).timestamp()
        return -1

    deadline = time.time() + 120 + after
    while (seconds := await asyncio.to_thread(running_for)) < after:
        if time.time() > deadline:
            raise RuntimeError("the pod did not start")
        await asyncio.sleep(0.2)
    before = await asyncio.to_thread(state)
    memory = {"before": gpu_memory()}
    began = time.time()
    try:
        gone, memory["after"] = await go_to_zero(150)
    except RuntimeError as error:
        # Do not leave the mock to the next piece. This is the clean-up, not the result. On a
        # real GPU it could hide a process that still holds the memory, so leave that alone.
        if traffic.gpu == "mock-gpu":
            kubectl("delete", "pod", "-l", "app=vllm", "--grace-period=0", "--force")
        return {
            "error": str(error),
            "server_ran_for_s": round(seconds, 1),
            "checks": {"gone_within_30_s": False},
        }
    return {
        "server_ran_for_s": round(seconds, 1),
        "gone_after_s": round(gone - began, 1),
        "gpu_memory_mib": memory,
        "checks": {
            "it_had_never_answered": before["pods"] == 1 and before["ready"] == 0,
            "gone_within_30_s": gone - began <= STOP_LIMIT,
            "the_gpu_memory_is_free": memory["after"] is None or memory["after"] < 100,
        }
        | ({"the_gpu_memory_was_in_use": (memory["before"] or 0) >= 100} if loaded else {}),
    }


async def stop_while_answering(attempt: Attempt, tokens: int) -> dict:
    """Scale down a pod in the middle of an answer. The answer must arrive in full."""
    async with Traffic(attempt) as traffic:
        answer = asyncio.create_task(traffic.ask(tokens, "running"))
        await asyncio.sleep(5)
        running = not answer.done()
        began = time.time()
        gone, _ = await go_to_zero(400)
        sample = await answer
        ended = time.time() - (now() - sample["ended"])
    return {
        "answer_ended_after_s": round(ended - began, 1),
        "gone_after_s": round(gone - began, 1),
        "summary": traffic.summarise([sample]),
        "checks": {
            "the_answer_was_running": running,
            "the_gpu_answered_in_full": sample["problem"] is None
            and sample["backends"] == [traffic.gpu],
            "the_pod_waited_for_it": gone >= ended,
        },
    }


@contextlib.contextmanager
def deaf_mock():
    """The mock ignores SIGTERM meanwhile. The pod is at zero, so nothing restarts."""
    env = {"name": "vllm", "env": [{"name": "IGNORE_SIGTERM", "value": "1"}]}
    patch = {"spec": {"template": {"spec": {"containers": [env]}}}}
    kubectl("patch", "deployment/vllm", "-p", json.dumps(patch))
    try:
        yield
    finally:  # Argo CD does not know the variable, so take it out here
        env["env"][0] = {"name": "IGNORE_SIGTERM", "$patch": "delete"}
        kubectl("patch", "deployment/vllm", "-p", json.dumps(patch))


async def last_request(attempt: Attempt, seconds: float) -> dict:
    """One request, and then the pod must stay for the first part of the cooldown."""
    async with Traffic(attempt) as traffic:
        last = await traffic.ask(4, "last request")
    ended, stayed = time.time(), True
    while time.time() < ended + seconds:
        found = await asyncio.to_thread(state)
        stayed &= found["wanted"] == 1
        await asyncio.sleep(2)
    return {
        "last_request_ended": ended,
        "checks": {
            "the_gpu_answered": last["problem"] is None and last["backends"] == [traffic.gpu],
            "the_pod_stayed": stayed,
        },
    }


async def before_zero(cooldown: int, _: Attempt, done: dict[str, dict]) -> None:
    await same_cluster(_, done)
    late = time.time() - done["quiet"]["last_request_ended"] >= cooldown
    # At zero before the cooldown is a failure for to_zero to report. After it, the moment
    # was missed between two calls.
    if late and state()["wanted"] == 0:
        raise Redo("quiet", "the GPU went to zero while no piece was watching")


async def to_zero(done: dict[str, dict], cooldown: int) -> dict:
    await until(lambda s: s["wanted"] == 0, 440, "scale-down")
    zero, found = time.time(), state()
    idle = zero - done["quiet"]["last_request_ended"]
    return {
        "idle_before_zero_s": round(idle, 2),
        "zero": {"at": zero, "uid": found["uid"], "generation": found["generation"]},
        "checks": {"returned_to_zero_after_the_cooldown": idle >= cooldown},
    }


async def same_cluster(_: Attempt, done: dict[str, dict]) -> None:
    for name in ("zero-1", "idle", "quiet"):
        if name in done and done[name]["cluster"] != cluster_id():
            raise Redo(name, "the cluster was restarted since that piece")


async def still_zero(done: dict[str, dict], seconds: float, wait: float) -> dict:
    """The generation goes up with every scaling, so it also covers the time between pieces."""
    zero, stayed, seen = done["idle"]["zero"], True, 0
    stop = min(zero["at"] + seconds, time.time() + wait)
    while True:
        found = await asyncio.to_thread(state)
        same = (found["uid"], found["generation"]) == (zero["uid"], zero["generation"])
        stayed &= same and found["wanted"] == 0
        seen += 1
        if time.time() >= stop:
            break
        await asyncio.sleep(5)
    after = round(time.time() - zero["at"], 1)
    return {
        "observations": seen,
        "seconds_since_zero": after,
        "checks": {"never_scaled": stayed, "watched_for_long_enough": after >= seconds},
    }


def combine(folder: Path, done: dict[str, dict], names: dict) -> dict:
    samples = [s for n, r in done.items() for s in requests(folder, n, r["attempt"])[0]]
    keys = ("wake_request_s", "reaction_s", "first_gpu_answer_s", "idle_before_zero_s")
    keys += ("longest_s", "seconds_since_zero", "gone_after_s")
    cpu_gpu = (names["cpu_model"], names["gpu_model"])
    return {
        "backends": names,
        "summary": summarise(samples, *cpu_gpu),
        "set_up_requests": summarise(setup_requests(folder), *cpu_gpu),
        "pieces": {n: {k: r[k] for k in keys if k in r} for n, r in done.items()},
        "checks": {
            f"{n}: {c}": ok for n, r in done.items() for c, ok in r.get("checks", {}).items()
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=["cycles", "long", "stop", "idle"])
    parser.add_argument("--count", type=int, default=10, help="cycles")
    parser.add_argument("--cooldown", type=int, default=60, help="not for idle")
    parser.add_argument("--streams", type=int, help="long: how many at once")
    parser.add_argument("--out", type=Path, default=RESULTS)
    parser.add_argument("--new", action="store_true", help="do not continue an unfinished run")
    args = parser.parse_args()
    names = backends()
    mock = names["gpu_model"] == "mock-gpu"
    # The mock sends 10 tokens/s. A T4 is much faster, so there many streams share it.
    streams = args.streams or (1 if mock else 16)
    tokens = (WINDOW + args.cooldown + 20) * 10 if mock else 3800
    in_git = json.loads(kubectl("get", "scaledobject/vllm", "-o", "json"))["spec"]["cooldownPeriod"]

    def short(step):
        """Run it with the short cooldown. Argo CD restores the one in Git afterwards."""

        async def go(*given):
            with argo_paused("berth"):
                change = json.dumps({"spec": {"cooldownPeriod": args.cooldown}})
                kubectl("patch", "scaledobject/vllm", "--type=merge", "--patch", change)
                return await step(*given)

        return go

    config = {"mode": args.mode, "backends": names}
    if args.mode == "cycles":
        config |= {"count": args.count, "cooldown_s": args.cooldown}
        one = short(lambda attempt, _: cycle(attempt, args.cooldown))
        # How long they take with vLLM. If less than that is left after the preparation, the
        # next call runs the piece. Cut off in the middle, it would count as a failure.
        pieces = [Piece(f"cycle-{i}", one, short(cold), 390) for i in range(1, args.count + 1)]
        pieces.append(Piece("drain", short(lambda attempt, _: drain(attempt)), warm, 390))
    elif args.mode == "long":
        config |= {"cooldown_s": args.cooldown, "streams": streams, "tokens": tokens}
        go = short(lambda attempt, _: long_streams(attempt, args.cooldown, streams, tokens))
        pieces = [Piece("long", go, warm, 200 if mock else 400)]
    elif args.mode == "stop":
        # vLLM's own 30 s after SIGTERM could also save a short answer. Only one that ends more
        # than about 42 s after the stop shows that preStop waited for it.
        # Real vLLM: before it handles signals, while it starts the engine (where it hung on
        # the T4), and with the model on the GPU. The last one was 120 s, then 95 s. With the
        # compile cache and the fixed KV cache size a pod had answered by 95 s, so that run failed
        # (2026-12-29T103619-scale-stop). In the 5 cold starts of that design the weights were
        # loaded after 63 to 69 s and the pod was ready after 90 to 96 s.
        moments = [3, 45] if mock else [3, 20, 35, 50, 70]
        config |= {"moments_s": moments, "tokens": 600 if mock else 3800}

        def starting(after: float):
            async def go(attempt: Attempt, _: dict) -> dict:
                if not mock:
                    return await stop_while_starting(attempt, after, loaded=after == moments[-1])
                with argo_paused("berth"), deaf_mock():
                    return await stop_while_starting(attempt, after)

            return go

        pieces = [Piece(f"starting-{s}s", starting(s), cold) for s in moments]
        pieces.append(
            Piece("answering", lambda a, _: stop_while_answering(a, config["tokens"]), warm, 400)
        )
    else:
        config |= {"cooldown_s": in_git, "cooldown": "as in Git"}
        hold = max(0, in_git - 120)  # leaves two minutes and the window to start the next call
        pieces = [
            Piece("quiet", lambda attempt, _: last_request(attempt, hold), warm, hold + 20),
            Piece(
                "idle",
                lambda _, done: to_zero(done, in_git),
                lambda attempt, done: before_zero(in_git, attempt, done),
            ),
            Piece("zero-1", lambda _, done: still_zero(done, 300, 300), same_cluster),
            Piece("zero-2", lambda _, done: still_zero(done, 600, 420), same_cluster),
        ]
    run_pieces(
        f"scale-{args.mode}",
        config,
        pieces,
        lambda folder, done: combine(folder, done, names),
        new=args.new,
        out=args.out,
    )


if __name__ == "__main__":
    main()
