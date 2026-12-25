"""Berth router: an OpenAI-compatible front for one CPU and one GPU backend.

New requests go to the GPU when it is healthy, otherwise to a smaller model on the CPU. A request
never moves once a backend has started on it.
"""

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import httpx
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from .config import Config
from .metrics import Metrics
from .validation import InvalidRequest, parse

log = logging.getLogger("berth.router")

# Counting takes milliseconds. Without a limit, a stuck llama.cpp would also stop the
# request from counting as demand, and so from waking the GPU.
COUNT_TIMEOUT = httpx.Timeout(5.0, connect=2.0)


class Refused(Exception):
    def __init__(self, status: int, reason: str, message: str) -> None:
        super().__init__(message)
        self.status, self.reason = status, reason


class FirstToken:
    """Watches a copy of an SSE stream for the first nonempty content token."""

    def __init__(self) -> None:
        self.buffer = b""
        self.found = False

    def feed(self, chunk: bytes) -> bool:
        """True once: for the chunk that completes the first content token."""
        if self.found:
            return False
        self.buffer += chunk
        *lines, self.buffer = self.buffer.split(b"\n")
        for line in lines:
            if not line.startswith(b"data:"):
                continue
            with contextlib.suppress(ValueError, LookupError, TypeError, AttributeError):
                if json.loads(line[5:])["choices"][0]["delta"].get("content"):
                    self.found = True
                    self.buffer = b""
                    return True
        return False


class Router:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.metrics = Metrics()
        self.gpu_ready = False
        self.inflight = {"cpu": 0, "gpu": 0}
        # No read timeout: a queued or slow answer is not a failed one. The client
        # decides how long to wait, and leaving cancels the upstream request.
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(None, connect=2.0),
            limits=httpx.Limits(max_connections=None),
            headers={"accept-encoding": "identity"},
        )
        # A kept-alive connection stays with its pod even after Kubernetes has taken
        # that pod out of the Service. New connections always go where the Service
        # points now, so the GPU, which comes and goes, gets one per request.
        self.gpu_client = httpx.AsyncClient(
            timeout=httpx.Timeout(None, connect=2.0),
            limits=httpx.Limits(max_connections=None, max_keepalive_connections=0),
            headers={"accept-encoding": "identity"},
        )

    # --- backends -------------------------------------------------------------

    async def watch_gpu(self) -> None:
        slow = 0
        while True:
            try:
                reply = await self.gpu_client.get(f"{self.config.gpu_url}/health", timeout=1.0)
                ready, slow = reply.status_code == 200, 0
            except httpx.ReadTimeout:
                # A busy GPU can be slow to answer once. Three times in a row is down.
                slow += 1
                ready = self.gpu_ready and slow < 3
            except httpx.HTTPError:
                ready = False
            except Exception:
                # If this loop died, the router would keep its last answer forever.
                log.exception("GPU health check failed")
                ready = False
            if ready != self.gpu_ready:
                log.info("GPU backend is %s", "ready" if ready else "not ready")
            self.gpu_ready = ready
            await asyncio.sleep(self.config.gpu_poll_seconds)

    async def open(
        self, client: httpx.AsyncClient, url: str, body: dict[str, Any]
    ) -> httpx.Response:
        request = client.build_request("POST", f"{url}/v1/chat/completions", json=body)
        return await client.send(request, stream=True)

    async def count_tokens(self, body: dict[str, Any]) -> int:
        """Exact prompt length, counted by llama.cpp with the real chat template."""
        reply = await self.client.post(
            f"{self.config.cpu_url}/v1/chat/completions/input_tokens",
            json=body,
            timeout=COUNT_TIMEOUT,
        )
        if reply.status_code == 400:
            raise InvalidRequest(reply.json()["error"]["message"])
        reply.raise_for_status()
        return reply.json()["input_tokens"]

    @contextlib.contextmanager
    def slot(self, backend: str) -> Iterator[Callable[[], None]]:
        """Hold a slot on a backend. Yields a function that frees it early."""
        self.inflight[backend] += 1
        self.metrics.inflight.labels(backend).inc()
        held = True

        def release() -> None:
            nonlocal held
            if held:
                held = False
                self.inflight[backend] -= 1
                self.metrics.inflight.labels(backend).dec()

        try:
            yield release
        finally:
            release()

    # --- request --------------------------------------------------------------

    async def handle(self, request: Request, send: Send) -> None:
        started = time.perf_counter()
        body = parse(await request.body())
        # Both backends must think, or not think, alike. Thinking is off.
        body["chat_template_kwargs"] = {"enable_thinking": False}
        async with cancel_on_disconnect(request.receive):
            if self.gpu_ready and await self.try_gpu(body, started, send):
                return
            await self.use_cpu(body, started, send)

    async def try_gpu(self, body: dict[str, Any], started: float, send: Send) -> bool:
        """False if the GPU could not be reached, so the CPU can still take over."""
        with self.slot("gpu") as release:
            try:
                upstream = await self.open(
                    self.gpu_client, self.config.gpu_url, body | {"model": self.config.gpu_model}
                )
            except httpx.ConnectError, httpx.ConnectTimeout:
                log.warning("cannot connect to the GPU backend, using CPU")
                self.gpu_ready = False
                return False
            except asyncio.CancelledError:
                self.metrics.demand.inc()  # the client left, but it did want an answer
                raise
            except httpx.HTTPError as error:
                # It may have started on this request, so do not move it.
                self.metrics.demand.inc()
                raise Refused(503, "backend_unavailable", "the GPU backend failed") from error
            # vLLM checks the length itself, and a 400 is not demand. Until its answer
            # starts, the in-flight trigger keeps the pod, so counting here is not late.
            if upstream.status_code != 400:
                self.metrics.demand.inc()
            self.metrics.chosen.labels("gpu").inc()
            await self.relay(upstream, "gpu", started, send, release)
        return True

    async def use_cpu(self, body: dict[str, Any], started: float, send: Send) -> None:
        config, metrics = self.config, self.metrics
        try:
            tokens = await self.count_tokens(body)
        except (httpx.HTTPError, LookupError, ValueError) as error:
            metrics.demand.inc()  # Valid as far as we can tell, and it can wake the GPU.
            raise Refused(503, "backend_unavailable", "no backend is available") from error

        asked = body.get("max_completion_tokens") or body.get("max_tokens")
        if tokens + (asked or 1) > config.gpu_context_tokens:
            raise Refused(
                400,
                "context_exceeded",
                f"{tokens} prompt tokens plus {asked or 1} output tokens exceed the "
                f"{config.gpu_context_tokens}-token context",
            )
        metrics.demand.inc()
        if tokens > config.cpu_max_prompt_tokens:
            raise Refused(
                503,
                "prompt_too_long",
                f"the prompt has {tokens} tokens and only the GPU backend, which is not "
                f"ready, takes more than {config.cpu_max_prompt_tokens}",
            )
        if self.inflight["cpu"] >= config.cpu_max_concurrent:
            raise Refused(503, "overloaded", "all CPU slots are busy")

        limit = min(asked or config.cpu_max_output_tokens, config.cpu_max_output_tokens)
        upstream_body = {k: v for k, v in body.items() if k != "max_completion_tokens"} | {
            "model": config.cpu_model,
            "max_tokens": limit,
        }
        with self.slot("cpu") as release:
            try:
                upstream = await self.open(self.client, config.cpu_url, upstream_body)
            except httpx.HTTPError as error:
                raise Refused(503, "backend_unavailable", "no backend is available") from error
            metrics.chosen.labels("cpu").inc()
            await self.relay(upstream, "cpu", started, send, release)

    async def relay(
        self,
        upstream: httpx.Response,
        backend: str,
        started: float,
        send: Send,
        release: Callable[[], None],
    ) -> None:
        """Pass the answer on, chunk by chunk. Closing upstream cancels its work.

        The slot is freed just before the client can see the end of the answer.
        Otherwise a client that asks again at once could be refused as overloaded.
        """
        try:
            content_type = upstream.headers.get("content-type", "application/json")
            streaming = content_type.startswith("text/event-stream")
            first = FirstToken()
            await send(
                {
                    "type": "http.response.start",
                    "status": upstream.status_code,
                    "headers": [
                        (b"content-type", content_type.encode()),
                        (b"cache-control", b"no-cache"),
                    ],
                }
            )
            async for chunk in upstream.aiter_raw():
                if streaming and chunk.endswith(b"data: [DONE]\n\n"):
                    release()
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
                if streaming and first.feed(chunk):
                    self.metrics.ttft.labels(backend).observe(time.perf_counter() - started)
            release()
            await send({"type": "http.response.body", "body": b""})
        finally:
            await upstream.aclose()

    # --- endpoints ------------------------------------------------------------

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        try:
            await self.handle(request, send)
        except InvalidRequest as error:
            self.metrics.refused.labels("invalid_request").inc()
            await self.error(400, "invalid_request", str(error))(scope, receive, send)
        except Refused as error:
            self.metrics.refused.labels(error.reason).inc()
            await self.error(error.status, error.reason, str(error))(scope, receive, send)
        except ClientLeft:
            log.info("client left, upstream request cancelled")

    def error(self, status: int, code: str, message: str) -> Response:
        kind = "invalid_request_error" if status == 400 else "server_error"
        headers = {"retry-after": str(self.config.retry_after_seconds)} if status == 503 else None
        body = {"error": {"message": message, "type": kind, "param": None, "code": code}}
        return JSONResponse(body, status, headers)

    async def show_metrics(self, _: Request) -> Response:
        return Response(
            generate_latest(self.metrics.registry), headers={"content-type": CONTENT_TYPE_LATEST}
        )


class ClientLeft(Exception):
    pass


@contextlib.asynccontextmanager
async def cancel_on_disconnect(receive: Receive) -> AsyncIterator[None]:
    """Cancel the block as soon as the client disconnects.

    Starlette's own streaming only notices when it next sends, so a client that
    leaves during prompt processing would keep a CPU slot busy for nothing.
    """
    task = asyncio.current_task()
    assert task is not None
    left = False

    async def watch() -> None:
        nonlocal left
        while (await receive())["type"] != "http.disconnect":
            pass
        left = True
        task.cancel()

    watcher = asyncio.create_task(watch())
    try:
        yield
    except asyncio.CancelledError:
        if not left:
            raise  # the server is shutting down
        task.uncancel()
        raise ClientLeft from None
    finally:
        watcher.cancel()


async def healthz(_: Request) -> Response:
    return PlainTextResponse("ok\n")


def create_app(config: Config | None = None) -> Starlette:
    router = Router(config or Config.from_env())

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        logging.basicConfig(level=logging.INFO)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        watcher = asyncio.create_task(router.watch_gpu()) if router.config.gpu_url else None
        yield
        if watcher:
            watcher.cancel()
        await router.client.aclose()
        await router.gpu_client.aclose()

    app = Starlette(
        lifespan=lifespan,
        routes=[
            Route("/v1/chat/completions", router, methods=["POST"]),
            Route("/healthz", healthz),
            Route("/metrics", router.show_metrics),
        ],
    )
    app.state.router = router
    return app
