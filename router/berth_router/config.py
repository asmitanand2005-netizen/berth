"""Settings, read from the environment. deploy/base/router.yaml sets them."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    cpu_url: str
    cpu_model: str
    gpu_url: str = ""  # empty: there is no GPU backend
    gpu_model: str = ""
    cpu_max_prompt_tokens: int = 512
    cpu_max_concurrent: int = 2
    # One long answer must not hold one of the few CPU slots. Longer requests are
    # cut here and end with finish_reason "length".
    cpu_max_output_tokens: int = 256
    # Requests that fit neither backend are the client's error, not demand.
    gpu_context_tokens: int = 4096
    retry_after_seconds: int = 5
    gpu_poll_seconds: float = 1.0
    # A frozen GPU is one that sends nothing to anybody for this long while a request
    # waits. A single slow request proves nothing: on a T4, 64 long prompts queue for
    # minutes.
    gpu_idle_seconds: float = 30.0
    # The longest any single request waits for its first token, or between two tokens.
    gpu_token_seconds: float = 300.0

    @classmethod
    def from_env(cls) -> Config:
        env = os.environ
        return cls(
            cpu_url=env["CPU_URL"],
            cpu_model=env["CPU_MODEL"],
            gpu_url=env.get("GPU_URL", ""),
            gpu_model=env.get("GPU_MODEL", ""),
            cpu_max_prompt_tokens=int(env.get("CPU_MAX_PROMPT_TOKENS", 512)),
            cpu_max_concurrent=int(env.get("CPU_MAX_CONCURRENT", 2)),
            cpu_max_output_tokens=int(env.get("CPU_MAX_OUTPUT_TOKENS", 256)),
            gpu_context_tokens=int(env.get("GPU_CONTEXT_TOKENS", 4096)),
            retry_after_seconds=int(env.get("RETRY_AFTER_SECONDS", 5)),
            gpu_poll_seconds=float(env.get("GPU_POLL_SECONDS", 1.0)),
            gpu_idle_seconds=float(env.get("GPU_IDLE_SECONDS", 30)),
            gpu_token_seconds=float(env.get("GPU_TOKEN_SECONDS", 300)),
        )
