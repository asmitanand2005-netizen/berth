"""Long tests as short pieces that survive an interruption.

The Studio sleeps after ten idle minutes, and that destroys the cluster. So a test is a
fixed list of pieces of at most eight minutes, and one call runs one piece:

  bench/results/<start>-<test>/
    run.json            the plan, fixed before the first piece: config, code, machine
    <piece>.<n>.json    attempt n: running, finished or interrupted
    <piece>.<n>.jsonl   every request, one line before it is sent and one when it ends
    summary.json        written after the last piece, from all of the above

The same command again continues where the last one stopped. Rules that keep this honest:
a finished piece is never repeated, even if it failed; an interrupted one is repeated, and
its lost requests stay on record; pieces from different code or machines are never mixed.
"""

import asyncio
import fcntl
import hashlib
import json
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from cluster import CACHE, ROOT, git, hardware, sh

RESULTS = ROOT / "bench/results"
LIMIT_SECONDS = 450  # leaves half a minute of the eight to clean up, save and push
CODE = ("router", "mock_gpu", "deploy", "bench", "tests", "scripts", "images", "versions.env")
# Results are not code: an interrupted run leaves files that are not committed yet.
# Nor are the log of T4 hours and the plan, which are written during a session.
CODE_PATHS = (*CODE, ":!bench/results", ":!bench/*.md")


class Redo(Exception):
    """An earlier piece is no longer valid, because the cluster it ran on is gone."""

    def __init__(self, piece: str, reason: str) -> None:
        super().__init__(reason)
        self.piece = piece


@dataclass
class Piece:
    name: str
    # Gets the pieces so far by name. Returns results, with "checks" among them.
    run: Callable[[Attempt, dict[str, dict]], Awaitable[dict]]
    # Brings the cluster into the state the piece starts from. Its requests are written to
    # <piece>.setup-<time>.jsonl and counted apart.
    before: Callable[[Attempt, dict[str, dict]], Awaitable[None]] | None = None
    seconds: int = 300  # about how long run() takes


class Attempt:
    """Writes each request down before it is sent, so an interruption cannot hide one."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.count = 0

    def sent(self, tag: str) -> int:
        self.count += 1
        self._write({"n": self.count, "tag": tag, "at": utc()})
        return self.count

    def ended(self, n: int, sample: dict) -> None:
        self._write({"n": n, "sample": sample})

    def _write(self, line: dict) -> None:
        with self.path.open("a") as file:
            file.write(json.dumps(line) + "\n")


def utc() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def code_hash() -> str:
    """Names the code, not the commit: every saved piece is a new commit."""
    tree = git("ls-files", "-s", "--", *CODE_PATHS)
    return hashlib.sha256(tree.encode()).hexdigest()[:12]


def cluster_id() -> str:
    node = sh("docker", "inspect", "k3d-berth-server-0", "--format", "{{.Id}} {{.State.StartedAt}}")
    return hashlib.sha256(node.encode()).hexdigest()[:12]


def write(path: Path, data: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=1) + "\n")
    temporary.replace(path)


def attempts(folder: Path, piece: str) -> list[dict]:
    found = sorted(folder.glob(f"{piece}.*.json"), key=lambda p: int(p.name.split(".")[-2]))
    return [json.loads(p.read_text()) for p in found]


def requests(folder: Path, piece: str, attempt: int | str) -> tuple[list[dict], int]:
    """The samples of one attempt, and how many requests were cut off by an interruption."""
    path = folder / f"{piece}.{attempt}.jsonl"
    text = path.read_text() if path.exists() else ""
    # A sudden stop can leave half a line at the very end.
    lines = [json.loads(line) for line in text.split("\n")[:-1]]
    samples = [line["sample"] for line in lines if "sample" in line]
    return samples, sum("tag" in line for line in lines) - len(samples)


def setup_requests(folder: Path) -> list[dict]:
    names = (path.name.removesuffix(".jsonl").rsplit(".", 1) for path in folder.glob("*.setup-*"))
    return [sample for name in names for sample in requests(folder, *name)[0]]


def pending(folder: Path, names: list[str]) -> str | None:
    for name in names:
        done = attempts(folder, name)
        if not done or done[-1]["state"] != "finished":
            return name
    return None


def find_run(results: Path, test: str, config: dict) -> Path | None:
    """The unfinished run of this test with this config, if there is one."""
    for path in sorted(results.glob(f"*-{test}/run.json"), reverse=True):
        run = json.loads(path.read_text())
        if run["config"] == config and not (path.parent / "summary.json").exists():
            return path.parent
    return None


def refuse_to_mix(run: dict, now: dict) -> None:
    for key in ("code", "hardware"):
        if run[key] != now[key]:
            raise SystemExit(
                f"the unfinished run {run['id']} was made with another {key}. Pieces are never "
                "mixed. Go back to it, or start again with --new"
            )


def close_interrupted(folder: Path, names: list[str]) -> None:
    for name in names:
        for found in attempts(folder, name):
            if found["state"] == "running":
                _, lost = requests(folder, name, found["attempt"])
                found |= {"state": "interrupted", "requests_cut_off": lost}
                write(folder / f"{name}.{found['attempt']}.json", found)
                print(f"{name}: attempt {found['attempt']} was interrupted, {lost} requests lost")


def save(folder: Path, message: str, push: bool) -> None:
    if not push:
        return
    git("add", str(folder))
    # Only this folder, whatever else is staged.
    trailer = "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
    git("commit", "--quiet", "-m", f"{message}\n\n{trailer}", "--", str(folder))
    try:
        git("push", "--quiet")
    except Exception as error:  # the result is safe on the Studio disk
        print(f"WARNING: saved and committed, but not pushed: {error}")


async def run_piece(folder: Path, piece: Piece, done: dict[str, dict], limit: float) -> bool:
    """False if only the preparation fitted into this call."""
    began = time.monotonic()
    if piece.before:
        setup = Attempt(folder / f"{piece.name}.setup-{datetime.now(UTC):%H%M%S}.jsonl")
        try:
            async with asyncio.timeout(limit):
                await piece.before(setup, done)
        except TimeoutError:
            return False
        if time.monotonic() - began + piece.seconds > limit:
            return False
    number = len(attempts(folder, piece.name)) + 1
    path = folder / f"{piece.name}.{number}.json"
    result = {"piece": piece.name, "attempt": number, "state": "running", "started": utc()}
    result["cluster"] = cluster_id()
    write(path, result)
    attempt = Attempt(path.with_suffix(".jsonl"))
    try:
        async with asyncio.timeout(limit - (time.monotonic() - began)):
            result |= await piece.run(attempt, done)
        result["passed"] = all(result["checks"].values())
    except (Exception, SystemExit) as error:
        # A failure of the test, so it counts and is not repeated.
        result |= {"passed": False, "error": repr(error)}
    result |= {"state": "finished", "ended": utc()}
    write(path, result)
    return True


def main(
    test: str,
    config: dict,
    pieces: list[Piece],
    combine: Callable[[Path, dict[str, dict]], dict],
    *,
    new: bool = False,
    out: Path = RESULTS,
    limit: float = LIMIT_SECONDS,
) -> None:
    """Run the next piece of the test. Exits with 0 (all passed), 1 (failed) or 3 (more to do)."""
    published = out == RESULTS
    if published and git("status", "--porcelain", "--", *CODE_PATHS):
        sys.exit("commit your changes first: a published result must name the code that made it")
    # Two tests at once would spoil both.
    with open(CACHE / "bench.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("another test is running")
        next_piece(test, config, pieces, combine, new, out, limit, published)


def next_piece(
    test: str,
    config: dict,
    pieces: list[Piece],
    combine: Callable[[Path, dict[str, dict]], dict],
    new: bool,
    out: Path,
    limit: float,
    published: bool,
) -> None:
    names = [piece.name for piece in pieces]
    now = {"code": code_hash(), "hardware": hardware()}
    folder = None if new else find_run(out, test, config)
    if folder:
        refuse_to_mix(json.loads((folder / "run.json").read_text()), now)
        close_interrupted(folder, names)
    else:
        while (folder := out / f"{datetime.now(UTC):%Y-%m-%dT%H%M%S}-{test}").exists():
            time.sleep(0.2)
        folder.mkdir(parents=True)
        run = {"id": folder.name, "test": test, "started": utc(), "config": config}
        write(
            folder / "run.json", run | {"commit": git("rev-parse", "HEAD"), "pieces": names} | now
        )

    def finished() -> dict[str, dict]:
        last = {name: attempts(folder, name)[-1:] for name in names}
        return {
            n: found[0] for n, found in last.items() if found and found[0]["state"] == "finished"
        }

    if name := pending(folder, names):
        piece = pieces[names.index(name)]
        print(f"{folder.name}: {name}, piece {names.index(name) + 1} of {len(names)}", flush=True)
        try:
            ran = asyncio.run(run_piece(folder, piece, finished(), limit))
        except Redo as error:
            old = attempts(folder, error.piece)[-1]
            old |= {"state": "interrupted", "reason": str(error), "requests_cut_off": 0}
            write(folder / f"{error.piece}.{old['attempt']}.json", old)
            save(folder, f"Repeat {error.piece} of {folder.name}", published)
            print(f"{error}. Run the same command again to repeat {error.piece}")
            sys.exit(3)
        if not ran:
            print("The preparation took most of the time. Run the same command again now")
            sys.exit(3)
        result = attempts(folder, name)[-1]
        print(json.dumps({k: v for k, v in result.items() if k != "samples"}, indent=1))
    if left := [n for n in names if n not in finished()]:
        save(folder, f"Save {name} of {folder.name}", published)
        print(f"{len(left)} pieces left. Run the same command again: {', '.join(left)}")
        sys.exit(3)
    summary = combine(folder, finished())
    interrupted = [a for n in names for a in attempts(folder, n) if a["state"] == "interrupted"]
    summary |= {
        "failed_pieces": [n for n, r in finished().items() if not r["passed"]],
        "interrupted_attempts": len(interrupted),
        "requests_cut_off_by_interruptions": sum(a["requests_cut_off"] for a in interrupted),
    }
    summary["passed"] = not summary["failed_pieces"] and all(summary["checks"].values())
    write(folder / "summary.json", summary)
    save(folder, f"Save the results of {folder.name}", published)
    print(json.dumps(summary, indent=1))
    print(f"{'PASSED' if summary['passed'] else 'FAILED'}, wrote {folder}/summary.json")
    sys.exit(not summary["passed"])
