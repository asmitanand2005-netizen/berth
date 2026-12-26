"""The GPU pod's probes, run against the mock server as Kubernetes would run them."""

import asyncio
import importlib.util
from pathlib import Path

import httpx
import pytest
from test_mock_gpu import create_mock
from test_router import payload, serve

pytestmark = pytest.mark.asyncio

PROBE = Path(__file__).parents[2] / "deploy/base/gpu_probe.py"


@pytest.fixture
def probe(tmp_path):
    spec = importlib.util.spec_from_file_location("gpu_probe", PROBE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.STATE = tmp_path / "state"
    module.this_start = lambda: "first"
    module.LEAVE_SECONDS = 0
    return module


async def written(url):
    async with httpx.AsyncClient() as client:
        return float((await client.get(f"{url}/metrics")).text.split()[-1])


async def test_ready_asks_for_one_real_token_and_only_once(probe):
    async with serve(create_mock(0, 0)) as probe.URL:
        assert await written(probe.URL) == 0
        await asyncio.to_thread(probe.ready)
        await asyncio.to_thread(probe.ready)
        assert await written(probe.URL) == 1


async def test_not_ready_while_the_server_is_loading(probe):
    async with serve(create_mock(60, 0)) as probe.URL:
        with pytest.raises(OSError):
            await asyncio.to_thread(probe.ready)
        assert probe.marked("answered") is None


async def test_a_draining_pod_is_not_ready_but_a_restarted_container_is(probe):
    async with serve(create_mock(0, 0)) as probe.URL:
        await asyncio.to_thread(probe.drain)
        with pytest.raises(RuntimeError, match="draining"):
            await asyncio.to_thread(probe.ready)
        probe.this_start = lambda: "second"
        await asyncio.to_thread(probe.ready)


async def test_live_gives_extra_work_only_to_a_server_that_wrote_nothing(probe):
    async with serve(create_mock(0, 0)) as probe.URL, httpx.AsyncClient() as client:
        await asyncio.to_thread(probe.live)
        assert await written(probe.URL) == 0  # first look, nothing to compare with
        await client.post(f"{probe.URL}/v1/chat/completions", json=payload(max_tokens=5))
        await asyncio.to_thread(probe.live)
        assert await written(probe.URL) == 5
        await asyncio.to_thread(probe.live)
        assert await written(probe.URL) == 6


async def test_drain_waits_for_running_answers(probe):
    async with serve(create_mock(0, 0.05)) as probe.URL, httpx.AsyncClient() as client:
        url = f"{probe.URL}/v1/chat/completions"
        answer = asyncio.create_task(client.post(url, json=payload(max_tokens=30)))
        await asyncio.sleep(0.3)
        probe.mark("answered")
        drain = asyncio.create_task(asyncio.to_thread(probe.drain))
        await asyncio.sleep(0.5)
        assert not drain.done() and not answer.done()
        await drain
        assert (await asyncio.wait_for(answer, 1)).status_code == 200


async def test_drain_gives_up_on_a_server_that_is_gone(probe):
    probe.URL = "http://127.0.0.1:1"
    await asyncio.wait_for(asyncio.to_thread(probe.drain), 5)


async def test_a_server_that_never_answered_is_not_waited_for(probe):
    async with serve(create_mock(60, 0)) as probe.URL:
        probe.LEAVE_SECONDS = 60
        await asyncio.wait_for(asyncio.to_thread(probe.drain), 1)
        assert probe.marked("never answered") is not None


async def test_a_server_that_answers_only_after_the_stop_never_becomes_ready(probe):
    async with serve(create_mock(0, 0.5)) as probe.URL:
        ready = asyncio.create_task(asyncio.to_thread(probe.ready))
        await asyncio.sleep(0.2)  # it is waiting for its token now
        await asyncio.to_thread(probe.drain)
        with pytest.raises(RuntimeError, match="draining"):
            await ready
