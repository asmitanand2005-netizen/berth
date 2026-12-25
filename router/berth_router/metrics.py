"""Prometheus metrics. The names are a contract: KEDA and the dashboard use them."""

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    disable_created_metrics,
)

BACKENDS = ("cpu", "gpu")
REFUSALS = (
    "invalid_request",  # 400
    "context_exceeded",  # 400
    "prompt_too_long",  # 503
    "overloaded",  # 503
    "backend_unavailable",  # 503
    "gpu_stalled",  # 503
)
TTFT_BUCKETS = (0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8, 12, 20, 30, 60)


class Metrics:
    def __init__(self) -> None:
        disable_created_metrics()
        self.registry = CollectorRegistry()
        self.demand = Counter(
            "berth_demand_requests",
            "Valid requests, including those served by CPU or refused with 503",
            registry=self.registry,
        )
        self.inflight = Gauge(
            "berth_inflight_requests",
            "Requests a backend is working on",
            ["backend"],
            registry=self.registry,
        )
        self.chosen = Counter(
            "berth_backend_requests",
            "Requests sent to each backend",
            ["backend"],
            registry=self.registry,
        )
        self.ttft = Histogram(
            "berth_ttft_seconds",
            "Request received to first nonempty content token, streaming only",
            ["backend"],
            buckets=TTFT_BUCKETS,
            registry=self.registry,
        )
        self.refused = Counter(
            "berth_refused_requests",
            "Requests refused by the router",
            ["reason"],
            registry=self.registry,
        )
        # Export every series at 0. Prometheus cannot see an increase if a series
        # first appears together with its first request.
        for backend in BACKENDS:
            self.inflight.labels(backend)
            self.chosen.labels(backend)
            self.ttft.labels(backend)
        for reason in REFUSALS:
            self.refused.labels(reason)
