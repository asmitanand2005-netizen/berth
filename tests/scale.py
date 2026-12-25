"""Scale-to-zero checks against the running cluster with the mock GPU.

  cycles: cold -> warm -> cold, many times, with a short cooldown and traffic
          during every switch of backend.
  full:   one cycle at the cooldown in Git, with a stream longer than the
          cooldown, then ten quiet minutes at zero.

Writes bench/results/<date>-<sha>-scale-<mode>.json. The timings describe KEDA and
Kubernetes. They say nothing about a real GPU.
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
CACHE = Path(os.environ.get("BERTH_CACHE", Path.home() / "berth-cache"))
CPU_MODEL, GPU_MODEL = "Qwen3-0.6B-Q4_K_M", "mock-gpu"
STARTED = time.perf_counter()


def now() -> float:
    return round(time.perf_counter() - STARTED, 2)


def log(text: str) -> None:
    print(f"{now():8.1f}s  {text}", flush=True)


def kubectl(*args: str) -> str:
    env = os.environ | {"KUBECONFIG": str(CACHE / "kubeconfig")}
    command = [str(CACHE / "bin/kubectl"), "-n", "berth", *args]
    return subprocess.run(command, check=True, capture_output=True, text=True, env=env).stdout


def state() -> dict:
    """Wanted replicas, ready pods and all pods (including terminating ones)."""
    deployment = json.loads(kubectl("get", "deployment/vllm", "-o", "json"))
    pods = json.loads(kubectl("get", "pods", "-l", "app=vllm", "-o", "json"))["items"]
    return {
        "wanted": deployment["spec"]["replicas"],
        "ready": deployment["status"].get("readyReplicas", 0),
        "pods": len(pods),
    }


async def until(condition, seconds: float, what: str) -> float:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        if condition(await asyncio.to_thread(state)):
            return now()
        await asyncio.sleep(0.5)
    raise SystemExit(f"timed out after {seconds:.0f} s waiting for {what}: {state()}")


async def ask(client: httpx.AsyncClient, max_tokens: int, tag: str) -> dict:
    """One streamed request. `problem` is set unless it ended on the backend it began on."""
    sample = {"tag": tag, "sent": now(), "status": None, "problem": None, "tokens": 0}
    body = {
        "model": "berth",
        "messages": [{"role": "user", "content": "Tell me about harbours."}],
        "max_tokens": max_tokens,
        "ignore_eos": True,
        "stream": True,
    }
    sources, done, finish = set(), False, None
    try:
        async with client.stream("POST", "/v1/chat/completions", json=body) as reply:
            sample["status"] = reply.status_code
            if reply.status_code != 200:
                sample["problem"] = (await reply.aread()).decode()[:200]
            else:
                async for line in reply.aiter_lines():
                    if line == "data: [DONE]":
                        done = True
                    elif line.startswith("data: {"):
                        event = json.loads(line[6:])
                        sources.add((event["model"], event.get("system_fingerprint")))
                        for choice in event["choices"]:
                            sample["tokens"] += bool(choice["delta"].get("content"))
                            finish = choice["finish_reason"] or finish
    except (httpx.HTTPError, LookupError, ValueError) as error:
        sample["problem"] = repr(error)
    sample["ended"] = now()
    sample["backends"] = sorted({model for model, _ in sources})
    sample["pods"] = sorted({str(pod) for model, pod in sources if model == GPU_MODEL})
    if sample["problem"] is None:
        if len(sources) != 1:
            sample["problem"] = f"answered by {sorted(map(str, sources))}"
        elif not done or finish != "length":
            sample["problem"] = f"cut off: done={done}, finish_reason={finish}"
        elif sources and GPU_MODEL in sample["backends"] and sample["tokens"] != max_tokens:
            sample["problem"] = f"{sample['tokens']} of {max_tokens} tokens arrived"
    return sample


async def cycle(client: httpx.AsyncClient, i: int, lone_wake: bool) -> dict:
    """Start cold, wake with one request, keep traffic up through the switch, go cold."""
    samples: list[dict] = []
    result = {"cycle": i, "lone_wake": lone_wake, "samples": samples}

    wake = await ask(client, 4, "wake")
    samples.append(wake)
    result["wake_request_s"] = round(wake["ended"] - wake["sent"], 2)
    if not lone_wake:
        # The old pod may still be draining. Requests right now must survive that.
        samples += [await ask(client, 8, "during drain") for _ in range(3)]
    scaled = await until(lambda s: s["wanted"] == 1, 120, "scale-up")
    result["reaction_s"] = round(scaled - wake["sent"], 2)

    on_gpu = asyncio.Event()

    async def traffic(worker: int) -> None:
        while not on_gpu.is_set():
            sample = await ask(client, 48, f"during wake {worker}")
            samples.append(sample)
            if sample["backends"] == [GPU_MODEL]:
                result.setdefault("first_gpu_answer_s", round(sample["sent"] - wake["sent"], 2))
                on_gpu.set()

    if lone_wake:
        # No more traffic until the pod is nearly up, to prove one request was enough.
        await asyncio.sleep(75)
    await asyncio.wait_for(asyncio.gather(*(traffic(n) for n in range(2))), 240)
    samples += await asyncio.gather(*(ask(client, 30, "warm") for _ in range(4)))
    quiet = now()
    zero = await until(lambda s: s["wanted"] == 0, 900, "scale-down")
    result["idle_before_zero_s"] = round(zero - quiet, 2)
    return result


def summarise(samples: list[dict]) -> dict:
    admitted = [s for s in samples if s["status"] == 200]
    return {
        "requests": len(samples),
        "admitted": len(admitted),
        "refused_503": sum(s["status"] == 503 for s in samples),
        "admitted_with_problem": sum(s["problem"] is not None for s in admitted),
        "no_answer": sum(s["status"] is None for s in samples),
        "on_cpu": sum(s["backends"] == [CPU_MODEL] for s in admitted),
        "on_gpu": sum(s["backends"] == [GPU_MODEL] for s in admitted),
    }


async def cycles(client: httpx.AsyncClient, count: int, cooldown: int, result: dict) -> bool:
    await until(lambda s: s["wanted"] == 0 and s["pods"] == 0, 900, "a cold start")
    result["cycles"] = []
    for i in range(count):
        lone_wake = i % 2 == 0
        if lone_wake:
            # Let the pod and the previous cycle's demand window disappear completely.
            await until(lambda s: s["pods"] == 0, 120, "the old pod to go")
            await asyncio.sleep(75)
            if state()["wanted"] != 0:
                raise SystemExit("the pod woke up without traffic")
        done = await cycle(client, i, lone_wake)
        summary = summarise(done["samples"])
        log(f"cycle {i}: { {k: v for k, v in done.items() if k != 'samples'} } {summary}")
        for bad in (s for s in done["samples"] if s["problem"]):
            log(f"  problem: {bad}")
        result["cycles"].append(done | {"summary": summary})
    total = summarise([s for c in result["cycles"] for s in c["samples"]])
    result["summary"] = total
    lone = [c for c in result["cycles"] if c["lone_wake"]]
    checks = {
        "every_admitted_request_finished_where_it_started": total["admitted_with_problem"] == 0
        and total["no_answer"] == 0,
        "one_cpu_request_under_1s_woke_the_pod": all(
            c["wake_request_s"] < 1 and c["samples"][0]["backends"] == [CPU_MODEL] for c in lone
        ),
        "never_scaled_down_before_the_cooldown": all(
            c["idle_before_zero_s"] >= cooldown for c in result["cycles"]
        ),
    }
    result["checks"] = checks
    return all(checks.values())


async def full(client: httpx.AsyncClient, cooldown: int, window: int, result: dict) -> bool:
    await until(lambda s: s["wanted"] == 0 and s["pods"] == 0, 900, "a cold start")
    wake = await ask(client, 4, "wake")
    scaled = await until(lambda s: s["wanted"] == 1, 120, "scale-up")
    ready = await until(lambda s: s["ready"] == 1, 300, "readiness")
    await asyncio.sleep(3)
    # The mock sends about 10 tokens/s, so this outlasts window plus cooldown.
    tokens = (window + cooldown + 60) * 10
    log(f"warm, starting one {tokens}-token stream")
    long = await ask(client, tokens, "long stream")
    quiet = now()
    log(f"long stream took {long['ended'] - long['sent']:.0f} s, problem: {long['problem']}")
    zero = await until(lambda s: s["wanted"] == 0, 900, "scale-down")
    await until(lambda s: s["pods"] == 0, 120, "the pod to go")
    log("at zero, watching for 10 minutes")
    stayed, seen = True, 0
    while now() - zero < 600:
        stayed &= (await asyncio.to_thread(state))["wanted"] == 0
        seen += 1
        await asyncio.sleep(5)
    result |= {
        "samples": [wake, long],
        "reaction_s": round(scaled - wake["sent"], 2),
        "ready_after_s": round(ready - wake["sent"], 2),
        "long_stream_s": round(long["ended"] - long["sent"], 2),
        "idle_before_zero_s": round(zero - quiet, 2),
        "quiet_observations": seen,
    }
    result["checks"] = {
        "stream_longer_than_cooldown_was_not_cut": long["problem"] is None
        and long["backends"] == [GPU_MODEL]
        and long["ended"] - long["sent"] > cooldown,
        "returned_to_zero_after_the_cooldown": zero - quiet >= cooldown,
        "stayed_at_zero_for_10_minutes": stayed,
    }
    return all(result["checks"].values())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=["cycles", "full"])
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--cooldown", type=int, default=60, help="cycles only")
    parser.add_argument("--out", type=Path, default=ROOT / "bench/results")
    args = parser.parse_args()
    git = lambda *a: subprocess.run(  # noqa: E731
        ["git", "-C", str(ROOT), *a], check=True, capture_output=True, text=True
    ).stdout.strip()
    dirty = bool(git("status", "--porcelain", "--untracked-files=no"))
    if dirty and args.out == ROOT / "bench/results":
        sys.exit("commit your changes first: a published result must name the code that made it")

    spec = json.loads(kubectl("get", "scaledobject/vllm", "-o", "json"))["spec"]
    in_git = spec["cooldownPeriod"]
    cooldown = args.cooldown if args.mode == "cycles" else in_git
    sha = git("rev-parse", "--short", "HEAD")
    started = datetime.now(UTC)
    result: dict = {
        "test": f"scale-{args.mode}",
        "backend": "mock GPU, not a real one",
        "started": started.isoformat(timespec="seconds"),
        "git_sha": sha,
        "git_dirty": dirty,
        "cooldown_s": cooldown,
        "cooldown_in_git_s": in_git,
        "scaledobject": spec,
    }

    def patch(seconds: int) -> None:
        change = json.dumps({"spec": {"cooldownPeriod": seconds}})
        kubectl("patch", "scaledobject/vllm", "--type=merge", "--patch", change)

    async def go() -> bool:
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8080", timeout=900) as client:
            if args.mode == "cycles":
                return await cycles(client, args.count, cooldown, result)
            return await full(client, cooldown, 60, result)

    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{started:%Y-%m-%dT%H%M}-{sha}-scale-{args.mode}.json"
    passed = False
    try:
        if cooldown != in_git:
            patch(cooldown)
        passed = asyncio.run(go())
    finally:
        if cooldown != in_git:
            patch(in_git)
        result["completed"] = "checks" in result
        path.write_text(json.dumps(result, indent=1) + "\n")
    log(json.dumps(result["checks"]))
    print(f"{'PASSED' if passed else 'FAILED'}, wrote {path}")
    sys.exit(not passed)


if __name__ == "__main__":
    main()
