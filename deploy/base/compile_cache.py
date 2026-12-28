"""Keeps what the GPU server has compiled for the next pod, in one file on the Studio disk.

The server only ever writes to a private copy. A pod can be killed while it compiles
(gpu_server.py), and vLLM writes one of its cache files in place: half of it stops every later
start. So the copy goes to the disk only after the server has answered, as one file with a
checksum that replaces the old one in a single step. A file that is damaged, or that a server
could not start with, is thrown away, and the next start compiles again.

Nothing here may stop the server: without a cache it is only slower.
"""

import hashlib
import io
import os
import shutil
import tarfile
import time
from pathlib import Path

NAME = "compile-cache"


def say(text: str) -> None:
    print(f"compile cache: {text}", flush=True)


class CompileCache:
    def __init__(self, kept: Path, private: Path) -> None:
        self.kept, self.private = kept / NAME, private
        self.loaded = self.done = False
        self.before: dict[str, int] = {}

    def files(self) -> dict[str, int]:
        found = (p for p in self.private.rglob("*") if p.is_file())
        return {str(p.relative_to(self.private)): p.stat().st_size for p in found}

    def load(self) -> None:
        began = time.monotonic()
        try:
            # It outlives a restart of the container, and may hold what stopped the last server.
            self.empty_private()
            checksum, _, data = self.kept.read_bytes().partition(b"\n")
            if hashlib.sha256(data).hexdigest().encode() != checksum:
                raise ValueError("the checksum is wrong")
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                tar.extractall(self.private, filter="data")
            self.loaded, self.before = True, self.files()
            say(f"loaded {len(data)} bytes in {time.monotonic() - began:.2f} s")
        except FileNotFoundError:
            say("empty, the server will compile")
        except Exception as error:
            say(f"ignored, the server will compile: {error!r}")
            self.discard()
            self.empty_private()

    def save(self) -> None:
        """Once, after the first answer, and only if the server has added something."""
        self.done, began = True, time.monotonic()
        temporary = self.kept.with_name(f"{NAME}.{os.getpid()}-{time.time_ns()}.tmp")
        try:
            if (now := self.files()) == self.before:
                say("nothing new")
                return
            memory = io.BytesIO()
            with tarfile.open(fileobj=memory, mode="w") as tar:
                for name in sorted(now):
                    tar.add(self.private / name, name)
            data = memory.getvalue()
            for old in self.kept.parent.glob(f"{NAME}.*.tmp"):  # from a pod that was killed here
                old.unlink(missing_ok=True)
            with temporary.open("wb") as file:
                file.write(hashlib.sha256(data).hexdigest().encode() + b"\n" + data)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(self.kept)
            say(f"saved {len(now)} files, {len(data)} bytes in {time.monotonic() - began:.2f} s")
        except Exception as error:
            say(f"not saved: {error!r}")

    def failed(self) -> None:
        """The server ended by itself before its first answer. The cache may be the reason."""
        if self.loaded and not self.done:
            say("the server did not start with it, throwing it away")
            self.discard()

    def discard(self) -> None:
        try:
            self.kept.unlink(missing_ok=True)
        except OSError as error:
            say(f"could not be thrown away: {error!r}")

    def empty_private(self) -> None:
        for path in self.private.glob("*"):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)


def from_env() -> CompileCache | None:
    kept, private = os.environ.get("CACHE_KEPT"), os.environ.get("CACHE_PRIVATE")
    return CompileCache(Path(kept), Path(private)) if kept and private else None
