"""Checks of the CPU path in the running cluster: OpenAI client, limits, cancellation.

The GPU pod is held at zero meanwhile."""

import sys
import threading
import time
from pathlib import Path

import httpx
import openai

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench"))
from cluster import gpu_held_at_zero  # noqa: E402

URL = "http://127.0.0.1:8080"
client = openai.OpenAI(base_url=f"{URL}/v1", api_key="unused", max_retries=0)
hello = [{"role": "user", "content": "Name three primary colours."}]


def metric(name: str) -> float:
    text = httpx.get(f"{URL}/metrics").text
    return next(float(x.split()[-1]) for x in text.splitlines() if x.startswith(name + " "))


def main() -> None:
    answer = client.chat.completions.create(model="berth", messages=hello, max_tokens=40)
    print("not streaming:", repr(answer.choices[0].message.content), "from", answer.model)

    chunks = client.chat.completions.create(
        model="berth", messages=hello, max_tokens=40, stream=True, extra_body={"ignore_eos": True}
    )
    arrivals, text = [], ""
    for chunk in chunks:
        if chunk.choices and chunk.choices[0].delta.content:
            arrivals.append(time.perf_counter())
            text += chunk.choices[0].delta.content
    print(f"streaming: {text!r}, {len(arrivals)} chunks over {arrivals[-1] - arrivals[0]:.2f} s")
    assert arrivals[-1] - arrivals[0] > 0.3, "the stream was buffered"

    long = client.chat.completions.create(
        model="berth",
        messages=[{"role": "user", "content": "Count from 1 to 500."}],
        max_tokens=2000,
        extra_body={"ignore_eos": True},  # otherwise the model may stop before the cap
    )
    print("asked for 2000 tokens:", long.usage.completion_tokens, long.choices[0].finish_reason)
    assert (long.usage.completion_tokens, long.choices[0].finish_reason) == (256, "length")

    for words, want in ((600, 503), (5000, 400)):
        before = metric("berth_demand_requests_total")
        body = {"model": "berth", "messages": [{"role": "user", "content": "word " * words}]}
        reply = httpx.post(f"{URL}/v1/chat/completions", json=body, timeout=30)
        counted = metric("berth_demand_requests_total") - before
        print(f"{words} words: {reply.status_code}, demand +{counted:.0f}, {reply.json()['error']}")
        assert (reply.status_code, counted) == (want, 1 if want == 503 else 0)

    # Two long answers fill the slots, then both clients leave. If llama.cpp kept
    # generating, the next answer would wait for about 500 tokens.
    def leave_early() -> None:
        body = {"model": "berth", "messages": hello, "stream": True, "ignore_eos": True}
        with httpx.stream("POST", f"{URL}/v1/chat/completions", json=body, timeout=60) as reply:
            for _ in reply.iter_raw():
                time.sleep(3)
                return

    threads = [threading.Thread(target=leave_early) for _ in range(2)]
    for thread in threads:
        thread.start()
    time.sleep(1.5)
    full = httpx.post(f"{URL}/v1/chat/completions", json={"model": "berth", "messages": hello})
    print(
        "third request:",
        full.status_code,
        full.json()["error"]["code"],
        dict(full.headers).get("retry-after"),
    )
    assert full.status_code == 503
    for thread in threads:
        thread.join()
    time.sleep(0.5)
    assert metric('berth_inflight_requests{backend="cpu"}') == 0
    started = time.perf_counter()
    client.chat.completions.create(model="berth", messages=hello, max_tokens=1)
    waited = time.perf_counter() - started
    print(f"after both left: slots free, next answer in {waited:.2f} s")
    assert waited < 1, "llama.cpp is still working on answers nobody wants"
    print("LIVE CHECKS PASSED")


with gpu_held_at_zero():
    main()
