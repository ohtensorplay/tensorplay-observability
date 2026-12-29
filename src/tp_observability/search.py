# Copyright 2026 TensorPlay Authors
# SPDX-License-Identifier: Apache-2.0
"""Unified offline search space, verification gate, and evidence-lock controller.

Consolidates the ecosystem-wide search & evidence-locking primitives shared by
``megaInfer``, ``megaTrain``, ``megaRL``, and ``tensorplay.serve`` into
``tensorplay-observability`` (Plane 0.5):

* Pure Python standard library + :mod:`tp_observability.evidence` (zero
  runtime, compiler, or third-party dependencies).
* Typed :class:`HardwareTarget`, :class:`SearchDimension`,
  :class:`SearchSpaceSpec`, and :class:`VerificationGate` schemas.
* :class:`EvidenceSearch` — canonical offline search session backed by an
  append-only :class:`EvidenceLedger` (``trials.jsonl``), untried candidate
  enumeration/proposal, token-budgeted Agent feedback, and deterministic
  evidence-lock sealing.
* :func:`seal_evidence_lock` and :func:`load_locked_entry` — deterministic,
  zero-search production lock loaders shared across all runtimes.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import math
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
from .metrics import MetricRegistry

SEARCH_CONTRACT_VERSION = 1
SEARCH_SPACE_DOMAIN = "tp-observability-search-space-v1"
VALID_DIMENSION_KINDS = frozenset(
    {"categorical", "int_range", "float_range", "bool", "artifact_path"}
)
VALID_TARGET_KINDS = frozenset(
    {
        "training_recipe",
        "inference_kernel",
        "fused_op",
        "rl_sync_pipeline",
        "graph_runtime",
        "custom",
    }
)


class SearchContractError(ValueError):
    """Raised when a search space, candidate, or verification gate is invalid."""


def _slug(value: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "_" for ch in value.strip())
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    return cleaned.strip("_") or "unknown"


@dataclass(frozen=True, slots=True)
class HardwareTarget:
    """Normalized hardware identity used to key sealed evidence locks."""

    accelerator: str
    device_name: str = "generic"
    compute_capability: str = ""
    world_size: int = 1
    memory_mib: int = 0

    def __post_init__(self) -> None:
        if not self.accelerator:
            raise SearchContractError("HardwareTarget requires accelerator")
        if self.world_size < 1:
            raise SearchContractError("HardwareTarget world_size must be >= 1")
        if self.memory_mib < 0:
            raise SearchContractError("HardwareTarget memory_mib must be >= 0")

    @property
    def fingerprint(self) -> str:
        parts = [_slug(self.accelerator)]
        if self.compute_capability:
            parts.append(_slug(self.compute_capability))
        parts.append(_slug(self.device_name))
        parts.append(str(self.world_size))
        return ":".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "accelerator": self.accelerator,
            "compute_capability": self.compute_capability,
            "device_name": self.device_name,
            "fingerprint": self.fingerprint,
            "memory_mib": self.memory_mib,
            "world_size": self.world_size,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> HardwareTarget:
        return cls(
            accelerator=str(payload["accelerator"]),
            device_name=str(payload.get("device_name", "generic")),
            compute_capability=str(payload.get("compute_capability", "")),
            world_size=int(payload.get("world_size", 1)),
            memory_mib=int(payload.get("memory_mib", 0)),
        )


@dataclass(frozen=True, slots=True)
class SearchDimension:
    """One typed tunable parameter inside a :class:`SearchSpaceSpec`."""

    name: str
    kind: str
    choices: tuple[Any, ...] = ()
    low: float | int | None = None
    high: float | int | None = None
    step: float | int | None = None
    default: Any = None
    description: str = ""

    def __post_init__(self) -> None:
        if not self.name:
            raise SearchContractError("SearchDimension requires non-empty name")
        if self.kind not in VALID_DIMENSION_KINDS:
            raise SearchContractError(f"unsupported dimension kind: {self.kind!r}")
        if self.kind == "categorical" and not self.choices:
            raise SearchContractError(
                f"categorical dimension {self.name!r} requires non-empty choices"
            )
        if self.kind in ("int_range", "float_range"):
            if self.low is None or self.high is None:
                raise SearchContractError(
                    f"range dimension {self.name!r} requires low and high"
                )
            if self.low > self.high:
                raise SearchContractError(
                    f"range dimension {self.name!r} has low > high"
                )
            if self.step is not None and self.step <= 0:
                raise SearchContractError(
                    f"range dimension {self.name!r} step must be > 0"
                )
        if self.default is not None:
            self.validate(self.default)

    def validate(self, value: Any) -> Any:
        if self.kind == "bool":
            if not isinstance(value, bool):
                raise SearchContractError(
                    f"dimension {self.name!r} expects bool, got {type(value).__name__}"
                )
            return value
        if self.kind == "categorical":
            if value not in self.choices:
                raise SearchContractError(
                    f"dimension {self.name!r} value {value!r} not in {self.choices!r}"
                )
            return value
        if self.kind == "int_range":
            if isinstance(value, bool) or not isinstance(value, int):
                raise SearchContractError(
                    f"dimension {self.name!r} expects int, got {type(value).__name__}"
                )
            assert self.low is not None and self.high is not None
            if value < self.low or value > self.high:
                raise SearchContractError(
                    f"dimension {self.name!r} value {value} outside [{self.low}, {self.high}]"
                )
            if self.step is not None and (value - int(self.low)) % int(self.step) != 0:
                raise SearchContractError(
                    f"dimension {self.name!r} value {value} does not align with step {self.step}"
                )
            return value
        if self.kind == "float_range":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise SearchContractError(
                    f"dimension {self.name!r} expects float, got {type(value).__name__}"
                )
            fval = float(value)
            assert self.low is not None and self.high is not None
            if not math.isfinite(fval) or fval < float(self.low) or fval > float(self.high):
                raise SearchContractError(
                    f"dimension {self.name!r} value {value!r} outside [{self.low}, {self.high}]"
                )
            return fval
        if self.kind == "artifact_path":
            if not isinstance(value, str) or not value or ".." in value.split("/"):
                raise SearchContractError(
                    f"dimension {self.name!r} expects safe relative artifact path"
                )
            return value
        raise SearchContractError(f"unhandled dimension kind {self.kind!r}")

    def discrete_values(self) -> tuple[Any, ...]:
        """Enumerate discrete values for grid/random proposal generation."""

        if self.kind == "bool":
            return (False, True)
        if self.kind == "categorical":
            return self.choices
        if self.kind == "int_range":
            assert self.low is not None and self.high is not None
            step = int(self.step) if self.step is not None else 1
            return tuple(range(int(self.low), int(self.high) + 1, step))
        return (self.default,) if self.default is not None else ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "choices": list(self.choices),
            "default": self.default,
            "description": self.description,
            "high": self.high,
            "kind": self.kind,
            "low": self.low,
            "name": self.name,
            "step": self.step,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> SearchDimension:
        return cls(
            name=str(payload["name"]),
            kind=str(payload["kind"]),
            choices=tuple(payload.get("choices", ())),
            low=payload.get("low"),
            high=payload.get("high"),
            step=payload.get("step"),
            default=payload.get("default"),
            description=str(payload.get("description", "")),
        )


@dataclass(frozen=True, slots=True)
class SearchSpaceSpec:
    """Declarative specification of a searchable optimization space."""

    name: str
    target_kind: str
    dimensions: tuple[SearchDimension, ...]
    primary_metric: str
    direction: str = "maximize"
    description: str = ""
    schema_version: int = SEARCH_CONTRACT_VERSION

    def __post_init__(self) -> None:
        if not self.name or not self.primary_metric:
            raise SearchContractError("SearchSpaceSpec requires name and primary_metric")
        if self.target_kind not in VALID_TARGET_KINDS:
            raise SearchContractError(f"unsupported target_kind {self.target_kind!r}")
        if self.direction not in VALID_DIRECTIONS:
            raise SearchContractError(f"unsupported direction {self.direction!r}")
        names = [dim.name for dim in self.dimensions]
        if len(names) != len(set(names)):
            raise SearchContractError("SearchSpaceSpec dimensions must have unique names")

    @property
    def dimension_map(self) -> dict[str, SearchDimension]:
        return {dim.name: dim for dim in self.dimensions}

    @property
    def space_digest(self) -> str:
        return canonical_digest(self.to_dict(), domain=SEARCH_SPACE_DOMAIN)

    def default_params(self) -> dict[str, Any]:
        return {
            dim.name: dim.default
            for dim in self.dimensions
            if dim.default is not None
        }

    def validate_params(self, params: Mapping[str, Any]) -> dict[str, Any]:
        dims = self.dimension_map
        unknown = sorted(set(params) - set(dims))
        if unknown:
            raise SearchContractError(f"unknown search parameters: {unknown}")
        resolved = self.default_params()
        for key, value in params.items():
            resolved[key] = dims[key].validate(value)
        return dict(sorted(resolved.items()))

    def candidate_digest(self, params: Mapping[str, Any]) -> str:
        validated = self.validate_params(params)
        return canonical_digest(
            {"params": validated, "space_digest": self.space_digest},
            domain=SEARCH_SPACE_DOMAIN,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "description": self.description,
            "dimensions": [dim.to_dict() for dim in self.dimensions],
            "direction": self.direction,
            "name": self.name,
            "primary_metric": self.primary_metric,
            "schema_version": self.schema_version,
            "target_kind": self.target_kind,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> SearchSpaceSpec:
        return cls(
            name=str(payload["name"]),
            target_kind=str(payload["target_kind"]),
            dimensions=tuple(
                SearchDimension.from_dict(d) for d in payload.get("dimensions", ())
            ),
            primary_metric=str(payload["primary_metric"]),
            direction=str(payload.get("direction", "maximize")),
            description=str(payload.get("description", "")),
            schema_version=int(payload.get("schema_version", SEARCH_CONTRACT_VERSION)),
        )


@dataclass(frozen=True, slots=True)
class VerificationGate:
    """Hard black-box acceptance constraints every candidate must satisfy."""

    max_abs_diff: float | None = None
    max_rel_diff: float | None = None
    min_cosine: float | None = None
    max_loss_delta: float | None = None
    max_grad_norm_rel_diff: float | None = None
    max_peak_memory_mib: float | None = None
    min_speedup_ratio: float | None = None
    require_finite: bool = True
    require_cuda_graph_safe: bool = False
    require_graph_safe: bool = False
    require_quiet_gpu: bool = False

    def evaluate(
        self,
        observations: Mapping[str, Any],
        *,
        is_baseline: bool = False,
    ) -> tuple[bool, tuple[GateCheck, ...]]:
        """Evaluate all configured gates against black-box observations."""

        checks: list[GateCheck] = []

        if self.require_finite:
            finite_ok = bool(observations.get("finite", True))
            checks.append(
                GateCheck(
                    name="finite_outputs",
                    passed=finite_ok,
                    observed=finite_ok,
                    threshold=True,
                    message="ok" if finite_ok else "non-finite loss, grad, or output",
                )
            )

        if self.require_quiet_gpu and "gpu_quiet" in observations:
            quiet_ok = bool(observations["gpu_quiet"])
            checks.append(
                GateCheck(
                    name="quiet_gpu",
                    passed=quiet_ok,
                    observed=quiet_ok,
                    threshold=True,
                    message="ok" if quiet_ok else "accelerator busy during timed measurement",
                )
            )

        if self.require_cuda_graph_safe and "cuda_graph_safe" in observations:
            graph_ok = bool(observations["cuda_graph_safe"])
            checks.append(
                GateCheck(
                    name="cuda_graph_safe",
                    passed=graph_ok,
                    observed=graph_ok,
                    threshold=True,
                    message="ok" if graph_ok else "failed CUDA Graph static capture",
                )
            )

        if self.require_graph_safe and "graph_safe" in observations:
            graph_ok = bool(observations["graph_safe"])
            checks.append(
                GateCheck(
                    name="graph_safe",
                    passed=graph_ok,
                    observed=graph_ok,
                    threshold=True,
                    message="ok" if graph_ok else "failed accelerator graph capture",
                )
            )

        def _check_upper(gate_name: str, obs_key: str, limit: float | None) -> None:
            if limit is None or obs_key not in observations or observations[obs_key] is None:
                return
            val = float(observations[obs_key])
            ok = math.isfinite(val) and val <= limit
            checks.append(
                GateCheck(
                    name=gate_name,
                    passed=ok,
                    observed=val,
                    threshold=limit,
                    message="ok" if ok else f"{obs_key}={val:.6g} exceeds limit {limit:.6g}",
                )
            )

        def _check_lower(gate_name: str, obs_key: str, floor: float | None) -> None:
            if floor is None or obs_key not in observations or observations[obs_key] is None:
                return
            val = float(observations[obs_key])
            ok = math.isfinite(val) and val >= floor
            checks.append(
                GateCheck(
                    name=gate_name,
                    passed=ok,
                    observed=val,
                    threshold=floor,
                    message="ok" if ok else f"{obs_key}={val:.6g} below floor {floor:.6g}",
                )
            )

        _check_upper("max_abs_diff", "max_abs_diff", self.max_abs_diff)
        _check_upper("max_rel_diff", "max_rel_diff", self.max_rel_diff)
        _check_lower("min_cosine", "cosine_sim", self.min_cosine)
        _check_upper("max_loss_delta", "loss_delta", self.max_loss_delta)
        _check_upper(
            "max_grad_norm_rel_diff",
            "grad_norm_rel_diff",
            self.max_grad_norm_rel_diff,
        )
        _check_upper("max_peak_memory_mib", "peak_memory_mib", self.max_peak_memory_mib)
        if not is_baseline:
            _check_lower(
                "min_speedup_ratio",
                "speedup_vs_baseline",
                self.min_speedup_ratio,
            )

        result_tuple = tuple(checks)
        return all(c.passed for c in result_tuple), result_tuple

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_abs_diff": self.max_abs_diff,
            "max_grad_norm_rel_diff": self.max_grad_norm_rel_diff,
            "max_loss_delta": self.max_loss_delta,
            "max_peak_memory_mib": self.max_peak_memory_mib,
            "max_rel_diff": self.max_rel_diff,
            "min_cosine": self.min_cosine,
            "min_speedup_ratio": self.min_speedup_ratio,
            "require_cuda_graph_safe": self.require_cuda_graph_safe,
            "require_finite": self.require_finite,
            "require_graph_safe": self.require_graph_safe,
            "require_quiet_gpu": self.require_quiet_gpu,
        }


def enumerate_space_candidates(
    space: SearchSpaceSpec,
    *,
    constraint_fn: Callable[[dict[str, Any]], bool] | None = None,
    limit: int = 128,
) -> list[dict[str, Any]]:
    """Enumerate valid discrete candidates from ``space`` up to ``limit``."""

    if limit <= 0 or not space.dimensions:
        return []
    names = [dim.name for dim in space.dimensions]
    value_lists = [dim.discrete_values() for dim in space.dimensions]
    if any(not vals for vals in value_lists):
        return []
    out: list[dict[str, Any]] = []
    for combo in itertools.product(*value_lists):
        raw = dict(zip(names, combo, strict=True))
        try:
            validated = space.validate_params(raw)
        except SearchContractError:
            continue
        if constraint_fn is not None and not constraint_fn(validated):
            continue
        out.append(validated)
        if len(out) >= limit:
            break
    return out


def seal_evidence_lock(
    ledger: EvidenceLedger,
    lock_path: str | Path,
) -> tuple[OptimizationEvidenceLock, Path]:
    """Seal the best verified trial from ``ledger`` into ``evidence.lock.json``."""

    winner = ledger.best()
    if winner is None:
        raise EvidenceError("cannot seal evidence lock: no admitted trial in ledger")
    entry = EvidenceLockEntry.from_trials(winner, ledger.baseline())
    target = Path(lock_path)
    if target.is_file():
        lock = OptimizationEvidenceLock.load(target, verify=True).upsert(entry)
    else:
        lock = OptimizationEvidenceLock.create([entry])
    saved = lock.save(target)
    return lock, saved


def load_locked_entry(
    lock_path: str | Path,
    *,
    target_kind: str,
    hardware: HardwareTarget | str,
    model_digest: str,
    workload_signature: str,
    strict: bool = True,
    registry: MetricRegistry | None = None,
) -> tuple[OptimizationEvidenceLock, EvidenceLockEntry | None]:
    """Verify an ``evidence.lock.json`` file and look up one target entry."""

    lock = OptimizationEvidenceLock.load(lock_path, verify=True, registry=registry)
    hw_fp = hardware.fingerprint if isinstance(hardware, HardwareTarget) else str(hardware)
    entry = lock.lookup(
        target_kind=target_kind,
        hardware_fingerprint=hw_fp,
        model_digest=model_digest,
        workload_signature=workload_signature,
    )
    if entry is None and strict:
        raise EvidenceError(
            f"no evidence lock entry for ({target_kind!r}, {hw_fp!r}, "
            f"{model_digest[:12]!r}, {workload_signature!r})"
        )
    return lock, entry


class EvidenceSearch:
    """Unified offline search & evidence-locking session across all Mega runtimes.

    Wraps a :class:`SearchSpaceSpec`, :class:`VerificationGate`,
    :class:`HardwareTarget`, and append-only :class:`EvidenceLedger`
    (``trials.jsonl``), exposing:

    * :meth:`record_baseline` / :meth:`evaluate_candidate` with automatic
      parameter validation and ledger persistence;
    * :meth:`propose_next` (grid or random over untried valid candidates);
    * :meth:`agent_feedback` (token-budgeted digest + untried suggestions);
    * :meth:`seal_lock` / :meth:`load_locked` (tamper-evident lock sealing and
      zero-search production loading).
    """

    def __init__(
        self,
        *,
        work_dir: str | Path,
        space: SearchSpaceSpec,
        hardware: HardwareTarget,
        model_digest: str,
        workload_signature: str,
        evaluator: Callable[
            [dict[str, Any], str, str, str, str, TrialEvidence | None],
            TrialEvidence,
        ]
        | None = None,
        gate: VerificationGate | None = None,
        constraint_fn: Callable[[dict[str, Any]], bool] | None = None,
        registry: MetricRegistry | None = None,
    ) -> None:
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.space = space
        self.hardware = hardware
        self.model_digest = model_digest
        self.workload_signature = workload_signature
        self.evaluator = evaluator
        self.gate = gate or VerificationGate(require_finite=True)
        self.constraint_fn = constraint_fn
        self.registry = registry
        self.ledger = EvidenceLedger(self.work_dir / "trials.jsonl", registry=registry)
        self._write_space_metadata()

    def _write_space_metadata(self) -> None:
        meta = {
            "gate": self.gate.to_dict(),
            "hardware": self.hardware.to_dict(),
            "model_digest": self.model_digest,
            "space": self.space.to_dict(),
            "space_digest": self.space.space_digest,
            "workload_signature": self.workload_signature,
        }
        (self.work_dir / "space.json").write_text(
            json.dumps(meta, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )

    def _tried_digests(self) -> set[str]:
        tried: set[str] = set()
        for rec in self.ledger.records:
            with contextlib.suppress(SearchContractError):
                tried.add(self.space.candidate_digest(rec.params))
        return tried

    def _next_candidate_id(self, prefix: str = "trial") -> str:
        return f"{prefix}-{len(self.ledger.records):04d}"

    def record_trial(self, trial: TrialEvidence) -> TrialEvidence:
        """Append an externally evaluated :class:`TrialEvidence` to the ledger."""

        return self.ledger.append(trial)

    def record_baseline(
        self,
        params: Mapping[str, Any] | None = None,
        *,
        rationale: str = "reference baseline",
    ) -> TrialEvidence:
        """Evaluate (if absent) and record the reference baseline trial."""

        existing = self.ledger.baseline()
        if existing is not None:
            return existing
        if self.evaluator is None:
            raise SearchContractError("EvidenceSearch requires an evaluator callable")
        base_params = self.space.validate_params(
            dict(params) if params is not None else self.space.default_params()
        )
        trial = self.evaluator(
            base_params,
            "baseline-0000",
            "baseline",
            "",
            rationale,
            None,
        )
        return self.ledger.append(trial)

    def evaluate_candidate(
        self,
        params: Mapping[str, Any],
        *,
        candidate_id: str | None = None,
        proposer: str = "agent",
        parent_id: str = "",
        rationale: str = "",
    ) -> TrialEvidence:
        """Validate ``params``, evaluate via ``evaluator``, and append to ledger."""

        if self.evaluator is None:
            raise SearchContractError("EvidenceSearch requires an evaluator callable")
        validated = self.space.validate_params(params)
        if self.constraint_fn is not None and not self.constraint_fn(validated):
            raise SearchContractError(
                f"candidate violates search space constraints: {validated}"
            )
        baseline = self.ledger.baseline()
        cid = candidate_id or self._next_candidate_id(proposer)
        resolved_parent = parent_id or (baseline.candidate_id if baseline is not None else "")
        trial = self.evaluator(
            validated,
            cid,
            proposer,
            resolved_parent,
            rationale,
            baseline,
        )
        return self.ledger.append(trial)

    def propose_next(
        self,
        *,
        strategy: str = "grid",
        count: int = 1,
        seed: int = 0,
        pool_limit: int = 128,
    ) -> list[dict[str, Any]]:
        """Propose untried valid parameter dictionaries from ``self.space``."""

        tried = self._tried_digests()
        pool = [
            cand
            for cand in enumerate_space_candidates(
                self.space, constraint_fn=self.constraint_fn, limit=pool_limit
            )
            if self.space.candidate_digest(cand) not in tried
        ]
        if strategy == "random":
            rng = random.Random(seed + len(self.ledger.records))
            rng.shuffle(pool)
        elif strategy != "grid":
            raise ValueError(f"unsupported proposal strategy: {strategy!r}")
        return pool[: max(count, 0)]

    def agent_feedback(
        self,
        *,
        max_top_k: int = 5,
        max_failures: int = 5,
        suggest_count: int = 3,
    ) -> dict[str, Any]:
        """Return a token-budgeted structured feedback payload for an Agent turn."""

        summary = self.ledger.summarize_for_agent(
            max_top_k=max_top_k, max_failures=max_failures
        )
        summary["hardware_fingerprint"] = self.hardware.fingerprint
        summary["model_digest"] = self.model_digest
        summary["workload_signature"] = self.workload_signature
        summary["space_digest"] = self.space.space_digest
        summary["untried_suggestions"] = self.propose_next(
            strategy="grid", count=suggest_count
        )
        return summary

    def seal_lock(
        self,
        lock_path: str | Path | None = None,
    ) -> tuple[OptimizationEvidenceLock, Path]:
        """Seal the best verified candidate into a tamper-evident evidence lock."""

        target = (
            Path(lock_path) if lock_path is not None else (self.work_dir / "evidence.lock.json")
        )
        return seal_evidence_lock(self.ledger, target)

    def load_locked(
        self,
        lock_path: str | Path | None = None,
        *,
        strict: bool = True,
    ) -> tuple[OptimizationEvidenceLock, EvidenceLockEntry | None]:
        """Verify and look up this session's entry in ``evidence.lock.json``."""

        target = (
            Path(lock_path) if lock_path is not None else (self.work_dir / "evidence.lock.json")
        )
        return load_locked_entry(
            target,
            target_kind=self.space.target_kind,
            hardware=self.hardware,
            model_digest=self.model_digest,
            workload_signature=self.workload_signature,
            strict=strict,
            registry=self.registry,
        )


__all__ = [
    "EVIDENCE_LOCK_DOMAIN",
    "EVIDENCE_SCHEMA_VERSION",
    "EvidenceError",
    "EvidenceLedger",
    "EvidenceLockEntry",
    "EvidenceSearch",
    "GateCheck",
    "HardwareTarget",
    "OptimizationEvidenceLock",
    "PinnedArtifact",
    "SEARCH_CONTRACT_VERSION",
    "SEARCH_SPACE_DOMAIN",
    "SearchContractError",
    "SearchDimension",
    "SearchSpaceSpec",
    "TRIAL_LEDGER_DOMAIN",
    "TrialEvidence",
    "VALID_DIMENSION_KINDS",
    "VALID_DIRECTIONS",
    "VALID_TARGET_KINDS",
    "VerificationGate",
    "canonical_digest",
    "canonical_json",
    "enumerate_space_candidates",
    "load_locked_entry",
    "seal_evidence_lock",
    "sha256_bytes",
    "sha256_file",
]
