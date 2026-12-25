"""Fallback test: is a CPU model fast enough to answer while the GPU wakes up?

Sends streaming requests through the router and measures TTFT at the client, from
just before the request is sent to the first nonempty content token. That includes
the router's token count. Each run patches the llama-cpp Deployment; the version in
Git is put back at the end.
"""

import argparse
import asyncio
import fcntl
import json
import math
import os
import platform
import random
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
from tokenizers import CompiledTokenizer, Tokenizer

ROOT = Path(__file__).resolve().parent.parent
CACHE = Path(os.environ.get("BERTH_CACHE", Path.home() / "berth-cache"))
MODELS = {"1.7B": "Qwen3-1.7B-Q4_K_M", "0.6B": "Qwen3-0.6B-Q4_K_M"}
PROMPT_TOKENS = 256
OUTPUT_TOKENS = 64
LIMIT_SECONDS = 2.0
DECIDING_CONCURRENCY = 2
MIN_SAMPLES = 40
CPU_FLAGS = ("avx2", "avx512f", "avx512_vnni", "avx512_bf16", "amx_int8", "amx_bf16")


def sh(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()


def kubectl(*args: str) -> str:
    env = {"KUBECONFIG": str(CACHE / "kubeconfig")}
    return subprocess.run(
        [str(CACHE / "bin/kubectl"), "-n", "berth", *args],
        check=True,
        capture_output=True,
        text=True,
        env=os.environ | env,
    ).stdout.strip()


class Prompts:
    """Random single-token words. Every prompt starts with a different first token."""

    def __init__(self, tokenizer: CompiledTokenizer, seed: int) -> None:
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
        "passes": p95 < LIMIT_SECONDS,
    }


def finite(value: float) -> float | None:
    return round(value, 4) if math.isfinite(value) else None


def cannot_pass(samples: list[dict], planned: int, prompt_tokens: int = PROMPT_TOKENS) -> bool:
    """True once the p95 of all planned requests is certain to miss the limit.

    The limit is only defined for 256-token prompts, so other lengths never stop early.
    """
    if prompt_tokens != PROMPT_TOKENS:
        return False
    allowed = planned - math.ceil(0.95 * planned)
    misses = sum(s["error"] is not None or s["ttft_s"] >= LIMIT_SECONDS for s in samples)
    return len(samples) >= MIN_SAMPLES and misses > allowed


async def ask(client: httpx.AsyncClient, prompt: str) -> dict:
    body = {
        "model": "berth",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": OUTPUT_TOKENS,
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
                    sample["cached_tokens"] = usage["prompt_tokens_details"]["cached_tokens"]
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
                raise SystemExit(f"invalid sample, expected {want}, got {got}")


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
    model: str, cpus: int, concurrency: int, prompt_tokens: int, count: int, url: str, seed: int
) -> dict:
    deploy(model, cpus)
    prompts = Prompts(
        Tokenizer.from_file(str(CACHE / "models/qwen3-tokenizer.json")).compile(), seed
    )
    # The chat template adds the rest. check_samples confirms the total.
    template = "<|im_start|>user\n<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
    extra = len(prompts.tokenizer.encode(template, add_special_tokens=False).ids)
    texts = [prompts.make(prompt_tokens - extra) for _ in range(count + 2 * concurrency)]
    samples: list[dict] = []

    async with httpx.AsyncClient(base_url=url, timeout=300) as client:

        async def worker(target: list[dict], left: list[str]) -> None:
            while left and not cannot_pass(target, count, prompt_tokens):
                target.append(await ask(client, left.pop()))

        async def load(left: list[str]) -> list[dict]:
            target: list[dict] = []
            await asyncio.gather(*(worker(target, left) for _ in range(concurrency)))
            return target

        warmup = await load(texts[count:])
        before, started = cpu_stat(), time.perf_counter()
        samples = await load(texts[:count])
        seconds, after = time.perf_counter() - started, cpu_stat()

    check_samples(warmup + samples, MODELS[model], prompt_tokens)
    summary = summarise(samples)
    if prompt_tokens != PROMPT_TOKENS:
        summary["passes"] = None  # the limit is only defined for 256-token prompts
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
            "stopped_early": len(samples) < count,
            "duration_s": round(seconds, 2),
            "output_tokens_per_s": round(
                sum(s["error"] is None for s in samples) * OUTPUT_TOKENS / seconds, 2
            ),
            "cpus_used": round(cpu["usage_usec"] / seconds / 1e6, 2),
            "throttled_share_of_periods": round(cpu["nr_throttled"] / max(cpu["nr_periods"], 1), 4),
        },
        "cpu_stat": cpu,
        "warmup_requests": len(warmup),
        "samples": samples,
    }


def hardware() -> dict:
    info = Path("/proc/cpuinfo").read_text()
    field = lambda name: next(  # noqa: E731
        line.split(":", 1)[1].strip() for line in info.splitlines() if line.startswith(name)
    )
    flags = field("flags").split()
    return {
        "cpu_model": field("model name"),
        "vcpus": os.cpu_count(),
        "cpu_flags": [f for f in CPU_FLAGS if f in flags],
        "memory_bytes": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"),
        "kernel": platform.release(),
        "gpu": None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--runs",
        default="0.6B:2:2",
        help="comma-separated MODEL:CPUS:CONCURRENCY (default: %(default)s)",
    )
    parser.add_argument("--prompt-tokens", type=int, default=PROMPT_TOKENS)
    parser.add_argument("--requests", type=int, default=200, help="per run")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--out", type=Path, default=ROOT / "bench/results")
    args = parser.parse_args()
    runs = [(m, int(cpu), int(c)) for m, cpu, c in (r.split(":") for r in args.runs.split(","))]

    # Two runs at once would fill each other's slots and spoil both results.
    lock = open(CACHE / "bench.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("another benchmark is running")

    now = datetime.now(UTC)
    sha = sh("git", "-C", str(ROOT), "rev-parse", "--short", "HEAD")
    dirty = bool(sh("git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=no"))
    if dirty and args.out == ROOT / "bench/results":
        sys.exit("commit your changes first: a published result must name the code that made it")
    result = {
        "benchmark": "fallback",
        "started": now.isoformat(timespec="seconds"),
        "git_sha": sha,
        "git_dirty": dirty,
        "hardware": hardware(),
        "versions": {
            "llama_cpp_image": kubectl(
                "get",
                "deploy/llama-cpp",
                "-o",
                "jsonpath={.spec.template.spec.containers[0].image}",
            ),
            "router_image": kubectl(
                "get", "deploy/router", "-o", "jsonpath={.spec.template.spec.containers[0].image}"
            ),
            "kubernetes": json.loads(kubectl("version", "-o", "json"))["serverVersion"][
                "gitVersion"
            ],
        },
        "config": {
            "prompt_tokens": args.prompt_tokens,
            "output_tokens": OUTPUT_TOKENS,
            "requests_per_run": args.requests,
            "ttft_limit_s": LIMIT_SECONDS,
            "deciding_concurrency": DECIDING_CONCURRENCY,
            "seed": args.seed,
            "measured_at": "client on the Studio, through the router",
            "llama_args": json.loads(
                kubectl(
                    "get",
                    "deploy/llama-cpp",
                    "-o",
                    "jsonpath={.spec.template.spec.containers[0].args}",
                )
            ),
        },
        "runs": [],
    }
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{now:%Y-%m-%dT%H%M}-{sha}-fallback.json"
    try:
        for i, (model, cpus, concurrency) in enumerate(runs):
            print(f"{model}, {cpus} CPUs, {concurrency} concurrent ...", flush=True)
            done = asyncio.run(
                run(
                    model,
                    cpus,
                    concurrency,
                    args.prompt_tokens,
                    args.requests,
                    args.url,
                    args.seed + i,
                )
            )
            print(f"  {json.dumps(done['summary'])}", flush=True)
            result["runs"].append(done)
            path.write_text(json.dumps(result, indent=1) + "\n")
    finally:
        kubectl("apply", "--kustomize", str(ROOT / "deploy/overlays/local"))
        kubectl("rollout", "status", "deployment/llama-cpp", "--timeout=180s")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
