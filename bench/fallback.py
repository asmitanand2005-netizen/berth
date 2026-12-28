"""Fallback benchmark: how fast does the CPU model answer while the GPU wakes up?

Sends streaming requests through the router and measures TTFT at the client, from
just before the request is sent to the first nonempty content token. That includes
the router's token count. Each piece patches the llama-cpp Deployment; the version in
Git is put back at the end. pieces.py explains how a run is split and continued.
"""

import argparse
import asyncio
import json
import math
import random
import time
from pathlib import Path

import httpx
from cluster import CACHE, argo_paused, gpu_hardware, gpu_held_at_zero, kubectl
from pieces import RESULTS, Attempt, Piece, attempts, requests
from pieces import main as run_pieces
from tokenizers import CompiledTokenizer, Tokenizer

MODELS = {"1.7B": "Qwen3-1.7B-Q4_K_M", "0.6B": "Qwen3-0.6B-Q4_K_M"}
PROMPT_TOKENS = 256
OUTPUT_TOKENS = 64
KEEP_TWO_SECONDS = 2.5
DECIDING_REQUESTS = 200


class Prompts:
    """Random single-token words. Every prompt starts with a different first token."""

    def __init__(self, tokenizer: CompiledTokenizer, seed: int | str) -> None:
        self.tokenizer = tokenizer
        self.random = random.Random(seed)
        vocab = tokenizer.get_vocab()
        words = sorted(w for w in vocab if w.isascii() and w.isalpha() and 4 <= len(w) <= 8)
        self.middle = [w for w in words if w.islower() and "Ġ" + w in vocab]
        self.first = [w for w in words if w[0].isupper() and w[1:].islower()]
        self.random.shuffle(self.first)

    def make(self, user_tokens: int) -> str:
        while True:
            text = " ".join(
                [self.first.pop(), *self.random.choices(self.middle, k=user_tokens - 1)]
            )
            if len(self.tokenizer.encode(text, add_special_tokens=False).ids) == user_tokens:
                return text


def make_prompts(prompt_tokens: int, count: int, seed: int | str) -> list[str]:
    path = CACHE / "models/qwen3-tokenizer.json"
    prompts = Prompts(Tokenizer.from_file(str(path)).compile(), seed)
    # The chat template adds the rest. The servers' own count confirms the total.
    template = "<|im_start|>user\n<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
    extra = len(prompts.tokenizer.encode(template, add_special_tokens=False).ids)
    return [prompts.make(prompt_tokens - extra) for _ in range(count)]


def percentile(values: list[float], p: float) -> float:
    """Nearest rank, so the result is always a value that was really measured."""
    return sorted(values)[math.ceil(p / 100 * len(values)) - 1]


def summarise(samples: list[dict]) -> dict:
    ok = [s for s in samples if s["error"] is None]
    # A failed request is an infinitely slow one, so it can only make p95 worse.
    ttft = [s["ttft_s"] if s["error"] is None else math.inf for s in samples]
    p95 = percentile(ttft, 95)
    return {
        "requests": len(samples),
        "ok": len(ok),
        "refused": sum(s["status"] == 503 for s in samples),
        "failed": sum(s["error"] is not None and s["status"] != 503 for s in samples),
        "ttft_p50_s": finite(percentile(ttft, 50)),
        "ttft_p95_s": finite(p95),
        "ttft_max_s": finite(max(ttft)),
        "total_p95_s": finite(percentile([s["total_s"] for s in ok], 95)) if ok else None,
    }


def finite(value: float) -> float | None:
    return round(value, 4) if math.isfinite(value) else None


def rule(runs: dict[str, dict], prompt_tokens: int, on_t4: bool) -> dict | None:
    """How many requests the router may send to the CPU at once (DECISIONS.md, D18).

    Fixed before any T4 result. It decides on the T4 machine; elsewhere it only shows what
    the rule would say. router/tests/test_bench.py holds the router to it.
    """
    two = [run for key, run in runs.items() if key.startswith("0.6B-2cpu-2at-once")]
    if prompt_tokens != PROMPT_TOKENS or not two:
        return None
    # A piece that ran out of time left requests unsent: this CPU is far too slow for two.
    # Any other error says nothing about speed, so such a run decides nothing.
    errors = [error for error in two[0]["piece_errors"] if "TimeoutError" not in error]
    unsent = two[0]["requests"] < two[0]["planned_requests"]
    p95 = None if unsent else two[0]["ttft_p95_s"]  # also None if too many requests failed
    return {
        "rule": f"2 at once if their p95 is {KEEP_TWO_SECONDS} s or less, otherwise 1",
        "cpu_max_concurrent": 2 if p95 is not None and p95 <= KEEP_TWO_SECONDS else 1,
        "decides": on_t4 and two[0]["planned_requests"] >= DECIDING_REQUESTS and not errors,
    }


async def ask(client: httpx.AsyncClient, prompt: str, tokens: int = OUTPUT_TOKENS) -> dict:
    body = {
        "model": "berth",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": tokens,
        "ignore_eos": True,  # fixes the output length
        "cache_prompt": False,
        "temperature": 0,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    sample = {"status": None, "error": None, "ttft_s": None, "total_s": None}
    started = time.perf_counter()
    try:
        async with client.stream("POST", "/v1/chat/completions", json=body) as reply:
            sample["status"] = reply.status_code
            if reply.status_code != 200:
                sample["error"] = (await reply.aread()).decode()[:300]
                return sample
            async for line in reply.aiter_lines():
                if not line.startswith("data: {"):
                    continue
                event = json.loads(line[6:])
                choices = event.get("choices")
                if sample["ttft_s"] is None and choices and choices[0]["delta"].get("content"):
                    sample["ttft_s"] = round(time.perf_counter() - started, 4)
                if usage := event.get("usage"):
                    sample["model"] = event["model"]
                    sample["prompt_tokens"] = usage["prompt_tokens"]
                    sample["output_tokens"] = usage["completion_tokens"]
                    # vLLM and the mock leave the details out.
                    details = usage.get("prompt_tokens_details") or {}
                    sample["cached_tokens"] = details.get("cached_tokens")
        sample["total_s"] = round(time.perf_counter() - started, 4)
        if sample["ttft_s"] is None:
            sample["error"] = "no content token"
    except (httpx.HTTPError, LookupError, ValueError) as error:
        sample["error"] = repr(error)
    return sample


def check_samples(samples: list[dict], model: str, prompt_tokens: int = PROMPT_TOKENS) -> None:
    """Stop if a run did not measure what it claims to."""
    want = {
        "prompt_tokens": prompt_tokens,
        "output_tokens": OUTPUT_TOKENS,
        "cached_tokens": 0,
        "model": model,
    }
    for sample in samples:
        if sample["error"] is None:
            got = {key: sample.get(key) for key in want}
            if got != want:
                raise ValueError(f"invalid sample, expected {want}, got {got}")


def cpu_library() -> str:
    """The build of llama.cpp's CPU code in use, for example sapphirerapids."""
    maps = kubectl("exec", "deploy/llama-cpp", "--", "cat", "/proc/1/maps")
    return next(line.split("/")[-1] for line in maps.splitlines() if "libggml-cpu" in line)


def cpu_stat() -> dict[str, int]:
    text = kubectl("exec", "deploy/llama-cpp", "--", "cat", "/sys/fs/cgroup/cpu.stat")
    stat = dict(line.split() for line in text.splitlines())
    return {k: int(stat[k]) for k in ("usage_usec", "nr_periods", "nr_throttled", "throttled_usec")}


def deploy(model: str, cpus: int) -> None:
    name = MODELS[model]
    container = {
        "name": "llama-cpp",
        "resources": {"requests": {"cpu": str(cpus)}, "limits": {"cpu": str(cpus)}},
        "env": [
            {"name": "LLAMA_ARG_MODEL", "value": f"/models/{name}.gguf"},
            {"name": "LLAMA_ARG_ALIAS", "value": name},
        ],
    }
    patch = {"spec": {"template": {"spec": {"containers": [container]}}}}
    kubectl("patch", "deployment/llama-cpp", "--patch", json.dumps(patch))
    kubectl("rollout", "status", "deployment/llama-cpp", "--timeout=180s")


async def run(
    attempt: Attempt,
    model: str,
    cpus: int,
    concurrency: int,
    prompt_tokens: int,
    count: int,
    url: str,
    seed: int,
) -> dict:
    deploy(model, cpus)
    texts = make_prompts(prompt_tokens, count + 2 * concurrency, seed)
    samples: list[dict] = []

    async with httpx.AsyncClient(base_url=url, timeout=300) as client:

        async def worker(tag: str, target: list[dict], left: list[str]) -> None:
            while left:
                n = attempt.sent(tag)
                target.append(await ask(client, left.pop()) | {"tag": tag})
                attempt.ended(n, target[-1])

        async def load(tag: str, left: list[str]) -> list[dict]:
            target: list[dict] = []
            await asyncio.gather(*(worker(tag, target, left) for _ in range(concurrency)))
            return target

        warmup = await load("warm-up", texts[count:])
        before, started = cpu_stat(), time.perf_counter()
        samples = await load("measured", texts[:count])
        seconds, after = time.perf_counter() - started, cpu_stat()

    check_samples(warmup + samples, MODELS[model], prompt_tokens)
    summary = summarise(samples)
    cpu = {key: after[key] - before[key] for key in before}
    return {
        "model": MODELS[model],
        "cpu_limit": cpus,
        "llama_threads": int(
            kubectl("exec", "deploy/llama-cpp", "--", "printenv", "LLAMA_ARG_THREADS")
        ),
        "llama_cpu_library": cpu_library(),
        "concurrency": concurrency,
        "prompt_tokens": prompt_tokens,
        "summary": summary
        | {
            "planned_requests": count,
            "duration_s": round(seconds, 2),
            "output_tokens_per_s": round(
                sum(s["error"] is None for s in samples) * OUTPUT_TOKENS / seconds, 2
            ),
            "cpus_used": round(cpu["usage_usec"] / seconds / 1e6, 2),
            "throttled_share_of_periods": round(cpu["nr_throttled"] / max(cpu["nr_periods"], 1), 4),
        },
        "cpu_stat": cpu,
        "warmup_requests": len(warmup),
        # A piece fails only if it measured something else than planned.
        "checks": {"every_answer_had_the_planned_size": True},
    }


def versions() -> dict:
    image = "jsonpath={.spec.template.spec.containers[0].image}"
    return {
        "llama_cpp_image": kubectl("get", "deploy/llama-cpp", "-o", image),
        "router_image": kubectl("get", "deploy/router", "-o", image),
        "kubernetes": json.loads(kubectl("version", "-o", "json"))["serverVersion"]["gitVersion"],
    }


def combine(folder: Path, done: dict[str, dict], prompt_tokens: int, count: int) -> dict:
    """One result per model and concurrency, from every single request of its pieces."""
    groups: dict[str, dict] = {}
    for name, piece in done.items():
        samples, _ = requests(folder, name, piece["attempt"])
        measured = [s for s in samples if s["tag"] == "measured"]
        group = groups.setdefault(name.rsplit("-", 1)[0], {"samples": [], "pieces": {}})
        group["samples"] += measured
        group["pieces"][name] = piece.get("summary")
        group.setdefault("errors", []).extend([piece["error"]] if "error" in piece else [])
        group["lost"] = group.get("lost", 0) + sum(
            a.get("requests_cut_off", 0) for a in attempts(folder, name)
        )
    runs = {}
    for key, group in groups.items():
        summary = summarise(group["samples"]) | {
            "planned_requests": count,
            "requests_cut_off_by_interruptions": group["lost"],
            "piece_errors": group["errors"],
        }
        runs[key] = summary | {"pieces": group["pieces"]}
    return {
        "runs": runs,
        "versions": versions(),
        "concurrency_rule": rule(runs, prompt_tokens, gpu_hardware() is not None),
        "checks": {
            f"{key}: every planned request was sent": run["requests"] == count
            for key, run in runs.items()
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--runs",
        default="0.6B:2:1",  # one slot, by D18
        help="comma-separated MODEL:CPUS:CONCURRENCY (default: %(default)s)",
    )
    parser.add_argument("--prompt-tokens", type=int, default=PROMPT_TOKENS)
    parser.add_argument("--requests", type=int, default=200, help="per run")
    parser.add_argument("--piece", type=int, default=40, help="requests per piece")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--out", type=Path, default=RESULTS)
    parser.add_argument("--new", action="store_true", help="do not continue an unfinished run")
    args = parser.parse_args()

    def piece(name: str, model: str, cpus: int, concurrency: int, count: int, seed: int) -> Piece:
        async def go(attempt: Attempt, _: dict) -> dict:
            with argo_paused("berth"), gpu_held_at_zero():
                return await run(
                    attempt,
                    model,
                    cpus,
                    concurrency,
                    args.prompt_tokens,
                    count,
                    args.url,
                    seed,
                )

        return Piece(name, go)

    pieces = []
    for spec in args.runs.split(","):
        model, cpus, concurrency = spec.split(":")
        for i, start in enumerate(range(0, args.requests, args.piece), 1):
            count = min(args.piece, args.requests - start)
            name = f"{model}-{cpus}cpu-{concurrency}at-once-{i}"
            # Another seed for every piece, so no prompt comes back.
            pieces.append(
                piece(name, model, int(cpus), int(concurrency), count, args.seed + len(pieces))
            )
    config = {
        "runs": args.runs,
        "prompt_tokens": args.prompt_tokens,
        "output_tokens": OUTPUT_TOKENS,
        "requests_per_run": args.requests,
        "requests_per_piece": args.piece,
        "keep_two_at_once_up_to_s": KEEP_TWO_SECONDS,
        "seed": args.seed,
        "measured_at": "client on the Studio, through the router",
    }
    run_pieces(
        f"fallback-{args.prompt_tokens}",
        config,
        pieces,
        lambda folder, done: combine(folder, done, args.prompt_tokens, args.requests),
        new=args.new,
        out=args.out,
    )


if __name__ == "__main__":
    main()
