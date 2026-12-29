"""Shared observability & Agent-native evidence primitives for the TensorPlay ecosystem.

Five signals, one cross-language contract, shared by megaInfer, megaTrain, and megaRL:

* Prometheus text 0.0.4 (Python renderer here; Rust crate for gateways);
* OTLP metrics + traces via the official OpenTelemetry SDK (optional extra);
* single-line JSON logs (or human logs on a TTY) with trace correlation;
* multi-backend training trackers (TensorBoard, W&B, JSONL, console);
* Agent-native optimization evidence ledger & tamper-evident evidence locks
  (Python + Rust byte-identical SHA-256 verification and feedback digests).

Everything is optional and a no-op until configured. Importing this package
never starts a thread, opens a socket or changes the root logger.
"""

from __future__ import annotations

from .config import ObsConfig
from .evidence import (
    EVIDENCE_LOCK_DOMAIN,
    EVIDENCE_SCHEMA_VERSION,
    EvidenceError,
    EvidenceLedger,
    EvidenceLockEntry,
    GateCheck,
    OptimizationEvidenceLock,
    PinnedArtifact,
    TRIAL_LEDGER_DOMAIN,
    TrialEvidence,
    VALID_DIRECTIONS,
    canonical_digest,
    canonical_json,
    sha256_bytes,
    sha256_file,
)
from .jsonlog import (
    HumanLogFormatter,
    JsonLogFormatter,
    LATENCY_BUCKETS_MS,
    configure_logging,
    histogram_totals,
    labeled_sample,
    log_event,
    observe_latency,
)
from .metrics import MetricRegistry, get_registry
from .prometheus import render_prometheus_metrics
from .search import (
    EvidenceSearch,
    HardwareTarget,
    SEARCH_CONTRACT_VERSION,
    SEARCH_SPACE_DOMAIN,
    SearchContractError,
    SearchDimension,
    SearchSpaceSpec,
    VALID_DIMENSION_KINDS,
    VALID_TARGET_KINDS,
    VerificationGate,
    enumerate_space_candidates,
    load_locked_entry,
    seal_evidence_lock,
)
from .tracking import Tracking, parse_key
from .trt_metrics import log_tensorrt_explain, record_tensorrt_explain

__version__ = "0.2.0"

__all__ = [
    "EVIDENCE_LOCK_DOMAIN",
    "EVIDENCE_SCHEMA_VERSION",
    "EvidenceError",
    "EvidenceLedger",
    "EvidenceLockEntry",
    "EvidenceSearch",
    "GateCheck",
    "HardwareTarget",
    "HumanLogFormatter",
    "JsonLogFormatter",
    "LATENCY_BUCKETS_MS",
    "MetricRegistry",
    "ObsConfig",
    "OptimizationEvidenceLock",
    "PinnedArtifact",
    "SEARCH_CONTRACT_VERSION",
    "SEARCH_SPACE_DOMAIN",
    "SearchContractError",
    "SearchDimension",
    "SearchSpaceSpec",
    "TRIAL_LEDGER_DOMAIN",
    "Tracking",
    "TrialEvidence",
    "VALID_DIMENSION_KINDS",
    "VALID_DIRECTIONS",
    "VALID_TARGET_KINDS",
    "VerificationGate",
    "canonical_digest",
    "canonical_json",
    "configure_betterstack",
    "configure_logging",
    "configure_telemetry",
    "enumerate_space_candidates",
    "get_registry",
    "histogram_totals",
    "labeled_sample",
    "load_locked_entry",
    "log_event",
    "observe_latency",
    "parse_key",
    "render_prometheus_metrics",
    "record_tensorrt_explain",
    "log_tensorrt_explain",
    "seal_evidence_lock",
    "sha256_bytes",
    "sha256_file",
    "__version__",
]


def configure_telemetry(*args: object, **kwargs: object) -> bool:
    """Lazy OTLP setup; returns False when the optional extra is absent."""

    from .otel import configure_telemetry as _configure

    return _configure(*args, **kwargs)


def configure_betterstack(*args: object, **kwargs: object) -> object | None:
    """Lazy Better Stack log sink; no-op without a source token."""

    from .betterstack import configure_betterstack as _configure

    return _configure(*args, **kwargs)
