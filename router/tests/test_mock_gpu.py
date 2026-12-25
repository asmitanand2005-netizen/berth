"""The mock must look like vLLM to the router."""

import asyncio
import sys
from pathlib import Path

import httpx
import pytest
from test_router import payload, serve, until

from berth_router.app import create_app
from berth_router.config import Config

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mock_gpu"))
from mock_gpu.app import create_app as create_mock  # noqa: E402

pytestmark = pytest.mark.asyncio


async def test_not_healthy_until_the_start_up_delay_has_passed():
    async with serve(create_mock(0.5, 0)) as url, httpx.AsyncClient(base_url=url) as client:
        assert (await client.get("/health")).status_code == 503
        assert (await client.post("/v1/chat/completions", json=payload())).status_code == 503
        await asyncio.sleep(0.6)
        assert (await client.get("/health")).status_code == 200


async def test_answers_name_their_pod(monkeypatch):
    # tests/scale.py uses this to see that a stream never changes pod.
    monkeypatch.setenv("HOSTNAME", "vllm-abc")
    async with serve(create_mock(0, 0)) as url, httpx.AsyncClient(base_url=url) as client:
        reply = await client.post("/v1/chat/completions", json=payload(max_tokens=2))
        assert reply.json()["system_fingerprint"] == "vllm-abc"


async def test_streams_through_the_router_and_reports_ttft():
    async with serve(create_mock(0, 0.01)) as gpu:
        config = Config(
            cpu_url="http://127.0.0.1:1",
            cpu_model="cpu",
            gpu_url=gpu,
            gpu_model="gpu",
            gpu_poll_seconds=0.02,
        )
        app = create_app(config)
        async with serve(app) as url, httpx.AsyncClient(base_url=url) as client:
            await until(lambda: app.state.router.gpu_ready)
            reply = await client.post(
                "/v1/chat/completions", json=payload(stream=True, max_tokens=5)
            )
            assert reply.text.count('"content": "t') == 5
            assert reply.text.endswith("data: [DONE]\n\n")
            assert (
                'berth_ttft_seconds_count{backend="gpu"} 1.0' in (await client.get("/metrics")).text
            )
            too_long = await client.post("/v1/chat/completions", json=payload(max_tokens=5000))
            assert too_long.status_code == 400


async def test_an_assembled_answer_equals_a_direct_one():
    async with serve(create_mock(0, 0)) as gpu:
        config = Config(
            cpu_url="http://127.0.0.1:1", cpu_model="", gpu_url=gpu, gpu_poll_seconds=0.02
        )
        app = create_app(config)
        async with serve(app) as url, httpx.AsyncClient() as client:
            await until(lambda: app.state.router.gpu_ready)
            replies = [
                (
                    await client.post(f"{base}/v1/chat/completions", json=payload(max_tokens=5))
                ).json()
                for base in (gpu, url)
            ]
        for reply in replies:
            reply.pop("created")
            reply["choices"][0].pop("logprobs", None)
        assert replies[0] == replies[1]
