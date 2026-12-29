# Copyright 2026 TensorPlay Authors
# SPDX-License-Identifier: Apache-2.0
"""Tests for unified tp_observability.search (EvidenceSearch & lock helpers)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tp_observability import (
    EvidenceError,
    EvidenceSearch,
    HardwareTarget,
    MetricRegistry,
    SearchContractError,
    SearchDimension,
    SearchSpaceSpec,
    TrialEvidence,
    VerificationGate,
    enumerate_space_candidates,
    load_locked_entry,
    seal_evidence_lock,
)


def _sample_space() -> SearchSpaceSpec:
    return SearchSpaceSpec(
        name="demo_search_v1",
        target_kind="graph_runtime",
        dimensions=(
            SearchDimension("batch_bucket", "categorical", choices=(1, 4, 8), default=1),
            SearchDimension("use_graph", "bool", default=False),
            SearchDimension("tile_k", "int_range", low=32, high=64, step=32, default=32),
        ),
        primary_metric="throughput_ips",
        direction="maximize",
        description="Unified search test space",
    )


def test_hardware_target_and_space_validation() -> None:
    hw = HardwareTarget(
        accelerator="npu",
        device_name="Ascend 910_9382",
        compute_capability="cann92",
        world_size=2,
        memory_mib=65536,
    )
    assert hw.fingerprint == "npu:cann92:ascend_910_9382:2"
    assert HardwareTarget.from_dict(hw.to_dict()) == hw

    space = _sample_space()
    assert SearchSpaceSpec.from_dict(space.to_dict()) == space
    resolved = space.validate_params({"batch_bucket": 4, "use_graph": True})
    assert resolved == {"batch_bucket": 4, "tile_k": 32, "use_graph": True}

    with pytest.raises(SearchContractError):
        space.validate_params({"unknown_key": 1})
    with pytest.raises(SearchContractError):
        space.validate_params({"tile_k": 48})


def test_verification_gate_evaluates_all_checks() -> None:
    gate = VerificationGate(
        max_abs_diff=1e-2,
        min_cosine=0.99,
        max_peak_memory_mib=1024.0,
        min_speedup_ratio=1.05,
        require_finite=True,
        require_graph_safe=True,
    )
    passed, checks = gate.evaluate(
        {
            "finite": True,
            "graph_safe": True,
            "max_abs_diff": 0.005,
            "cosine_sim": 0.999,
            "peak_memory_mib": 512.0,
            "speedup_vs_baseline": 1.25,
        }
    )
    assert passed is True
    assert len(checks) == 6

    passed_bad, _ = gate.evaluate(
        {
            "finite": True,
            "graph_safe": False,
            "max_abs_diff": 0.05,
            "speedup_vs_baseline": 1.01,
        }
    )
    assert passed_bad is False


def test_evidence_search_end_to_end_seal_and_load(tmp_path: Path) -> None:
    space = _sample_space()
    hw = HardwareTarget(accelerator="musa", device_name="MTT S4000", world_size=1)
    gate = VerificationGate(min_speedup_ratio=1.05, require_finite=True)
    registry = MetricRegistry()

    def constraint(params: dict[str, Any]) -> bool:
        return not (params["batch_bucket"] == 8 and params["tile_k"] == 64)

    candidates = enumerate_space_candidates(space, constraint_fn=constraint, limit=32)
    assert len(candidates) == 10

    def evaluator(
        params: dict[str, Any],
        candidate_id: str,
        proposer: str,
        parent_id: str,
        rationale: str,
        baseline: TrialEvidence | None,
    ) -> TrialEvidence:
        score = 100.0 * params["batch_bucket"] * (1.5 if params["use_graph"] else 1.0)
        speedup = 1.0 if baseline is None else score / baseline.metrics["throughput_ips"]
        passed, checks = gate.evaluate(
            {"finite": True, "speedup_vs_baseline": speedup},
            is_baseline=(proposer == "baseline"),
        )
        return TrialEvidence.create(
            candidate_id=candidate_id,
            parent_id=parent_id,
            target_kind=space.target_kind,
            space_digest=space.space_digest,
            hardware_fingerprint=hw.fingerprint,
            model_digest="a" * 64,
            workload_signature="resnet50_b4",
            proposer=proposer,
            params=params,
            gates=checks,
            passed=passed,
            metrics={"throughput_ips": score},
            primary_metric=space.primary_metric,
            direction=space.direction,
            speedup_vs_baseline=speedup,
            rationale=rationale,
        )

    session = EvidenceSearch(
        work_dir=tmp_path / "search_run",
        space=space,
        hardware=hw,
        model_digest="a" * 64,
        workload_signature="resnet50_b4",
        evaluator=evaluator,
        gate=gate,
        constraint_fn=constraint,
        registry=registry,
    )
    assert (tmp_path / "search_run" / "space.json").is_file()

    base = session.record_baseline()
    assert base.candidate_id == "baseline-0000"
    assert session.record_baseline().candidate_id == "baseline-0000"

    t1 = session.evaluate_candidate({"batch_bucket": 4, "use_graph": True, "tile_k": 32})
    assert t1.passed is True
    assert t1.speedup_vs_baseline == pytest.approx(6.0)

    with pytest.raises(SearchContractError):
        session.evaluate_candidate({"batch_bucket": 8, "use_graph": False, "tile_k": 64})

    feedback = session.agent_feedback(suggest_count=2)
    assert feedback["hardware_fingerprint"] == hw.fingerprint
    assert len(feedback["untried_suggestions"]) == 2
    assert all(
        space.candidate_digest(s)
        not in {space.candidate_digest(base.params), space.candidate_digest(t1.params)}
        for s in feedback["untried_suggestions"]
    )

    lock, lock_path = session.seal_lock()
    assert lock_path.is_file()
    assert len(lock.entries) == 1

    loaded_lock, entry = session.load_locked()
    assert loaded_lock.lock_digest == lock.lock_digest
    assert entry is not None
    assert entry.winner_candidate_id == t1.candidate_id
    assert entry.params == {"batch_bucket": 4, "tile_k": 32, "use_graph": True}

    _, missing = load_locked_entry(
        lock_path,
        target_kind="graph_runtime",
        hardware=hw,
        model_digest="b" * 64,
        workload_signature="resnet50_b4",
        strict=False,
    )
    assert missing is None

    with pytest.raises(EvidenceError):
        load_locked_entry(
            lock_path,
            target_kind="graph_runtime",
            hardware=hw,
            model_digest="b" * 64,
            workload_signature="resnet50_b4",
            strict=True,
        )

    _, sealed_again = seal_evidence_lock(session.ledger, tmp_path / "alt.lock.json")
    assert sealed_again.is_file()
