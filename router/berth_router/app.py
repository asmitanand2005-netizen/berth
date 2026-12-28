"""Berth router: an OpenAI-compatible front for one CPU and one GPU backend.

New requests go to the GPU when it is healthy, otherwise to a smaller model on the CPU.
A request never moves once a backend has started on it.
"""

import asyncio
import contextlib
import json
import logging
import socket
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any

import httpx
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route
from starlette.types import Message, Receive, Scope, Send

from .config import Config
from .metrics import Metrics
from .validation import InvalidRequest, parse

log = logging.getLogger("berth.router")

# Counting takes milliseconds. Without a limit, a stuck llama.cpp would also stop the
# request from counting as demand, and so from waking the GPU.
COUNT_TIMEOUT = httpx.Timeout(5.0, connect=2.0)

# One failed connection says little about the GPU: on the T4 a single one sent 62 requests of
# 1,000 away. Together the attempts take at most 1.7 s, less than the single one of 2 s before.
CONNECT_ATTEMPTS = 3
CONNECT_SECONDS = 0.5  # for one attempt: DNS and connect together
CONNECT_PAUSE = 0.1


class Refused(Exception):
    def __init__(self, status: int, reason: str, message: str) -> None:
        super().__init__(message)
        self.status, self.reason = status, reason


class CannotConnect(Exception):
    """No attempt reached the GPU, so it has not seen the request."""


class GpuStalled(Exception):
    """The GPU took a request but stopped answering."""


def sse_events(text: bytes) -> list[dict[str, Any]]:
    """The JSON events of a complete piece of an SSE stream."""
    lines = (line[5:].strip() for line in text.split(b"\n") if line.startswith(b"data:"))
    return [json.loads(line) for line in lines if line != b"[DONE]"]


def one_answer(stream: bytes) -> dict[str, Any]:
    """Turn a finished chat stream into the reply a non-streaming client expects."""
    events = sse_events(stream)
    if error := next((e["error"] for e in events if "error" in e), None):
        raise ValueError(f"the GPU backend reported {error}")
    choices = [c for e in events for c in e["choices"]]
    finish = next((c["finish_reason"] for c in choices if c.get("finish_reason")), None)
    if finish is None:
        raise ValueError("the stream ended early")
    text = "".join(c["delta"].get("content") or "" for c in choices)
    fingerprints = [e["system_fingerprint"] for e in events if e.get("system_fingerprint")]
    message = {"role": "assistant", "content": text}
    return {
        "id": events[0]["id"],
        "object": "chat.completion",
        "created": events[0]["created"],
        "model": events[0]["model"],
        "choices": [{"index": 0, "message": message, "logprobs": None, "finish_reason": finish}],
        "usage": next((e["usage"] for e in events if e.get("usage")), None),
        "system_fingerprint": fingerprints[-1] if fingerprints else None,
    }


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
        # Set when the GPU stalled. vLLM's /health can stay 200 when its engine hangs, so
        # only a real token clears it.
        self.gpu_suspect = False
        self.gpu_last_output = 0.0
        self.inflight = {"cpu": 0, "gpu": 0}
        # No read timeout: a queued or slow answer is not a failed one. The client
        # decides how long to wait, and leaving cancels the upstream request. For the
        # GPU, gpu_step() notices a server that has stopped working.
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
                if self.gpu_suspect:
                    ready = await self.gpu_writes_a_token()
                    self.gpu_suspect = not ready
                else:
                    reply = await self.gpu_send("health", "GET", "/health", read=1.0)
                    await reply.aclose()
                    # A request may have stalled while this check was running.
                    ready, slow = reply.status_code == 200 and not self.gpu_suspect, 0
            except httpx.ReadTimeout:
                # A busy GPU can be slow to answer once. Three times in a row is down.
                slow += 1
                ready = self.gpu_ready and slow < 3 and not self.gpu_suspect
            except httpx.HTTPError, CannotConnect:
                ready = False
            except Exception:
                # If this loop died, the router would keep its last answer forever.
                log.exception("GPU health check failed")
                ready = False
            if ready != self.gpu_ready:
                log.info("GPU backend is %s", "ready" if ready else "not ready")
            self.gpu_ready = ready
            await asyncio.sleep(self.config.gpu_poll_seconds)

    async def gpu_writes_a_token(self) -> bool:
        body = {
            "model": self.config.gpu_model,
            "messages": [{"role": "user", "content": "Hi"}],
            "max_tokens": 1,
        }
        reply = await self.gpu_send("health", "POST", "/v1/chat/completions", body, read=10.0)
        try:
            await reply.aread()
        finally:
            await reply.aclose()
        return reply.status_code == 200

    async def resolve(self, host: str, port: int) -> str:
        """The same lookup that httpx would do, but apart, so that a failure has a name."""
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        return found[0][4][0]

    async def gpu_send(
        self,
        source: str,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        read: float | None = None,
    ) -> httpx.Response:
        """Send to the GPU over a new connection, and try again if it cannot be opened.

        Only a connection that was never opened is tried again. After that the GPU may have
        started on the request, and a request never moves.
        """
        url = httpx.URL(self.config.gpu_url + path)
        host = {"host": url.netloc.decode()}
        for attempt in range(1, CONNECT_ATTEMPTS + 1):
            began, step = time.monotonic(), "dns"
            try:
                async with asyncio.timeout(CONNECT_SECONDS):
                    address = await self.resolve(url.host, url.port or 80)
                step = "connect"
                left = max(CONNECT_SECONDS - (time.monotonic() - began), 0.05)
                request = self.gpu_client.build_request(
                    method,
                    url.copy_with(host=address),
                    json=body,
                    headers=host,
                    timeout=httpx.Timeout(read, connect=left),
                )
                return await self.gpu_client.send(request, stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout, OSError) as error:
                # While the GPU is known to be down, its failed health checks are no news.
                if source == "request" or self.gpu_ready:
                    self.metrics.connect_failures.labels(source, step).inc()
                    log.warning(
                        "GPU connection failed: source=%s step=%s attempt=%d/%d after=%.2fs %r",
                        source,
                        step,
                        attempt,
                        CONNECT_ATTEMPTS,
                        time.monotonic() - began,
                        error,
                    )
                    if attempt < CONNECT_ATTEMPTS:
                        self.metrics.connect_retries.labels(source).inc()
                if attempt < CONNECT_ATTEMPTS:
                    await asyncio.sleep(CONNECT_PAUSE)
        raise CannotConnect

    async def gpu_step[T](self, step: Awaitable[T], waiting_since: float) -> T:
        """Await the GPU's next output, but give up on a GPU that has stopped working."""
        config = self.config
        task = asyncio.ensure_future(step)
        try:
            while not task.done():
                now = time.monotonic()
                silent = now - max(waiting_since, self.gpu_last_output)
                if silent >= config.gpu_idle_seconds or self.gpu_suspect:
                    if not self.gpu_suspect:
                        log.warning("the GPU sent nothing for %.0f s, using CPU", silent)
                    self.gpu_suspect, self.gpu_ready = True, False
                    raise GpuStalled("the GPU backend stopped answering")
                if now - waiting_since >= config.gpu_token_seconds:
                    raise GpuStalled("the GPU backend took too long for one token")
                left = min(
                    config.gpu_idle_seconds - silent,
                    config.gpu_token_seconds - (now - waiting_since),
                    0.5,
                )
                await asyncio.wait({task}, timeout=left)
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task})

    async def gpu_chunks(self, upstream: httpx.Response, began: float) -> AsyncIterator[bytes]:
        source, first = upstream.aiter_raw(), FirstToken()
        while (chunk := await self.gpu_step(anext(source, None), began)) is not None:
            self.gpu_last_output = time.monotonic()
            if first.found or first.feed(chunk):
                began = self.gpu_last_output
            yield chunk

    async def open_cpu(self, body: dict[str, Any]) -> httpx.Response:
        url = f"{self.config.cpu_url}/v1/chat/completions"
        request = self.client.build_request("POST", url, json=body)
        return await self.client.send(request, stream=True)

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
        demand, began, answering = self.metrics.demand, time.monotonic(), False
        wants_stream = body.get("stream", False)
        # Always streamed from the GPU: without tokens, slow and frozen look the same.
        body = body | {"model": self.config.gpu_model, "stream": True}
        if not wants_stream:
            body["stream_options"] = {"include_usage": True}

        async def send_on(message: Message) -> None:
            nonlocal answering
            answering = True
            await send(message)

        with self.slot("gpu") as release:
            try:
                upstream = await self.gpu_step(
                    self.gpu_send("request", "POST", "/v1/chat/completions", body), began
                )
            except CannotConnect:
                # Only this request goes to the CPU. Whether the GPU is down for everybody is
                # for watch_gpu to say, within about 3 s.
                log.warning("cannot connect to the GPU backend, using CPU")
                return False
            except asyncio.CancelledError:
                demand.inc()  # the client left, but it did want an answer
                raise
            except GpuStalled as error:
                # It may have started on this request, so do not move it.
                demand.inc()
                raise Refused(503, "gpu_stalled", str(error)) from error
            except httpx.HTTPError as error:
                demand.inc()
                raise Refused(503, "backend_unavailable", "the GPU backend failed") from error
            # vLLM checks the length itself, and a 400 is not demand. Until its answer
            # starts, the in-flight trigger keeps the pod, so counting here is not late.
            if upstream.status_code != 400:
                demand.inc()
            self.metrics.chosen.labels("gpu").inc()
            try:
                async with contextlib.aclosing(self.gpu_chunks(upstream, began)) as chunks:
                    if upstream.status_code == 200 and not wants_stream:
                        answer = one_answer(b"".join([chunk async for chunk in chunks]))
                        release()
                        await JSONResponse(answer)({"type": "http"}, None, send_on)
                    else:
                        await self.relay(upstream, chunks, "gpu", started, send_on, release)
            except (GpuStalled, httpx.HTTPError, LookupError, ValueError) as error:
                if answering:
                    # Breaking the connection is the only way left to say "incomplete".
                    raise
                if isinstance(error, GpuStalled):
                    raise Refused(503, "gpu_stalled", str(error)) from error
                raise Refused(503, "backend_unavailable", "the GPU backend failed") from error
            finally:
                await upstream.aclose()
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
                upstream = await self.open_cpu(upstream_body)
            except httpx.HTTPError as error:
                raise Refused(503, "backend_unavailable", "no backend is available") from error
            metrics.chosen.labels("cpu").inc()
            async with contextlib.aclosing(upstream.aiter_raw()) as chunks:
                try:
                    await self.relay(upstream, chunks, "cpu", started, send, release)
                finally:
                    await upstream.aclose()  # cancels what is left of its work

    async def relay(
        self,
        upstream: httpx.Response,
        chunks: AsyncIterator[bytes],
        backend: str,
        started: float,
        send: Send,
        release: Callable[[], None],
    ) -> None:
        """Pass the answer on, chunk by chunk.

        The reply starts with the first token, not before: vLLM says 200 before it has
        done any work, and once that is passed on, a failure cannot be reported.

        The slot is freed just before the client can see the end of the answer.
        Otherwise a client that asks again at once could be refused as overloaded.
        """
        content_type = upstream.headers.get("content-type", "application/json")
        streaming = content_type.startswith("text/event-stream")
        head = {
            "type": "http.response.start",
            "status": upstream.status_code,
            "headers": [
                (b"content-type", content_type.encode()),
                (b"cache-control", b"no-cache"),
            ],
        }
        first, held = FirstToken(), b""
        async for chunk in chunks:
            if streaming and chunk.endswith(b"data: [DONE]\n\n"):
                release()
            if streaming and not first.found:
                held += chunk
                if not first.feed(chunk):
                    continue
                # Taken before sending: a slow client is not a slow backend.
                self.metrics.ttft.labels(backend).observe(time.perf_counter() - started)
                chunk, held = held, b""
            if head:
                await send(head)
                head = None
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        if any("error" in event for event in sse_events(held)):
            raise ValueError("the backend reported an error before the first token")
        release()
        if head:
            await send(head)
        await send({"type": "http.response.body", "body": held})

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
