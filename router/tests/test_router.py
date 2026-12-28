"""Router tests against fake backends on real sockets, so that streaming,
buffering and disconnects behave as they do in the cluster."""

import asyncio
import contextlib
import json
import socket
import time

import httpx
import openai
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from berth_router.app import FirstToken, Router, create_app
from berth_router.config import Config

pytestmark = pytest.mark.asyncio


class FakeBackend:
    """Counts one token per word. `gate` holds back everything after the first token."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.healthy = True
        self.health_delay = 0.0
        self.count_status = 200
        self.count_delay = 0.0
        self.clients: list = []
        self.bodies: list[dict] = []
        self.cancelled = 0
        self.gate = asyncio.Event()
        self.gate.set()
        self.before_first = asyncio.Event()
        self.before_first.set()
        self.status = 200
        self.breaks = False
        self.stream_error = False
        self.accepts = asyncio.Event()
        self.accepts.set()
        self.app = Starlette(
            routes=[
                Route("/health", self.health),
                Route("/v1/chat/completions/input_tokens", self.count, methods=["POST"]),
                Route("/v1/chat/completions", self.chat, methods=["POST"]),
            ]
        )

    async def health(self, request: Request) -> Response:
        self.clients.append(request.client)
        await asyncio.sleep(self.health_delay)
        return Response(status_code=200 if self.healthy else 503)

    async def count(self, request: Request) -> Response:
        await asyncio.sleep(self.count_delay)
        if self.count_status != 200:
            return JSONResponse({"error": {"message": "bad"}}, self.count_status)
        messages = (await request.json())["messages"]
        return JSONResponse({"input_tokens": sum(len(m["content"].split()) for m in messages)})

    async def chat(self, request: Request) -> Response:
        body = await request.json()
        self.bodies.append(body)
        await self.accepts.wait()
        if self.status != 200:
            return JSONResponse({"error": {"message": "bad"}}, self.status)
        if body.get("stream"):
            return StreamingResponse(self.stream(body), media_type="text/event-stream")
        waiter = asyncio.create_task(self.gate.wait())
        while not waiter.done():
            if await request.is_disconnected():
                self.cancelled += 1
                waiter.cancel()
                break
            await asyncio.sleep(0.01)
        message = {"role": "assistant", "content": f"from {self.name}"}
        choice = {"index": 0, "message": message, "finish_reason": "stop"}
        return JSONResponse(
            {"id": "1", "object": "chat.completion", "created": 1, "model": self.name}
            | {"choices": [choice]}
        )

    async def stream(self, body: dict):
        def chunk(delta: dict, finish: str | None = None) -> bytes:
            data = {"id": "1", "object": "chat.completion.chunk", "created": 1, "model": self.name}
            data["choices"] = [{"index": 0, "delta": delta, "finish_reason": finish}]
            return b"data: " + json.dumps(data).encode() + b"\n\n"

        try:
            yield chunk({"role": "assistant", "content": None})
            while body["messages"][0]["content"] == "drip" and not self.gate.is_set():
                yield chunk({"content": "."})
                await asyncio.sleep(0.05)
            await self.before_first.wait()
            if self.stream_error:
                yield b'data: {"error":{"message":"engine died","code":500}}\n\n'
                return
            yield chunk({"content": "from "})
            await self.gate.wait()
            if self.breaks:
                raise ConnectionError("the server died")
            yield chunk({"content": self.name})
            yield chunk({}, "stop")
            yield b"data: [DONE]\n\n"
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


@contextlib.asynccontextmanager
async def serve(app):
    server = uvicorn.Server(
        uvicorn.Config(app, port=0, log_level="warning", timeout_graceful_shutdown=1)
    )
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.005)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await task


class Stack:
    def __init__(self, cpu, gpu, app, url, client):
        self.cpu, self.gpu, self.app, self.url, self.client = cpu, gpu, app, url, client

    async def post(self, content="hi there", **extra) -> httpx.Response:
        return await self.client.post("/v1/chat/completions", json=payload(content, **extra))

    async def metric(self, name: str) -> float:
        for line in (await self.client.get("/metrics")).text.splitlines():
            if line.startswith(name + " "):
                return float(line.split()[-1])
        raise AssertionError(f"{name} is not exported")


def payload(content="hi there", **extra) -> dict:
    return {"model": "any", "messages": [{"role": "user", "content": content}], **extra}


@contextlib.asynccontextmanager
async def stack(gpu_ready=False, **settings):
    cpu, gpu = FakeBackend("cpu"), FakeBackend("gpu")
    gpu.healthy = gpu_ready
    async with serve(cpu.app) as cpu_url, serve(gpu.app) as gpu_url:
        config = Config(
            cpu_url=cpu_url,
            cpu_model="cpu-model",
            gpu_url=gpu_url,
            gpu_model="gpu-model",
            gpu_poll_seconds=0.02,
            **settings,
        )
        app = create_app(config)
        async with serve(app) as url, httpx.AsyncClient(base_url=url, timeout=5) as client:
            if gpu_ready:
                await until(lambda: app.state.router.gpu_ready)
            try:
                yield Stack(cpu, gpu, app, url, client)
            finally:
                for backend in (cpu, gpu):
                    backend.gate.set(), backend.before_first.set(), backend.accepts.set()


async def until(condition, seconds=2.0):
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.005)


# --- API ----------------------------------------------------------------------


async def test_official_openai_client_works_with_only_base_url_changed():
    async with stack() as s:
        client = openai.AsyncOpenAI(base_url=f"{s.url}/v1", api_key="unused")
        messages = [{"role": "user", "content": "hi"}]
        whole = await client.chat.completions.create(model="any", messages=messages)
        assert whole.choices[0].message.content == "from cpu"
        parts = await client.chat.completions.create(model="any", messages=messages, stream=True)
        assert "".join([p.choices[0].delta.content or "" async for p in parts]) == "from cpu"


async def test_every_series_starts_at_zero():
    async with stack() as s:
        assert await s.metric("berth_demand_requests_total") == 0
        for backend in ("cpu", "gpu"):
            assert await s.metric(f'berth_inflight_requests{{backend="{backend}"}}') == 0
            assert await s.metric(f'berth_backend_requests_total{{backend="{backend}"}}') == 0
            assert await s.metric(f'berth_ttft_seconds_count{{backend="{backend}"}}') == 0
        assert await s.metric('berth_refused_requests_total{reason="overloaded"}') == 0
        assert await failures(s) == dict.fromkeys(FAILURES, 0)
        assert (await s.client.get("/healthz")).status_code == 200


async def test_thinking_is_forced_off_and_model_is_set():
    async with stack() as s:
        await s.post(chat_template_kwargs={"enable_thinking": True})
        assert s.cpu.bodies[0]["chat_template_kwargs"] == {"enable_thinking": False}
        assert s.cpu.bodies[0]["model"] == "cpu-model"


# --- streaming ----------------------------------------------------------------


async def test_chunks_arrive_before_the_answer_is_finished():
    async with stack() as s:
        s.cpu.gate.clear()
        async with s.client.stream(
            "POST", "/v1/chat/completions", json=payload(stream=True)
        ) as reply:
            chunks = reply.aiter_raw()
            seen = b""
            async with asyncio.timeout(2):
                while b"from " not in seen:
                    seen += await anext(chunks)
            assert b"[DONE]" not in seen
            assert await s.metric('berth_inflight_requests{backend="cpu"}') == 1
            s.cpu.gate.set()
            async for chunk in chunks:
                seen += chunk
        assert seen.endswith(b"data: [DONE]\n\n")
        assert await s.metric('berth_inflight_requests{backend="cpu"}') == 0


async def test_ttft_ignores_the_empty_role_chunk():
    async with stack() as s:
        s.cpu.before_first.clear()
        task = asyncio.create_task(s.post(stream=True))
        await until(lambda: s.cpu.bodies)
        await asyncio.sleep(0.2)
        assert await s.metric('berth_ttft_seconds_count{backend="cpu"}') == 0
        s.cpu.before_first.set()
        assert '"role": "assistant"' in (await task).text  # held back, not lost
        assert await s.metric('berth_ttft_seconds_count{backend="cpu"}') == 1
        assert await s.metric('berth_ttft_seconds_sum{backend="cpu"}') >= 0.2


async def test_first_token_split_across_chunks():
    first = FirstToken()
    assert not first.feed(b'data: {"choices":[{"delta":{"content":""}}]}\n\ndata: {"cho')
    assert not first.feed(b'ices":[{"delta":{"content":"x"}}]}')
    assert first.feed(b"\n")
    assert not first.feed(b'data: {"choices":[{"delta":{"content":"y"}}]}\n')


# --- cancellation -------------------------------------------------------------


@pytest.mark.parametrize("stage", ["before first token", "mid-answer", "not streaming"])
async def test_leaving_cancels_upstream_and_frees_the_slot(stage):
    async with stack(cpu_max_concurrent=1) as s:
        s.cpu.gate.clear()
        if stage == "before first token":
            s.cpu.before_first.clear()

        async def ask():
            body = payload(stream=stage != "not streaming")
            async with s.client.stream("POST", "/v1/chat/completions", json=body) as reply:
                async for _ in reply.aiter_raw():
                    pass

        task = asyncio.create_task(ask())
        await until(lambda: s.cpu.bodies)
        await asyncio.sleep(0.05)
        assert (await s.post()).status_code == 503
        task.cancel()
        await until(lambda: s.cpu.cancelled == 1)
        await until(lambda: s.app.state.router.inflight["cpu"] == 0)
        assert await s.metric('berth_inflight_requests{backend="cpu"}') == 0
        s.cpu.gate.set(), s.cpu.before_first.set()
        assert (await s.post()).status_code == 200


# --- limits -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "status", "demand", "reason"),
    [
        (512, 200, 1, None),
        (513, 503, 1, "prompt_too_long"),
        (4095, 503, 1, "prompt_too_long"),
        (4096, 400, 0, "context_exceeded"),
    ],
)
async def test_prompt_limits(words, status, demand, reason):
    async with stack() as s:
        reply = await s.post("w " * words)
        assert reply.status_code == status
        assert ("retry-after" in reply.headers) == (status == 503)
        assert await s.metric("berth_demand_requests_total") == demand
        if reason:
            assert reply.json()["error"]["code"] == reason
            assert await s.metric(f'berth_refused_requests_total{{reason="{reason}"}}') == 1
            assert not s.cpu.bodies


async def test_requested_output_counts_towards_the_gpu_context():
    async with stack() as s:
        assert (await s.post("w " * 100, max_tokens=3996)).status_code == 200
        assert (await s.post("w " * 100, max_tokens=3997)).status_code == 400


async def test_overload_is_refused_and_counts_as_demand():
    async with stack(cpu_max_concurrent=2) as s:
        s.cpu.gate.clear()
        running = [asyncio.create_task(s.post()) for _ in range(2)]
        await until(lambda: len(s.cpu.bodies) == 2)
        reply = await s.post()
        assert (reply.status_code, reply.headers["retry-after"]) == (503, "5")
        assert reply.json()["error"]["code"] == "overloaded"
        s.cpu.gate.set()
        assert [r.status_code for r in await asyncio.gather(*running)] == [200, 200]
        assert await s.metric("berth_demand_requests_total") == 3


@pytest.mark.parametrize("stream", [True, False])
async def test_the_slot_is_free_once_the_client_sees_the_end(stream):
    async with stack(cpu_max_concurrent=1) as s:
        for _ in range(50):
            async with s.client.stream(
                "POST", "/v1/chat/completions", json=payload(stream=stream)
            ) as reply:
                assert reply.status_code == 200
                async for chunk in reply.aiter_raw():
                    if b"[DONE]" in chunk:
                        break  # like the OpenAI client, do not wait for the end of the body


@pytest.mark.parametrize(
    ("extra", "sent"),
    [
        ({}, 256),
        ({"max_tokens": 64}, 64),
        ({"max_tokens": 1000}, 256),
        ({"max_completion_tokens": 1000}, 256),
    ],
)
async def test_cpu_output_is_capped(extra, sent):
    async with stack() as s:
        assert (await s.post(**extra)).status_code == 200
        assert s.cpu.bodies[0]["max_tokens"] == sent
        assert "max_completion_tokens" not in s.cpu.bodies[0]


# --- malformed ----------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        b'{"messages":[{"role":"user","content":"x"}]}',
        b'{"model":"m"}',
        b'{"model":"m","messages":[]}',
        b'{"model":"m","messages":"x"}',
        b'{"model":"m","messages":[{"role":"wizard","content":"x"}]}',
        b'{"model":"m","messages":[{"role":"user"}]}',
        b'{"model":"m","messages":[{"role":"user","content":[{"type":"image_url"}]}]}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"temperature":"hot"}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"max_tokens":0}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"max_tokens":true}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"n":2}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"temperature":NaN}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"temperature":1e999}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"n_cmpl":2}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"id_slot":0}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"n_predict":9}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"tools":"x"}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"stop":[1]}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"grammar":"("}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"seed":-1}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"chat_template_kwargs":{"x":1}}',
        b'{"model":"m","messages":[{"role":"user","content":"x"}],"stream_options":{"include_usage":"yes"}}',
        b'{"model":"m","messages":[{"role":"user","content":"\\ud800"}]}',
        b'{"model":"m","messages":[{"role":"assistant","content":"x","tool_calls":"x"}]}',
    ],
)
async def test_malformed_is_400_and_not_demand(raw):
    async with stack() as s:
        reply = await s.client.post("/v1/chat/completions", content=raw)
        assert reply.status_code == 400
        assert reply.json()["error"]["type"] == "invalid_request_error"
        assert await s.metric("berth_demand_requests_total") == 0
        assert await s.metric('berth_refused_requests_total{reason="invalid_request"}') == 1


# --- backends -----------------------------------------------------------------


async def test_ready_gpu_takes_new_requests_without_cpu_limits():
    async with stack(gpu_ready=True) as s:
        assert (await s.post("w " * 1000, max_tokens=1000)).json()["model"] == "gpu"
        assert s.gpu.bodies[0]["max_tokens"] == 1000
        assert s.gpu.bodies[0]["model"] == "gpu-model"
        assert await s.metric("berth_demand_requests_total") == 1
        s.gpu.status = 400
        assert (await s.post()).status_code == 400
        assert await s.metric("berth_demand_requests_total") == 1


async def test_running_answer_stays_on_cpu_when_the_gpu_becomes_ready():
    async with stack() as s:
        s.cpu.gate.clear()
        old = asyncio.create_task(s.post())
        await until(lambda: s.cpu.bodies)
        s.gpu.healthy = True
        await until(lambda: s.app.state.router.gpu_ready)
        assert (await s.post()).json()["model"] == "gpu"
        s.cpu.gate.set()
        assert (await old).json()["model"] == "cpu"


async def test_cpu_takes_over_when_the_gpu_connection_is_refused():
    async with stack(gpu_ready=True) as s:
        config = s.app.state.router.config
        object.__setattr__(config, "gpu_url", "http://127.0.0.1:1")
        s.app.state.router.gpu_ready = True
        assert (await s.post()).json()["model"] == "cpu"
        assert await s.metric("berth_demand_requests_total") == 1


async def test_every_gpu_health_check_uses_a_new_connection():
    async with stack(gpu_ready=True) as s:
        s.gpu.clients.clear()
        await until(lambda: len(s.gpu.clients) >= 5)
        assert len(set(s.gpu.clients)) == len(s.gpu.clients)


async def test_one_slow_health_reply_does_not_drop_the_gpu():
    async with stack(gpu_ready=True) as s:
        s.gpu.health_delay = 1.2
        await asyncio.sleep(1.3)
        s.gpu.health_delay = 0
        assert s.app.state.router.gpu_ready
        s.gpu.health_delay = 5
        await until(lambda: not s.app.state.router.gpu_ready, 5)


async def test_gpu_requests_show_up_as_gpu_inflight_and_chosen():
    async with stack(gpu_ready=True) as s:
        s.gpu.gate.clear()
        task = asyncio.create_task(s.post())
        await until(lambda: s.gpu.bodies)
        assert await s.metric('berth_inflight_requests{backend="gpu"}') == 1
        assert await s.metric('berth_inflight_requests{backend="cpu"}') == 0
        s.gpu.gate.set()
        await task
        assert await s.metric('berth_inflight_requests{backend="gpu"}') == 0
        assert await s.metric('berth_backend_requests_total{backend="gpu"}') == 1
        assert await s.metric('berth_backend_requests_total{backend="cpu"}') == 0


async def test_cpu_requests_are_counted_as_chosen():
    async with stack() as s:
        await s.post()
        assert await s.metric('berth_backend_requests_total{backend="cpu"}') == 1


async def test_gpu_server_error_is_passed_on_and_is_demand():
    async with stack(gpu_ready=True) as s:
        s.gpu.status = 500
        assert (await s.post()).status_code == 500
        assert await s.metric("berth_demand_requests_total") == 1


async def test_leaving_a_gpu_request_is_still_demand():
    async with stack(gpu_ready=True) as s:
        s.gpu.gate.clear()
        task = asyncio.create_task(s.post())
        await until(lambda: s.gpu.bodies)
        task.cancel()
        await until(lambda: s.app.state.router.inflight["gpu"] == 0)
        assert await s.metric("berth_demand_requests_total") == 1


async def test_a_request_the_gpu_may_have_started_is_not_moved():
    async with stack(gpu_ready=True) as s:
        router = s.app.state.router

        async def gpu_dies(request, **_):
            sent.append(request)
            raise httpx.ReadError("connection lost")

        sent = []
        router.gpu_client.send = gpu_dies
        reply = await s.post()
        assert (reply.status_code, reply.json()["error"]["code"]) == (503, "backend_unavailable")
        assert not s.cpu.bodies
        assert sum(r.method == "POST" for r in sent) == 1  # not tried again either
        assert await s.metric("berth_demand_requests_total") == 1


async def test_a_gpu_stream_stays_in_flight_until_it_ends():
    # KEDA keeps the pod for as long as this is above zero.
    async with stack(gpu_ready=True) as s:
        s.gpu.gate.clear()
        async with s.client.stream(
            "POST", "/v1/chat/completions", json=payload(stream=True)
        ) as reply:
            chunks = reply.aiter_raw()
            await anext(chunks)
            assert await s.metric('berth_inflight_requests{backend="gpu"}') == 1
            s.gpu.gate.set()
            async for _ in chunks:
                pass
        assert await s.metric('berth_inflight_requests{backend="gpu"}') == 0


async def test_a_stream_that_breaks_upstream_does_not_look_finished():
    async with stack(gpu_ready=True) as s:
        s.gpu.breaks = True
        with pytest.raises(httpx.RemoteProtocolError):
            await s.post(stream=True)
        await until(lambda: s.app.state.router.inflight["gpu"] == 0)


async def test_the_gpu_may_take_as_long_as_it_needs():
    assert Router(Config(cpu_url="", cpu_model="")).gpu_client.timeout.read is None


async def test_health_checks_survive_an_unexpected_error():
    async with stack(gpu_ready=True) as s:
        router = s.app.state.router
        real = router.gpu_send

        async def bug(*_, **__):
            raise RuntimeError("bug")

        router.gpu_send = bug
        await until(lambda: not router.gpu_ready)
        router.gpu_send = real
        await until(lambda: router.gpu_ready)


async def test_cpu_failure_after_the_token_count_is_503():
    async with stack() as s:

        async def dies(*_):
            raise httpx.ReadError("connection lost")

        s.app.state.router.open_cpu = dies
        reply = await s.post()
        assert (reply.status_code, reply.json()["error"]["code"]) == (503, "backend_unavailable")
        assert s.app.state.router.inflight["cpu"] == 0


async def test_a_request_llama_cpp_rejects_is_400_and_not_demand():
    async with stack() as s:
        s.cpu.count_status = 400
        assert (await s.post()).status_code == 400
        assert await s.metric("berth_demand_requests_total") == 0


async def test_a_stuck_llama_cpp_does_not_hide_demand(monkeypatch):
    monkeypatch.setattr("berth_router.app.COUNT_TIMEOUT", 0.2)
    async with stack() as s:
        s.cpu.count_delay = 1
        assert (await s.post()).status_code == 503
        assert await s.metric("berth_demand_requests_total") == 1


async def test_only_the_health_check_marks_the_gpu_as_down():
    router = Router(Config(cpu_url="", cpu_model="", gpu_url="http://127.0.0.1:1"))
    router.gpu_ready = True
    assert not await router.try_gpu({}, 0.0, None)
    assert router.gpu_ready  # one unlucky request does not send the others away
    assert router.inflight["gpu"] == 0
    watcher = asyncio.create_task(router.watch_gpu())
    await until(lambda: not router.gpu_ready)
    watcher.cancel()


@pytest.mark.parametrize("content_type", ["text/event-stream", "application/json"])
async def test_the_slot_is_freed_before_the_end_is_sent(content_type):
    router = Router(Config(cpu_url="", cpu_model=""))
    seen = []

    async def chunks():
        yield b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
        yield b"data: [DONE]\n\n"

    async def send(message):
        seen.append((message.get("body"), message.get("more_body"), router.inflight["cpu"]))

    reply = httpx.Response(200, headers={"content-type": content_type}, content=chunks())
    with router.slot("cpu") as release:
        await router.relay(reply, reply.aiter_raw(), "cpu", 0.0, send, release)
    assert seen[1][2] == 1  # still held while the answer is running
    assert seen[-1] == (b"", None, 0)  # freed by the time the end is sent
    if content_type == "text/event-stream":
        assert seen[2] == (b"data: [DONE]\n\n", True, 0)


# --- a connection to the GPU that fails ---------------------------------------

FAILURES = [(source, step) for source in ("request", "health") for step in ("dns", "connect")]


async def failures(s) -> dict:
    name = 'berth_gpu_connect_failures_total{{source="{}",step="{}"}}'
    return {key: await s.metric(name.format(*key)) for key in FAILURES}


@contextlib.contextmanager
def deaf_address(port: int):
    """An address on this port that never answers a connection, like a lost packet."""
    with socket.socket() as listener, contextlib.ExitStack() as clients:
        listener.bind(("127.0.0.2", port))
        listener.listen(0)  # the queue is full after one or two, and Linux drops the rest
        for _ in range(4):
            client = clients.enter_context(socket.socket())
            client.setblocking(False)
            client.connect_ex(("127.0.0.2", port))
        yield "127.0.0.2"


@contextlib.asynccontextmanager
async def failing(s, step: str, times: int):
    """The next `times` attempts fail for real, in this step. Health checks wait meanwhile."""
    router = s.app.state.router
    real, left = router.resolve, times

    async def resolve(host, port):
        nonlocal left
        if left:
            left -= 1
            if step == "dns":
                await asyncio.sleep(5)
            return deaf
        return await real(host, port)

    async def no_check(*_, **__):
        await asyncio.Event().wait()

    port = httpx.URL(router.config.gpu_url).port
    with deaf_address(port) as deaf:
        send = router.gpu_send

        async def only_requests(source, *args, **kwargs):
            return await (no_check() if source == "health" else send(source, *args, **kwargs))

        router.gpu_send = only_requests
        await asyncio.sleep(0.1)  # a check that is running now ends first
        router.resolve = resolve
        yield


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("step", ["dns", "connect"])
@pytest.mark.parametrize("times", [1, 2])
async def test_the_gpu_still_answers_when_its_first_connections_fail(step, times, stream, caplog):
    """The keep rule of change 1 in bench/M6_PLAN.md, section 5."""
    async with stack(gpu_ready=True) as s, failing(s, step, times):
        reply = await s.post(stream=stream)
        assert reply.status_code == 200
        assert "gpu" in reply.text
        assert not s.cpu.bodies
        assert len(s.gpu.bodies) == 1  # the GPU saw the request once
        assert s.app.state.router.gpu_ready  # nobody else is sent away
        assert (await failures(s))["request", step] == times
        assert await s.metric('berth_gpu_connect_retries_total{source="request"}') == times
        assert await s.metric("berth_demand_requests_total") == 1
        assert caplog.text.count(f"source=request step={step}") == times


async def test_a_request_that_never_reaches_the_gpu_goes_to_the_cpu_alone():
    async with stack(gpu_ready=True) as s, failing(s, "connect", 3):
        started = time.perf_counter()
        assert (await s.post()).json()["model"] == "cpu"
        assert time.perf_counter() - started < 2.5  # one attempt alone took 2 s before
        assert not s.gpu.bodies
        assert (await s.post()).json()["model"] == "gpu"  # the next one is not sent away
        assert (await failures(s))["request", "connect"] == 3
        assert await s.metric('berth_gpu_connect_retries_total{source="request"}') == 2


async def test_one_failed_health_connection_does_not_drop_the_gpu():
    async with stack(gpu_ready=True) as s:
        router = s.app.state.router
        real, left, dropped = router.resolve, 1, []

        async def resolve(host, port):
            nonlocal left
            if left:
                left -= 1
                raise socket.gaierror("no answer")
            return await real(host, port)

        router.resolve = resolve
        for _ in range(60):
            dropped.append(not router.gpu_ready)
            await asyncio.sleep(0.005)
        assert not any(dropped)
        assert (await failures(s))["health", "dns"] == 1


async def test_failed_checks_of_a_gpu_that_is_down_are_not_counted():
    async with stack() as s:
        object.__setattr__(s.app.state.router.config, "gpu_url", "http://127.0.0.1:1")
        await asyncio.sleep(0.5)
        assert await failures(s) == dict.fromkeys(FAILURES, 0)


# --- a GPU that stops working -------------------------------------------------

FROZEN = {"gpu_idle_seconds": 0.4, "gpu_token_seconds": 30}


async def assert_stalled(s, reply):
    assert (reply.status_code, reply.json()["error"]["code"]) == (503, "gpu_stalled")
    assert "retry-after" in reply.headers
    assert not s.cpu.bodies  # never moved
    assert s.app.state.router.inflight["gpu"] == 0
    assert not s.app.state.router.gpu_ready
    assert (await s.post()).json()["model"] == "cpu"  # a retry works
    assert await s.metric("berth_demand_requests_total") == 2


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("where", ["accepts", "before_first"])
async def test_a_gpu_frozen_before_the_first_token_is_a_503(where, stream):
    async with stack(gpu_ready=True, **FROZEN) as s:
        getattr(s.gpu, where).clear()
        started = time.perf_counter()
        reply = await s.post(stream=stream)
        assert 0.4 <= time.perf_counter() - started < 1.5
        await assert_stalled(s, reply)


async def test_a_gpu_frozen_during_an_answer_breaks_the_stream():
    async with stack(gpu_ready=True, **FROZEN) as s:
        s.gpu.gate.clear()
        with pytest.raises(httpx.RemoteProtocolError):
            await s.post(stream=True)
        await until(lambda: s.app.state.router.inflight["gpu"] == 0)
        assert (await s.post()).json()["model"] == "cpu"


async def test_a_non_streaming_answer_that_freezes_halfway_is_a_503():
    async with stack(gpu_ready=True, **FROZEN) as s:
        s.gpu.gate.clear()
        await assert_stalled(s, await s.post())


async def test_one_stall_ends_every_waiting_request_at_once():
    async with stack(gpu_ready=True, gpu_idle_seconds=2.0, gpu_token_seconds=30) as s:
        s.gpu.accepts.clear()
        first = asyncio.create_task(s.post())
        await asyncio.sleep(1.3)
        second = asyncio.create_task(s.post())  # alone it would wait until 3.3 s
        assert (await first).status_code == 503
        started = time.perf_counter()
        assert (await second).json()["error"]["code"] == "gpu_stalled"
        assert time.perf_counter() - started < 0.8


async def test_a_slow_first_token_is_fine_while_the_gpu_works_for_others():
    async with stack(gpu_ready=True, **FROZEN) as s:
        s.gpu.gate.clear()
        s.gpu.before_first.clear()
        other = asyncio.create_task(s.post("drip", stream=True))
        await until(lambda: s.gpu.bodies)
        waiting = asyncio.create_task(s.post(stream=True))
        await asyncio.sleep(1.2)  # three times the idle limit
        assert not waiting.done() and s.app.state.router.gpu_ready
        s.gpu.before_first.set()
        s.gpu.gate.set()
        assert (await waiting).text.endswith("data: [DONE]\n\n")
        await other


async def test_one_request_can_time_out_without_marking_the_gpu_as_down():
    limits = {"gpu_idle_seconds": 30, "gpu_token_seconds": 0.4}
    async with stack(gpu_ready=True, **limits) as s:
        s.gpu.before_first.clear()
        reply = await s.post(stream=True)
        assert (reply.status_code, reply.json()["error"]["code"]) == (503, "gpu_stalled")
        assert s.app.state.router.gpu_ready


async def test_an_idle_gpu_is_not_a_frozen_one():
    async with stack(gpu_ready=True, **FROZEN) as s:
        await asyncio.sleep(1)
        assert (await s.post()).json()["model"] == "gpu"


async def test_a_stalled_gpu_must_write_a_token_before_it_is_trusted_again():
    async with stack(gpu_ready=True, **FROZEN) as s:
        s.gpu.accepts.clear()
        assert (await s.post()).status_code == 503
        await asyncio.sleep(0.5)  # /health says 200 the whole time
        assert not s.app.state.router.gpu_ready
        s.gpu.accepts.set()
        await until(lambda: s.app.state.router.gpu_ready)
        assert s.gpu.bodies[-1]["max_tokens"] == 1
        assert (await s.post()).json()["model"] == "gpu"


@pytest.mark.parametrize("stream", [True, False])
async def test_an_error_inside_the_stream_before_the_first_token_is_a_503(stream):
    async with stack(gpu_ready=True) as s:
        s.gpu.stream_error = True
        reply = await s.post(stream=stream)
        assert (reply.status_code, reply.json()["error"]["code"]) == (503, "backend_unavailable")


async def test_no_backend_is_503_and_still_demand():
    config = Config(cpu_url="http://127.0.0.1:1", cpu_model="x")
    app = create_app(config)
    async with serve(app) as url, httpx.AsyncClient(base_url=url) as client:
        reply = await client.post("/v1/chat/completions", json=payload())
        assert reply.status_code == 503
        assert reply.json()["error"]["code"] == "backend_unavailable"
        assert "berth_demand_requests_total 1.0" in (await client.get("/metrics")).text
