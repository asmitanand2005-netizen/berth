"""Stand-in for vLLM on machines without a GPU.

It copies what the router and Kubernetes can see of vLLM: a long start-up during
which /health fails, streamed OpenAI-style answers, and draining on SIGTERM. The
text is filler. Never publish a latency or throughput number measured against it.
"""

import asyncio
import json
import os
import signal
import time
from collections.abc import AsyncIterator
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route


def create_app(start_seconds: float | None = None, token_seconds: float | None = None) -> Starlette:
    env = os.environ
    start = float(env.get("START_SECONDS", 90)) if start_seconds is None else start_seconds
    delay = float(env.get("TOKEN_SECONDS", 0.1)) if token_seconds is None else token_seconds
    model = env.get("MODEL_NAME", "mock-gpu")
    context = int(env.get("CONTEXT_TOKENS", 4096))
    pod = env.get("HOSTNAME", "local")  # lets a client see which pod answered
    ready_at = time.monotonic() + start
    if env.get("IGNORE_SIGTERM"):  # like vLLM on the T4, which did not stop while it was starting
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    # Like vLLM's index of compiled graphs: written in place, and half of one stops the start.
    index = Path(env["VLLM_CACHE_ROOT"], "index") if env.get("VLLM_CACHE_ROOT") else None
    if index and index.exists():
        if index.read_text() != "complete":
            raise SyntaxError(f"{index} is damaged")
        print("mock: loaded what an earlier pod compiled", flush=True)
    elif index:
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_text("comp")
    written = load = 0  # what vLLM reports in /metrics and /load

    async def health(_: Request) -> Response:
        ready = time.monotonic() >= ready_at
        if ready and index:
            index.write_text("complete")
        return Response(status_code=200 if ready else 503)

    async def models(_: Request) -> Response:
        return JSONResponse({"object": "list", "data": [{"id": model, "object": "model"}]})

    async def metrics(_: Request) -> Response:
        return PlainTextResponse(f'vllm:generation_tokens_total{{engine="0"}} {written}.0\n')

    async def server_load(_: Request) -> Response:
        return JSONResponse({"server_load": load})

    async def chat(request: Request) -> Response:
        if time.monotonic() < ready_at:
            return JSONResponse({"error": {"message": "still loading"}}, 503)
        body = await request.json()
        prompt = sum(len(str(m.get("content")).split()) for m in body["messages"])
        count = body.get("max_completion_tokens") or body.get("max_tokens") or 16
        if prompt + count > context:
            error = {"message": "context exceeded", "type": "invalid_request_error"}
            return JSONResponse({"error": error}, 400)
        head = {"id": "mock", "created": int(time.time()), "model": model}
        head["system_fingerprint"] = pod
        usage = {"prompt_tokens": prompt, "completion_tokens": count}
        usage["total_tokens"] = prompt + count

        async def tokens() -> AsyncIterator[str]:
            nonlocal written, load
            load += 1
            try:
                for i in range(count):
                    await asyncio.sleep(delay)
                    written += 1
                    yield f"t{i} "
            finally:
                load -= 1

        if not body.get("stream"):
            text = "".join([token async for token in tokens()])
            message = {"role": "assistant", "content": text}
            choice = {"index": 0, "message": message, "finish_reason": "length"}
            answer = {"object": "chat.completion", "choices": [choice], "usage": usage}
            return JSONResponse(head | answer)

        def event(choices: list, **extra: object) -> str:
            data = head | {"object": "chat.completion.chunk", "choices": choices} | extra
            return f"data: {json.dumps(data)}\n\n"

        async def stream() -> AsyncIterator[str]:
            role = {"role": "assistant", "content": ""}
            yield event([{"index": 0, "delta": role, "finish_reason": None}])
            async for token in tokens():
                yield event([{"index": 0, "delta": {"content": token}, "finish_reason": None}])
            yield event([{"index": 0, "delta": {}, "finish_reason": "length"}])
            if (body.get("stream_options") or {}).get("include_usage"):
                yield event([], usage=usage)
            yield "data: [DONE]\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    return Starlette(
        routes=[
            Route("/health", health),
            Route("/v1/models", models),
            Route("/metrics", metrics),
            Route("/load", server_load),
            Route("/v1/chat/completions", chat, methods=["POST"]),
        ]
    )
