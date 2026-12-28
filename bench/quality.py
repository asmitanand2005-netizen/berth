"""How much worse is the CPU model? 200 fixed questions to both, scored by a fixed rule.

The rule does not see which model wrote an answer. bench/M6_PLAN.md has the design, and
bench/quality_prompts.json the questions and where they come from.
"""

import argparse
import hashlib
import json
import random
import re
from pathlib import Path

import httpx
from cluster import ROOT, backends, gpu_held_at_zero
from pieces import RESULTS, Attempt, Piece, requests
from pieces import main as run_pieces
from throughput import warm

QUESTIONS = ROOT / "bench/quality_prompts.json"
OUTPUT_TOKENS = 256  # the router's cap for the CPU
DRAWS = 10_000


def prompt(question: dict) -> str:
    choices = "\n".join(
        f"{letter}. {text}" for letter, text in zip("ABCD", question["choices"], strict=True)
    )
    return f"{question['question']}\n{choices}\nReply with one letter only: A, B, C or D."


def letter(answer: str) -> str | None:
    """The last letter named as the answer, else one at the very start, else the only one."""
    single = r"\b([B-D]\b|A\b(?!\s+(?!is\b)[a-z]))"  # not the article in "A carbon atom"
    one = r"[\s*(]*" + single
    named = re.findall(r"(?i:answer(?:\s+is)?)\s*:?" + one, answer)
    if named:
        return named[-1]
    if found := re.match(one, answer):
        return found[1]
    letters = set(re.findall(single, answer))
    return letters.pop() if len(letters) == 1 else None


async def ask(client: httpx.AsyncClient, question: dict) -> dict:
    sample = {"id": question["id"], "status": None, "error": None}
    body = {
        "model": "berth",
        "messages": [{"role": "user", "content": prompt(question)}],
        "max_tokens": OUTPUT_TOKENS,
        "temperature": 0,
    }
    try:
        reply = await client.post("/v1/chat/completions", json=body)
        sample["status"] = reply.status_code
        if reply.status_code != 200:
            return sample | {"error": reply.text[:300]}
        found = reply.json()
        return sample | {
            "model": found["model"],
            "answer": found["choices"][0]["message"]["content"] or "",
        }
    except (httpx.HTTPError, LookupError, ValueError) as error:
        return sample | {"error": repr(error)}


def interval(pairs: list[tuple[bool, bool]]) -> list[float]:
    """95% interval of GPU minus CPU. Draws questions, so each keeps its two answers."""
    draw = random.Random(1)
    differences = [gpu - cpu for cpu, gpu in pairs]
    means = sorted(
        sum(draw.choices(differences, k=len(differences))) / len(differences) for _ in range(DRAWS)
    )
    return [round(means[int(DRAWS * p)], 4) for p in (0.025, 0.975)]


def score(answers: dict[str, dict[str, dict]], questions: list[dict]) -> dict:
    """answers: backend -> question id -> sample. A failed or missing answer is wrong."""

    def right(backend: str, question: dict) -> bool:
        return (
            letter(answers[backend].get(question["id"], {}).get("answer", ""))
            == (question["answer"])
        )

    pairs = [(right("cpu", q), right("gpu", q)) for q in questions]
    count = len(pairs)
    return {
        "questions": count,
        "correct_share": {
            "cpu": round(sum(cpu for cpu, _ in pairs) / count, 4),
            "gpu": round(sum(gpu for _, gpu in pairs) / count, 4),
        },
        "gpu_minus_cpu": round(sum(gpu - cpu for cpu, gpu in pairs) / count, 4),
        "gpu_minus_cpu_95_percent_interval": interval(pairs),
        "only_cpu_right": sum(cpu and not gpu for cpu, gpu in pairs),
        "only_gpu_right": sum(gpu and not cpu for cpu, gpu in pairs),
        "answers_without_a_letter": {
            backend: sum(s["error"] is None and letter(s["answer"]) is None for s in found.values())
            for backend, found in answers.items()
        },
        "failed": {b: sum(s["error"] is not None for s in f.values()) for b, f in answers.items()},
    }


def combine(folder: Path, done: dict[str, dict], names: dict, questions: list[dict]) -> dict:
    answers: dict[str, dict[str, dict]] = {"cpu": {}, "gpu": {}}
    for name, piece in done.items():
        found, _ = requests(folder, name, piece["attempt"])
        answers[name.split("-")[0]] |= {s["id"]: s for s in found}
    return {
        "backends": names,
        "score": score(answers, questions),
        "checks": {
            f"{backend}: every question was asked": len(found) == len(questions)
            for backend, found in answers.items()
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--piece", type=int, default=50, help="questions per piece")
    parser.add_argument("--questions", type=int, default=200, help="fewer only to rehearse")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--out", type=Path, default=RESULTS)
    parser.add_argument("--new", action="store_true", help="do not continue an unfinished run")
    args = parser.parse_args()
    names = backends()
    questions = json.loads(QUESTIONS.read_text())["questions"][: args.questions]

    async def run(attempt: Attempt, backend: str, some: list[dict]) -> dict:
        samples = []
        async with httpx.AsyncClient(base_url=args.url, timeout=300) as client:
            for question in some:  # one at a time: the CPU has one slot
                n = attempt.sent(backend)
                samples.append(await ask(client, question))
                attempt.ended(n, samples[-1])
        return {
            "answered": sum(s["error"] is None for s in samples),
            "checks": {
                "every_question_was_answered": all(s["error"] is None for s in samples),
                "by_the_planned_model": all(
                    s["model"] == names[f"{backend}_model"] for s in samples if s["error"] is None
                ),
            },
        }

    def piece(backend: str, start: int) -> Piece:
        some = questions[start : start + args.piece]
        name = f"{backend}-{start // args.piece + 1}"

        async def on_gpu(attempt: Attempt, _: dict) -> dict:
            return await run(attempt, "gpu", some)

        async def on_cpu(attempt: Attempt, _: dict) -> dict:
            with gpu_held_at_zero():
                return await run(attempt, "cpu", some)

        if backend == "gpu":
            return Piece(name, on_gpu, warm, 200)
        return Piece(name, on_cpu)

    starts = range(0, len(questions), args.piece)
    run_pieces(
        "quality",
        {
            "questions": len(questions),
            "questions_sha256": hashlib.sha256(QUESTIONS.read_bytes()).hexdigest(),
            "questions_per_piece": args.piece,
            "output_tokens": OUTPUT_TOKENS,
            "backends": names,
        },
        [piece(backend, start) for backend in ("gpu", "cpu") for start in starts],
        lambda folder, done: combine(folder, done, names, questions),
        new=args.new,
        out=args.out,
    )


if __name__ == "__main__":
    main()
