"""Agent-native optimization evidence ledger and tamper-evident evidence lock.

This module is the fifth signal of ``tensorplay-observability`` — turning
observability from passive human-facing monitoring into the deterministic,
machine-readable **Verifier & Search Feedback Plane** for the TensorPlay
ecosystem (``megaInfer``, ``megaTrain``, ``megaRL``).

Design invariants:
* Pure Python standard library (zero TensorPlay, Triton, or third-party deps).
* Canonical JSON + SHA-256 framing is byte-for-byte identical to the sibling
  Rust implementation ``tensorplay_observability::evidence`` (verified by
  ``scripts/check_evidence_parity.sh``).
* Offline search appends verified :class:`TrialEvidence` records to an
  append-only JSONL :class:`EvidenceLedger`, auto-projects live counters/gauges
  into :class:`MetricRegistry`, and produces compact, token-budgeted
  :meth:`EvidenceLedger.summarize_for_agent` payloads.
* Production runtimes never search online: they load and cryptographically
  verify a sealed :class:`OptimizationEvidenceLock` (``evidence.lock.json``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from .metrics import MetricRegistry

EVIDENCE_SCHEMA_VERSION = 1
EVIDENCE_LOCK_DOMAIN = "tp-observability-evidence-lock-v1"
TRIAL_LEDGER_DOMAIN = "tp-observability-trial-ledger-v1"
VALID_DIRECTIONS = frozenset({"maximize", "minimize"})


class EvidenceError(ValueError):
    """Raised when an evidence trial, ledger, or lock fails validation."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _check_finite(value: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EvidenceError(f"{label} must be a finite number, got {type(value).__name__}")
    result = float(value)
    if not math.isfinite(result):
        raise EvidenceError(f"{label} must be finite, got {value!r}")
    return result


def _normalize_json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise EvidenceError(f"non-finite float cannot be canonicalized: {value!r}")
        if value == 0.0:
            return 0.0
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {
            str(k): _normalize_json_value(v)
            for k, v in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (tuple, list)):
        return [_normalize_json_value(item) for item in value]
    raise EvidenceError(f"value of type {type(value).__name__} is not JSON-canonicalizable")


def canonical_json(value: Any) -> str:
    """Serialize ``value`` into deterministic UTF-8 compact JSON (sorted keys)."""

    normalized = _normalize_json_value(value)
    return json.dumps(
        normalized,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    file_path = Path(path)
    if not file_path.is_file():
        raise EvidenceError(f"artifact file does not exist: {file_path}")
    hasher = hashlib.sha256()
    with file_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def canonical_digest(value: Any, *, domain: str = "") -> str:
    """Compute SHA-256 hex digest over optional domain prefix + canonical JSON."""

    hasher = hashlib.sha256()
    if domain:
        hasher.update(domain.encode("utf-8"))
        hasher.update(b"\n")
    hasher.update(canonical_json(value).encode("utf-8"))
    return hasher.hexdigest()


def _validate_sha256_hex(value: str, label: str) -> None:
    if not isinstance(value, str) or len(value) != 64:
        raise EvidenceError(f"{label} must be a 64-char hex SHA-256 digest")
    try:
        int(value, 16)
    except ValueError as exc:
        raise EvidenceError(f"{label} must be hexadecimal") from exc


@dataclass(frozen=True, slots=True)
class GateCheck:
    """Outcome of a single black-box verifier gate."""

    name: str
    passed: bool
    observed: Any = None
    threshold: Any = None
    message: str = ""

    def __post_init__(self) -> None:
        if not self.name or not isinstance(self.name, str):
            raise EvidenceError("gate check requires a non-empty name")
        if not isinstance(self.passed, bool):
            raise EvidenceError(f"gate {self.name!r} passed must be bool")

    def to_dict(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "name": self.name,
            "observed": _normalize_json_value(self.observed),
            "passed": self.passed,
            "threshold": _normalize_json_value(self.threshold),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> GateCheck:
        return cls(
            name=str(payload["name"]),
            passed=bool(payload["passed"]),
            observed=payload.get("observed"),
            threshold=payload.get("threshold"),
            message=str(payload.get("message", "")),
        )


@dataclass(frozen=True, slots=True)
class PinnedArtifact:
    """Hash-pinned kernel or recipe artifact referenced by evidence/lock."""

    name: str
    path: str
    sha256: str
    target: str = "portable"
    entrypoint: str = "run"

    def __post_init__(self) -> None:
        if not self.name or not self.path:
            raise EvidenceError("pinned artifact requires name and relative path")
        _validate_sha256_hex(self.sha256, f"artifact {self.name!r} sha256")
        rel = Path(self.path)
        if rel.is_absolute() or ".." in rel.parts:
            raise EvidenceError(
                f"pinned artifact {self.name!r} path must stay relative: {self.path!r}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "entrypoint": self.entrypoint,
            "name": self.name,
            "path": self.path,
            "sha256": self.sha256,
            "target": self.target,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> PinnedArtifact:
        return cls(
            name=str(payload["name"]),
            path=str(payload["path"]),
            sha256=str(payload["sha256"]),
            target=str(payload.get("target", "portable")),
            entrypoint=str(payload.get("entrypoint", "run")),
        )


@dataclass(frozen=True, slots=True)
class TrialEvidence:
    """One verified optimization trial stored in an :class:`EvidenceLedger`."""

    candidate_id: str
    target_kind: str
    space_digest: str
    hardware_fingerprint: str
    model_digest: str
    workload_signature: str
    proposer: str
    params: dict[str, Any]
    gates: tuple[GateCheck, ...]
    passed: bool
    metrics: dict[str, float]
    primary_metric: str
    direction: str = "maximize"
    parent_id: str = ""
    pinned_artifacts: tuple[PinnedArtifact, ...] = ()
    speedup_vs_baseline: float | None = None
    rationale: str = ""
    timestamp_utc: str = ""
    schema_version: int = EVIDENCE_SCHEMA_VERSION
    domain: str = TRIAL_LEDGER_DOMAIN
    record_digest: str = ""

    def __post_init__(self) -> None:
        if self.schema_version != EVIDENCE_SCHEMA_VERSION:
            raise EvidenceError(
                f"unsupported trial schema_version {self.schema_version}"
            )
        if self.domain != TRIAL_LEDGER_DOMAIN:
            raise EvidenceError(f"unexpected trial domain {self.domain!r}")
        if not self.candidate_id or not self.target_kind:
            raise EvidenceError("trial requires candidate_id and target_kind")
        if self.direction not in VALID_DIRECTIONS:
            raise EvidenceError(f"invalid direction {self.direction!r}")
        if not self.primary_metric:
            raise EvidenceError("trial requires primary_metric")
        clean_metrics: dict[str, float] = {}
        for key, value in sorted(self.metrics.items()):
            clean_metrics[str(key)] = _check_finite(value, f"metrics[{key!r}]")
        object.__setattr__(self, "metrics", clean_metrics)
        object.__setattr__(self, "params", _normalize_json_value(dict(self.params)))
        if self.speedup_vs_baseline is not None:
            object.__setattr__(
                self,
                "speedup_vs_baseline",
                _check_finite(self.speedup_vs_baseline, "speedup_vs_baseline"),
            )
        if self.passed and any(not gate.passed for gate in self.gates):
            raise EvidenceError(
                f"trial {self.candidate_id!r} cannot be passed=True with failed gates"
            )
        if self.record_digest:
            expected = self.computed_digest
            if self.record_digest != expected:
                raise EvidenceError(
                    f"trial {self.candidate_id!r} record_digest mismatch: "
                    f"expected {expected}, got {self.record_digest}"
                )

    def _body_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "direction": self.direction,
            "domain": self.domain,
            "gates": [gate.to_dict() for gate in self.gates],
            "hardware_fingerprint": self.hardware_fingerprint,
            "metrics": dict(self.metrics),
            "model_digest": self.model_digest,
            "params": self.params,
            "parent_id": self.parent_id,
            "passed": self.passed,
            "pinned_artifacts": [art.to_dict() for art in self.pinned_artifacts],
            "primary_metric": self.primary_metric,
            "proposer": self.proposer,
            "rationale": self.rationale,
            "schema_version": self.schema_version,
            "space_digest": self.space_digest,
            "speedup_vs_baseline": self.speedup_vs_baseline,
            "target_kind": self.target_kind,
            "timestamp_utc": self.timestamp_utc,
            "workload_signature": self.workload_signature,
        }

    @property
    def computed_digest(self) -> str:
        return canonical_digest(self._body_dict(), domain=TRIAL_LEDGER_DOMAIN)

    @property
    def primary_value(self) -> float | None:
        return self.metrics.get(self.primary_metric)

    @property
    def failed_gates(self) -> tuple[GateCheck, ...]:
        return tuple(gate for gate in self.gates if not gate.passed)

    @classmethod
    def create(
        cls,
        *,
        candidate_id: str,
        target_kind: str,
        space_digest: str,
        hardware_fingerprint: str,
        model_digest: str,
        workload_signature: str,
        proposer: str,
        params: Mapping[str, Any],
        gates: Sequence[GateCheck],
        metrics: Mapping[str, float],
        primary_metric: str,
        direction: str = "maximize",
        parent_id: str = "",
        pinned_artifacts: Sequence[PinnedArtifact] = (),
        speedup_vs_baseline: float | None = None,
        rationale: str = "",
        timestamp_utc: str | None = None,
        passed: bool | None = None,
    ) -> TrialEvidence:
        gate_tuple = tuple(gates)
        all_passed = all(g.passed for g in gate_tuple) if passed is None else bool(passed)
        ts = timestamp_utc if timestamp_utc is not None else _utc_now_iso()
        provisional = cls(
            candidate_id=candidate_id,
            target_kind=target_kind,
            space_digest=space_digest,
            hardware_fingerprint=hardware_fingerprint,
            model_digest=model_digest,
            workload_signature=workload_signature,
            proposer=proposer,
            params=dict(params),
            gates=gate_tuple,
            passed=all_passed,
            metrics=dict(metrics),
            primary_metric=primary_metric,
            direction=direction,
            parent_id=parent_id,
            pinned_artifacts=tuple(pinned_artifacts),
            speedup_vs_baseline=speedup_vs_baseline,
            rationale=rationale,
            timestamp_utc=ts,
        )
        return cls(
            candidate_id=provisional.candidate_id,
            target_kind=provisional.target_kind,
            space_digest=provisional.space_digest,
            hardware_fingerprint=provisional.hardware_fingerprint,
            model_digest=provisional.model_digest,
            workload_signature=provisional.workload_signature,
            proposer=provisional.proposer,
            params=provisional.params,
            gates=provisional.gates,
            passed=provisional.passed,
            metrics=provisional.metrics,
            primary_metric=provisional.primary_metric,
            direction=provisional.direction,
            parent_id=provisional.parent_id,
            pinned_artifacts=provisional.pinned_artifacts,
            speedup_vs_baseline=provisional.speedup_vs_baseline,
            rationale=provisional.rationale,
            timestamp_utc=provisional.timestamp_utc,
            schema_version=provisional.schema_version,
            domain=provisional.domain,
            record_digest=provisional.computed_digest,
        )

    def verify(self) -> str:
        if not self.record_digest:
            raise EvidenceError(f"trial {self.candidate_id!r} is missing record_digest")
        expected = self.computed_digest
        if self.record_digest != expected:
            raise EvidenceError(
                f"trial {self.candidate_id!r} record_digest mismatch: "
                f"expected {expected}, got {self.record_digest}"
            )
        return self.record_digest

    def to_dict(self) -> dict[str, Any]:
        payload = self._body_dict()
        payload["record_digest"] = self.record_digest or self.computed_digest
        return payload

    def to_json_line(self) -> str:
        return canonical_json(self.to_dict())

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> TrialEvidence:
        return cls(
            candidate_id=str(payload["candidate_id"]),
            target_kind=str(payload["target_kind"]),
            space_digest=str(payload["space_digest"]),
            hardware_fingerprint=str(payload["hardware_fingerprint"]),
            model_digest=str(payload["model_digest"]),
            workload_signature=str(payload["workload_signature"]),
            proposer=str(payload["proposer"]),
            params=dict(payload.get("params", {})),
            gates=tuple(GateCheck.from_dict(g) for g in payload.get("gates", ())),
            passed=bool(payload["passed"]),
            metrics={str(k): float(v) for k, v in payload.get("metrics", {}).items()},
            primary_metric=str(payload["primary_metric"]),
            direction=str(payload.get("direction", "maximize")),
            parent_id=str(payload.get("parent_id", "")),
            pinned_artifacts=tuple(
                PinnedArtifact.from_dict(a) for a in payload.get("pinned_artifacts", ())
            ),
            speedup_vs_baseline=(
                None
                if payload.get("speedup_vs_baseline") is None
                else float(payload["speedup_vs_baseline"])
            ),
            rationale=str(payload.get("rationale", "")),
            timestamp_utc=str(payload.get("timestamp_utc", "")),
            schema_version=int(payload.get("schema_version", EVIDENCE_SCHEMA_VERSION)),
            domain=str(payload.get("domain", TRIAL_LEDGER_DOMAIN)),
            record_digest=str(payload.get("record_digest", "")),
        )


def _trial_sort_key(trial: TrialEvidence) -> tuple[float, str]:
    val = trial.primary_value
    if val is None:
        return (float("inf"), trial.candidate_id)
    score = -val if trial.direction == "maximize" else val
    return (score, trial.candidate_id)


def _compact_trial(trial: TrialEvidence) -> dict[str, Any]:
    return {
        "candidate_id": trial.candidate_id,
        "metrics": dict(trial.metrics),
        "params": dict(trial.params),
        "parent_id": trial.parent_id,
        "pinned_artifacts": [art.to_dict() for art in trial.pinned_artifacts],
        "primary_value": trial.primary_value,
        "proposer": trial.proposer,
        "record_digest": trial.record_digest,
        "speedup_vs_baseline": trial.speedup_vs_baseline,
    }


class EvidenceLedger:
    """Append-only, verifiable trial ledger with Agent feedback summarization."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        registry: MetricRegistry | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.registry = registry
        self._records: list[TrialEvidence] = []
        if self.path is not None and self.path.is_file():
            self._load_existing()

    def _load_existing(self) -> None:
        assert self.path is not None
        text = self.path.read_text(encoding="utf-8")
        for lineno, raw in enumerate(text.splitlines(), 1):
            line = raw.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
                trial = TrialEvidence.from_dict(payload)
                trial.verify()
            except Exception as exc:
                raise EvidenceError(
                    f"invalid trial ledger entry at {self.path}:{lineno}: {exc}"
                ) from exc
            self._records.append(trial)

    @property
    def records(self) -> tuple[TrialEvidence, ...]:
        return tuple(self._records)

    @property
    def ledger_digest(self) -> str:
        return canonical_digest(
            [trial.record_digest for trial in self._records],
            domain=TRIAL_LEDGER_DOMAIN,
        )

    def _project_metrics(self, trial: TrialEvidence) -> None:
        if self.registry is None:
            return
        status = "admitted" if trial.passed else "rejected"
        self.registry.counter(
            "search_trials",
            1,
            target_kind=trial.target_kind,
            status=status,
            proposer=trial.proposer,
        )
        for gate in trial.failed_gates:
            self.registry.counter(
                "search_gate_rejections",
                1,
                target_kind=trial.target_kind,
                gate=gate.name,
            )
        best = self.best()
        if best is not None:
            if best.primary_value is not None:
                self.registry.gauge(
                    "search_best_metric",
                    best.primary_value,
                    target_kind=best.target_kind,
                    metric=best.primary_metric,
                )
            if best.speedup_vs_baseline is not None:
                self.registry.gauge(
                    "search_best_speedup",
                    best.speedup_vs_baseline,
                    target_kind=best.target_kind,
                )

    def append(self, trial: TrialEvidence) -> TrialEvidence:
        trial.verify()
        if any(existing.candidate_id == trial.candidate_id for existing in self._records):
            raise EvidenceError(f"duplicate candidate_id in ledger: {trial.candidate_id!r}")
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", buffering=1) as handle:
                handle.write(trial.to_json_line() + "\n")
        self._records.append(trial)
        self._project_metrics(trial)
        return trial

    def baseline(self) -> TrialEvidence | None:
        for trial in self._records:
            if trial.proposer == "baseline" and trial.passed:
                return trial
        return None

    def admitted(self) -> tuple[TrialEvidence, ...]:
        return tuple(trial for trial in self._records if trial.passed)

    def rejected(self) -> tuple[TrialEvidence, ...]:
        return tuple(trial for trial in self._records if not trial.passed)

    def best(self) -> TrialEvidence | None:
        candidates = [t for t in self._records if t.passed and t.primary_value is not None]
        if not candidates:
            return None
        return min(candidates, key=_trial_sort_key)

    def summarize_for_agent(
        self,
        *,
        max_top_k: int = 5,
        max_failures: int = 5,
    ) -> dict[str, Any]:
        """Produce a compact, token-budgeted feedback payload for an Agent loop."""

        admitted = [t for t in self._records if t.passed and t.primary_value is not None]
        admitted_sorted = sorted(admitted, key=_trial_sort_key)
        rejected = [t for t in self._records if not t.passed]
        rejection_counts: dict[str, int] = {}
        for trial in rejected:
            for gate in trial.failed_gates:
                rejection_counts[gate.name] = rejection_counts.get(gate.name, 0) + 1

        recent_failures = [
            {
                "candidate_id": trial.candidate_id,
                "failed_gates": [
                    {
                        "message": gate.message,
                        "name": gate.name,
                        "observed": gate.observed,
                        "threshold": gate.threshold,
                    }
                    for gate in trial.failed_gates
                ],
                "params": dict(trial.params),
                "proposer": trial.proposer,
                "rationale": trial.rationale,
            }
            for trial in rejected[-max_failures:]
        ]

        baseline_trial = self.baseline()
        best_trial = admitted_sorted[0] if admitted_sorted else None
        primary_metric = self._records[0].primary_metric if self._records else ""
        direction = self._records[0].direction if self._records else "maximize"

        return {
            "admitted_trials": len(admitted),
            "baseline": None if baseline_trial is None else _compact_trial(baseline_trial),
            "best": None if best_trial is None else _compact_trial(best_trial),
            "direction": direction,
            "ledger_digest": self.ledger_digest,
            "primary_metric": primary_metric,
            "recent_failures": recent_failures,
            "rejected_trials": len(rejected),
            "rejection_counts": dict(sorted(rejection_counts.items())),
            "schema_version": EVIDENCE_SCHEMA_VERSION,
            "top_k": [_compact_trial(t) for t in admitted_sorted[:max_top_k]],
            "total_trials": len(self._records),
        }


@dataclass(frozen=True, slots=True)
class EvidenceLockEntry:
    """One sealed optimization winner pinned for deterministic production reuse."""

    target_kind: str
    hardware_fingerprint: str
    model_digest: str
    workload_signature: str
    space_digest: str
    winner_candidate_id: str
    winner_record_digest: str
    params: dict[str, Any]
    primary_metric: str
    direction: str = "maximize"
    baseline_metrics: dict[str, float] = field(default_factory=dict)
    winner_metrics: dict[str, float] = field(default_factory=dict)
    speedup_vs_baseline: float = 1.0
    pinned_artifacts: tuple[PinnedArtifact, ...] = ()
    sealed_at_utc: str = ""

    def __post_init__(self) -> None:
        if not self.target_kind or not self.hardware_fingerprint or not self.model_digest:
            raise EvidenceError(
                "evidence lock entry requires target_kind, hardware_fingerprint, and model_digest"
            )
        if not self.winner_candidate_id:
            raise EvidenceError("evidence lock entry requires winner_candidate_id")
        _validate_sha256_hex(self.winner_record_digest, "winner_record_digest")
        if self.direction not in VALID_DIRECTIONS:
            raise EvidenceError(f"invalid direction {self.direction!r}")
        object.__setattr__(self, "params", _normalize_json_value(dict(self.params)))
        object.__setattr__(
            self,
            "baseline_metrics",
            {
                str(k): _check_finite(v, f"baseline_metrics[{k!r}]")
                for k, v in sorted(self.baseline_metrics.items())
            },
        )
        object.__setattr__(
            self,
            "winner_metrics",
            {
                str(k): _check_finite(v, f"winner_metrics[{k!r}]")
                for k, v in sorted(self.winner_metrics.items())
            },
        )
        object.__setattr__(
            self,
            "speedup_vs_baseline",
            _check_finite(self.speedup_vs_baseline, "speedup_vs_baseline"),
        )

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (
            self.target_kind,
            self.hardware_fingerprint,
            self.model_digest,
            self.workload_signature,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_metrics": dict(self.baseline_metrics),
            "direction": self.direction,
            "hardware_fingerprint": self.hardware_fingerprint,
            "model_digest": self.model_digest,
            "params": self.params,
            "pinned_artifacts": [art.to_dict() for art in self.pinned_artifacts],
            "primary_metric": self.primary_metric,
            "sealed_at_utc": self.sealed_at_utc,
            "space_digest": self.space_digest,
            "speedup_vs_baseline": self.speedup_vs_baseline,
            "target_kind": self.target_kind,
            "winner_candidate_id": self.winner_candidate_id,
            "winner_metrics": dict(self.winner_metrics),
            "winner_record_digest": self.winner_record_digest,
            "workload_signature": self.workload_signature,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> EvidenceLockEntry:
        return cls(
            target_kind=str(payload["target_kind"]),
            hardware_fingerprint=str(payload["hardware_fingerprint"]),
            model_digest=str(payload["model_digest"]),
            workload_signature=str(payload["workload_signature"]),
            space_digest=str(payload["space_digest"]),
            winner_candidate_id=str(payload["winner_candidate_id"]),
            winner_record_digest=str(payload["winner_record_digest"]),
            params=dict(payload.get("params", {})),
            primary_metric=str(payload["primary_metric"]),
            direction=str(payload.get("direction", "maximize")),
            baseline_metrics={
                str(k): float(v) for k, v in payload.get("baseline_metrics", {}).items()
            },
            winner_metrics={
                str(k): float(v) for k, v in payload.get("winner_metrics", {}).items()
            },
            speedup_vs_baseline=float(payload.get("speedup_vs_baseline", 1.0)),
            pinned_artifacts=tuple(
                PinnedArtifact.from_dict(a) for a in payload.get("pinned_artifacts", ())
            ),
            sealed_at_utc=str(payload.get("sealed_at_utc", "")),
        )

    @classmethod
    def from_trials(
        cls,
        winner: TrialEvidence,
        baseline: TrialEvidence | None = None,
        *,
        sealed_at_utc: str | None = None,
    ) -> EvidenceLockEntry:
        winner.verify()
        if not winner.passed:
            raise EvidenceError(
                f"cannot lock rejected candidate {winner.candidate_id!r}"
            )
        speedup = winner.speedup_vs_baseline
        if speedup is None:
            if (
                baseline is not None
                and baseline.primary_value is not None
                and winner.primary_value is not None
                and baseline.primary_value > 0
                and winner.primary_value > 0
            ):
                if winner.direction == "maximize":
                    speedup = winner.primary_value / baseline.primary_value
                else:
                    speedup = baseline.primary_value / winner.primary_value
            else:
                speedup = 1.0
        return cls(
            target_kind=winner.target_kind,
            hardware_fingerprint=winner.hardware_fingerprint,
            model_digest=winner.model_digest,
            workload_signature=winner.workload_signature,
            space_digest=winner.space_digest,
            winner_candidate_id=winner.candidate_id,
            winner_record_digest=winner.record_digest,
            params=winner.params,
            primary_metric=winner.primary_metric,
            direction=winner.direction,
            baseline_metrics=dict(baseline.metrics) if baseline is not None else {},
            winner_metrics=dict(winner.metrics),
            speedup_vs_baseline=speedup,
            pinned_artifacts=winner.pinned_artifacts,
            sealed_at_utc=sealed_at_utc if sealed_at_utc is not None else _utc_now_iso(),
        )


@dataclass(frozen=True, slots=True)
class OptimizationEvidenceLock:
    """Tamper-evident lockfile consumed deterministically by runtimes."""

    entries: tuple[EvidenceLockEntry, ...]
    schema_version: int = EVIDENCE_SCHEMA_VERSION
    domain: str = EVIDENCE_LOCK_DOMAIN
    lock_digest: str = ""

    def __post_init__(self) -> None:
        if self.schema_version != EVIDENCE_SCHEMA_VERSION:
            raise EvidenceError(
                f"unsupported evidence lock schema_version {self.schema_version}"
            )
        if self.domain != EVIDENCE_LOCK_DOMAIN:
            raise EvidenceError(f"unexpected evidence lock domain {self.domain!r}")
        seen: set[tuple[str, str, str, str]] = set()
        for entry in self.entries:
            if entry.key in seen:
                raise EvidenceError(f"duplicate evidence lock entry for key {entry.key!r}")
            seen.add(entry.key)
        if self.lock_digest and self.lock_digest != self.computed_digest:
            raise EvidenceError(
                f"evidence lock_digest mismatch: expected {self.computed_digest}, "
                f"got {self.lock_digest}"
            )

    def _body_dict(self) -> dict[str, Any]:
        ordered = sorted(self.entries, key=lambda item: item.key)
        return {
            "domain": self.domain,
            "entries": [entry.to_dict() for entry in ordered],
            "schema_version": self.schema_version,
        }

    @property
    def computed_digest(self) -> str:
        return canonical_digest(self._body_dict(), domain=EVIDENCE_LOCK_DOMAIN)

    @classmethod
    def create(cls, entries: Sequence[EvidenceLockEntry]) -> OptimizationEvidenceLock:
        ordered = tuple(sorted(entries, key=lambda item: item.key))
        provisional = cls(entries=ordered)
        return cls(
            entries=provisional.entries,
            schema_version=provisional.schema_version,
            domain=provisional.domain,
            lock_digest=provisional.computed_digest,
        )

    def upsert(self, entry: EvidenceLockEntry) -> OptimizationEvidenceLock:
        kept = [existing for existing in self.entries if existing.key != entry.key]
        kept.append(entry)
        return OptimizationEvidenceLock.create(kept)

    def lookup(
        self,
        *,
        target_kind: str,
        hardware_fingerprint: str,
        model_digest: str,
        workload_signature: str,
    ) -> EvidenceLockEntry | None:
        key = (target_kind, hardware_fingerprint, model_digest, workload_signature)
        for entry in self.entries:
            if entry.key == key:
                return entry
        return None

    def verify(
        self,
        *,
        base_dir: str | Path | None = None,
        registry: MetricRegistry | None = None,
    ) -> str:
        """Verify lock digest and (optionally) every pinned artifact SHA-256 on disk."""

        try:
            if not self.lock_digest:
                raise EvidenceError("evidence lock is missing lock_digest")
            expected = self.computed_digest
            if self.lock_digest != expected:
                raise EvidenceError(
                    f"evidence lock_digest mismatch: expected {expected}, got {self.lock_digest}"
                )
            if base_dir is not None:
                root = Path(base_dir).resolve()
                for entry in self.entries:
                    for art in entry.pinned_artifacts:
                        target = (root / art.path).resolve()
                        if not target.is_relative_to(root):
                            raise EvidenceError(
                                f"pinned artifact {art.name!r} escapes base_dir: {art.path!r}"
                            )
                        actual = sha256_file(target)
                        if actual != art.sha256:
                            raise EvidenceError(
                                f"pinned artifact {art.name!r} digest mismatch: "
                                f"expected {art.sha256}, got {actual}"
                            )
        except EvidenceError:
            if registry is not None:
                registry.counter("evidence_lock_drift", 1)
                registry.gauge("evidence_lock_verified", 0)
            raise
        if registry is not None:
            registry.gauge("evidence_lock_verified", 1)
            registry.gauge("evidence_lock_entries", len(self.entries))
        return self.lock_digest

    def to_dict(self) -> dict[str, Any]:
        payload = self._body_dict()
        payload["lock_digest"] = self.lock_digest or self.computed_digest
        return payload

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, indent=indent) + "\n"

    def save(self, path: str | Path) -> Path:
        self.verify()
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(self.to_json(), encoding="utf-8")
        tmp.replace(target)
        return target

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> OptimizationEvidenceLock:
        entries = tuple(
            EvidenceLockEntry.from_dict(item) for item in payload.get("entries", ())
        )
        return cls(
            entries=entries,
            schema_version=int(payload.get("schema_version", EVIDENCE_SCHEMA_VERSION)),
            domain=str(payload.get("domain", EVIDENCE_LOCK_DOMAIN)),
            lock_digest=str(payload.get("lock_digest", "")),
        )

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        verify: bool = True,
        base_dir: str | Path | None = None,
        registry: MetricRegistry | None = None,
    ) -> OptimizationEvidenceLock:
        file_path = Path(path)
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EvidenceError(f"cannot read evidence lock {file_path}: {exc}") from exc
        if not isinstance(payload, dict):
            raise EvidenceError("evidence lock must be a JSON object")
        lock = cls.from_dict(payload)
        if verify:
            lock.verify(base_dir=base_dir, registry=registry)
        return lock


__all__ = [
    "EVIDENCE_LOCK_DOMAIN",
    "EVIDENCE_SCHEMA_VERSION",
    "EvidenceError",
    "EvidenceLedger",
    "EvidenceLockEntry",
    "GateCheck",
    "OptimizationEvidenceLock",
    "PinnedArtifact",
    "TRIAL_LEDGER_DOMAIN",
    "TrialEvidence",
    "VALID_DIRECTIONS",
    "canonical_digest",
    "canonical_json",
    "sha256_bytes",
    "sha256_file",
]
