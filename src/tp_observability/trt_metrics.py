"""TensorRT backend observability helpers for the TensorPlay Mega ecosystem.

Converts ``Runner.explain()`` and ``PartitionedRunner.explain()`` payloads
into Prometheus-ready metrics in :class:`tp_observability.MetricRegistry` and
structured JSON log events.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

from .jsonlog import log_event
from .metrics import MetricRegistry, get_registry

__all__ = ["log_tensorrt_explain", "record_tensorrt_explain"]

_LOG = logging.getLogger("tp_observability.tensorrt")


def record_tensorrt_explain(
    report: Mapping[str, Any],
    *,
    registry: MetricRegistry | None = None,
    service: str = "tensorplay-tensorrt",
    prefix: str = "tp_trt",
) -> dict[str, float]:
    """Record gauge metrics from a TRT ``explain()`` dictionary."""

    reg = registry if registry is not None else get_registry()
    backend = str(report.get("backend", "unknown"))
    recorded: dict[str, float] = {}

    def _set_gauge(name: str, value: float, **labels: str) -> None:
        key = f"{prefix}_{name}"
        full_labels = {"service": service, "backend": backend, **labels}
        reg.gauge(key, float(value), **full_labels)
        recorded[key] = float(value)

    if "engine" in report and isinstance(report["engine"], Mapping):
        eng = report["engine"]
        _set_gauge(
            "engine_bytes",
            float(eng.get("engine_bytes", 0)),
            precision=str(eng.get("precision", "fp32")),
        )
        _set_gauge(
            "build_time_ms",
            float(eng.get("build_time_ms", 0.0)),
            precision=str(eng.get("precision", "fp32")),
        )
        _set_gauge(
            "cache_hit",
            1.0 if eng.get("cache_hit", False) else 0.0,
        )
        _set_gauge(
            "oob_fallbacks",
            float(report.get("oob_fallbacks", 0)),
        )
        _set_gauge(
            "cuda_graph_captured",
            1.0 if report.get("cuda_graph_captured", False) else 0.0,
        )

    if "stats" in report and isinstance(report["stats"], Mapping):
        stats = report["stats"]
        for field in (
            "trt_nodes",
            "fallback_nodes",
            "stax_nodes",
            "num_engines",
            "num_segments",
        ):
            if field in stats:
                _set_gauge(field, float(stats[field]))

    return recorded


def log_tensorrt_explain(
    report: Mapping[str, Any],
    *,
    service: str = "tensorplay-tensorrt",
    logger: logging.Logger | None = None,
) -> None:
    """Emit a single-line structured JSON log event for a TRT ``explain()``."""

    payload: dict[str, Any] = {
        "service": service,
        "backend": report.get("backend", "unknown"),
    }
    if "engine" in report and isinstance(report["engine"], Mapping):
        payload["precision"] = report["engine"].get("precision")
        payload["engine_bytes"] = report["engine"].get("engine_bytes")
        payload["build_time_ms"] = report["engine"].get("build_time_ms")
        payload["cache_hit"] = report["engine"].get("cache_hit")
    if "stats" in report and isinstance(report["stats"], Mapping):
        payload.update(dict(report["stats"]))
    log_event(logger or _LOG, logging.INFO, "tensorrt.explain", **payload)
