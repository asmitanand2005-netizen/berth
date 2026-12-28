"""Throughput and time to first token of the GPU model, at a fixed number of clients.

Each client sends its next request when the last one has ended. Every level is measured in
blocks, and the levels take turns, so that a slow drift cannot look like an effect of the
number of clients. bench/M6_PLAN.md fixes the sample sizes and the rules.
"""

import argparse
import asyncio
import contextlib
import math
import re
import statistics
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
from cluster import ROOT, backends, gpu_hardware, gpu_state, kubectl
from fallback import ask, finite, make_prompts, percentile
from pieces import RESULTS, Attempt, Piece, attempts, requests
from pieces import main as run_pieces

sys.path.insert(0, str(ROOT / "tests"))
from scale import warm  # noqa: E402

PROMPT_TOKENS = 256
LEVELS = "1:300:4,2:300:4,4:300:4,8:1000:8"  # decided by the owner before any T4 result
TTFT_LIMIT = 1.0  # p99, in seconds, fixed before the first result
CACHED_LIMIT = 0.01  # share of prompt tokens
ON_CPU = "answered by the CPU"
CONNECT = r"^berth_gpu_connect_(failures|retries)_total\{(\S+)\} (\S+)$"


def vllm_counters() -> dict[str, float]:
    """Prefix-cache counters in tokens. Empty for the mock, which has no cache."""
    path = "/api/v1/namespaces/berth/services/vllm:8000/proxy/metrics"
    found = re.findall(
        r"^vllm:prefix_cache_(queries|hits)_total\S* (\S+)$", kubectl("get", "--raw", path), re.M
    )
    return {name: sum(float(v) for n, v in found if n == name) for name, _ in found}


async def connect_counters(http: httpx.AsyncClient) -> dict[str, float]:
    """The router's failed connections to the GPU and its new attempts, by name."""
    text = (await http.get("/metrics")).text
    return {
        " ".join([kind, *re.findall(r'"(\w+)"', labels)]): float(value)
        for kind, labels, value in re.findall(CONNECT, text, re.M)
    }


def grown(before: dict[str, float], after: dict[str, float]) -> dict[str, float] | None:
    """None if the router restarted or does not count them: unknown is not the same as none."""
    if not after or before.keys() != after.keys() or any(after[k] < before[k] for k in after):
        return None
    return {key: after[key] - before[key] for key in after}


def cpu_seconds() -> float:
    stat = kubectl("exec", "deploy/vllm", "--", "cat", "/sys/fs/cgroup/cpu.stat")
    return int(re.search(r"usage_usec (\d+)", stat)[1]) / 1e6


@contextlib.contextmanager
def gpu_watched(use: dict) -> Iterator[None]:
    """Mean GPU use in percent, once a second, from one long-running nvidia-smi."""
    if not gpu_hardware():
        yield
        return
    command = ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"]
    watch = subprocess.Popen([*command, "--loop=1"], stdout=subprocess.PIPE, text=True)
    try:
        yield
    finally:
        watch.terminate()
        seen = [int(line) for line in watch.communicate()[0].split("\n")[:-1] if line.isdigit()]
        use["gpu_use_percent"] = round(statistics.mean(seen), 1) if seen else None


def summarise(samples: list[dict], seconds: float) -> dict:
    ok = [s for s in samples if s["error"] is None]
    # A failed request is an infinitely slow one, so it can only make the percentiles worse.
    ttft = [s["ttft_s"] if s["error"] is None else math.inf for s in samples] or [math.inf]
    return {
        "requests": len(samples),
        "ok": len(ok),
        "refused": sum(s["status"] == 503 for s in samples),
        "answered_by_cpu": sum(s["error"] == ON_CPU for s in samples),
        "failed": sum(s["error"] not in (None, ON_CPU) and s["status"] != 503 for s in samples),
        "ttft_p50_s": finite(percentile(ttft, 50)),
        "ttft_p95_s": finite(percentile(ttft, 95)),
        "ttft_p99_s": finite(percentile(ttft, 99)),
        "ttft_max_s": finite(max(ttft)),
        "total_p50_s": finite(percentile([s["total_s"] for s in ok], 50)) if ok else None,
        "output_tokens_per_s": finite(sum(s["output_tokens"] for s in ok) / seconds),
        "duration_s": finite(seconds),
    }


def judged(sample: dict, names: dict) -> dict:
    """An answer from the CPU is a failure of the GPU: the router could not connect to it."""
    if sample["error"] is None and sample["model"] == names["cpu_model"]:
        return sample | {"error": ON_CPU}
    return sample


def right_size(sample: dict, model: str, output_tokens: int, real: bool) -> bool:
    """The mock counts words, not tokens, so its prompt size says nothing."""
    return (
        sample["model"] == model
        and sample["output_tokens"] == output_tokens
        and (not real or sample["prompt_tokens"] == PROMPT_TOKENS)
    )


async def block(
    attempt: Attempt, clients: int, count: int, output_tokens: int, names: dict, url: str, seed: int
) -> dict:
    # A repeated block needs new prompts: vLLM may still have the old ones in its cache.
    seed = f"{seed} {attempt.path.parent.name} {attempt.path.stem}"
    texts = make_prompts(PROMPT_TOKENS, count + 2 * clients, seed)
    samples: list[dict] = []
    async with httpx.AsyncClient(base_url=url, timeout=300) as http:

        async def client(tag: str, left: list[str]) -> None:
            while left:
                n = attempt.sent(tag)
                sample = judged(await ask(http, left.pop(), output_tokens), names) | {"tag": tag}
                samples.append(sample)
                attempt.ended(n, sample)

        async def load(tag: str, left: list[str]) -> None:
            await asyncio.gather(*(client(tag, left) for _ in range(clients)))

        connects = await connect_counters(http)
        await load("warm-up", texts[count:])
        counters, cpu, use = vllm_counters(), cpu_seconds(), {}
        with gpu_watched(use):
            started = time.perf_counter()
            await load("measured", texts[:count])
            seconds = time.perf_counter() - started
        cpu = cpu_seconds() - cpu
        after = vllm_counters()
        connects = grown(connects, await connect_counters(http))
    measured = [s for s in samples if s["tag"] == "measured"]
    real = names["gpu"] == "real vLLM"
    cached = {name: after[name] - counters.get(name, 0) for name in after}
    return {
        "clients": clients,
        "seed": seed,
        "seconds": seconds,
        "summary": summarise(measured, seconds),
        "vllm_cpus_used": round(cpu / seconds, 2),
        "prefix_cache_tokens": cached,
        "gpu_connections_with_warm_up": connects,
        **use,
        "checks": {
            "every_planned_request_was_sent": len(measured) == count,
            "every_answer_had_the_planned_size_and_model": all(
                right_size(s, names["gpu_model"], output_tokens, real)
                for s in samples
                if s["error"] is None
            ),
            # Unknown is not the same as none, so real vLLM must report it.
            "prompts_did_not_come_from_the_cache": (not real and not cached)
            or cached.get("hits", math.inf) <= CACHED_LIMIT * cached.get("queries", 0),
            "no_container_restarted": gpu_state()["restarts"] == 0,
        },
    }


def total(blocks: list[dict[str, float] | None]) -> dict[str, float] | None:
    if not blocks or None in blocks:
        return None
    return {key: sum(block[key] for block in blocks) for key in blocks[0]}


def headline(levels: dict[str, dict]) -> dict:
    """The rule of bench/M6_PLAN.md, section 2."""
    fit = {
        name: level
        for name, level in levels.items()
        if level["complete"]
        and level["ttft_p99_s"] is not None
        and level["ttft_p99_s"] <= TTFT_LIMIT
    }
    best = max(fit, key=lambda name: fit[name]["output_tokens_per_s"]) if fit else None
    return {
        "rule": f"most tokens/s with a p99 time to first token of {TTFT_LIMIT} s or less",
        "clients": int(best) if best else None,
        "output_tokens_per_s": fit[best]["output_tokens_per_s"] if best else None,
    }


def parse_levels(text: str) -> dict[int, tuple[int, int]]:
    """CLIENTS:REQUESTS:BLOCKS, comma-separated."""
    levels = {}
    for level in text.split(","):
        clients, count, blocks = map(int, level.split(":"))
        if count % blocks:
            raise ValueError(f"{count} requests do not split into {blocks} equal blocks")
        levels[clients] = (count, blocks)
    return levels


def order(levels: dict[int, tuple[int, int]]) -> list[tuple[int, int]]:
    """(clients, block number), with the blocks of every level spread evenly over the run."""
    every = [(c, n) for c, (_, blocks) in levels.items() for n in range(1, blocks + 1)]
    return sorted(every, key=lambda at: ((at[1] - 0.5) / levels[at[0]][1], at[0]))


def combine(folder: Path, done: dict[str, dict], names: dict, counts: dict[str, int]) -> dict:
    """One result per level, from every single request of its blocks."""
    groups: dict[str, dict] = {}
    for name, piece in done.items():
        group = groups.setdefault(
            name.split("-")[0].removesuffix("clients"),
            {"samples": [], "seconds": 0.0, "blocks": {}, "errors": [], "lost": 0, "passed": True}
            | {"connects": []},
        )
        found, _ = requests(folder, name, piece["attempt"])
        group["samples"] += [s for s in found if s["tag"] == "measured"]
        # Without its time, a broken block would make the level look faster than it was.
        group["seconds"] += piece.get("seconds", math.nan)
        group["passed"] &= piece["passed"]
        group["blocks"][name] = {
            key: piece.get(key) for key in ("summary", "vllm_cpus_used", "gpu_use_percent")
        }
        group["connects"].append(piece.get("gpu_connections_with_warm_up"))
        group["errors"] += [piece["error"]] if "error" in piece else []
        group["lost"] += sum(a.get("requests_cut_off", 0) for a in attempts(folder, name))
    levels = {
        clients: summarise(group["samples"], group["seconds"])
        | {
            "complete": group["passed"] and len(group["samples"]) == counts[clients],
            "piece_errors": group["errors"],
            "requests_cut_off_by_interruptions": group["lost"],
            # Next to the failures, so that a retry cannot hide the problem.
            "gpu_connections_with_warm_up": total(group["connects"]),
            "blocks": group["blocks"],
        }
        for clients, group in groups.items()
    }
    return {
        "backends": names,
        "levels": levels,
        "headline": headline(levels),
        "checks": {
            f"{clients} clients: every planned request was sent": level["requests"]
            == counts[clients]
            for clients, level in levels.items()
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--levels",
        type=parse_levels,
        default=LEVELS,
        help="comma-separated CLIENTS:REQUESTS:BLOCKS (default: %(default)s)",
    )
    parser.add_argument("--output-tokens", type=int, default=128)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--out", type=Path, default=RESULTS)
    parser.add_argument("--new", action="store_true", help="do not continue an unfinished run")
    args = parser.parse_args()
    names = backends()

    def piece(clients: int, number: int, seed: int) -> Piece:
        requests_per_level, blocks = args.levels[clients]
        count = requests_per_level // blocks

        async def go(attempt: Attempt, _: dict) -> dict:
            return await block(attempt, clients, count, args.output_tokens, names, args.url, seed)

        # A cold GPU takes most of a call to wake, and the next call then runs the block.
        return Piece(f"{clients}clients-{number}", go, warm, 300)

    pieces: list[Piece] = []
    for clients, number in order(args.levels):
        # Another seed for every piece, so no prompt comes back.
        pieces.append(piece(clients, number, args.seed + len(pieces)))
    counts = {str(clients): count for clients, (count, _) in args.levels.items()}
    run_pieces(
        "throughput",
        {
            "requests_per_level": counts,
            "blocks_per_level": {str(c): blocks for c, (_, blocks) in args.levels.items()},
            "prompt_tokens": PROMPT_TOKENS,
            "output_tokens": args.output_tokens,
            "ttft_p99_limit_s": TTFT_LIMIT,
            "seed": args.seed,
            "backends": names,
            "measured_at": "client on the Studio, through the router",
        },
        pieces,
        lambda folder, done: combine(folder, done, names, counts),
        new=args.new,
        out=args.out,
    )


if __name__ == "__main__":
    main()
