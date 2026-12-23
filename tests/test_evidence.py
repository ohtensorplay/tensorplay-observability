"""Tests for the Agent-native Evidence Ledger and Optimization Evidence Lock."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tp_observability import (
    EvidenceError,
    EvidenceLedger,
    EvidenceLockEntry,
    GateCheck,
    MetricRegistry,
    OptimizationEvidenceLock,
    PinnedArtifact,
    TrialEvidence,
    canonical_digest,
    canonical_json,
    sha256_file,
)


def _make_trial(
    candidate_id: str,
    *,
    proposer: str = "agent",
    tokens_per_sec: float = 12000.0,
    gates: tuple[GateCheck, ...] = (GateCheck("finite_loss", True, 1.0, None),),
    speedup: float | None = 1.2,
    pinned: tuple[PinnedArtifact, ...] = (),
) -> TrialEvidence:
    return TrialEvidence.create(
        candidate_id=candidate_id,
        target_kind="training_recipe",
        space_digest="a" * 64,
        hardware_fingerprint="cuda:sm89:rtx4090:1",
        model_digest="b" * 64,
        workload_signature="seq2048_bs4",
        proposer=proposer,
        params={"amp": True, "candidate": candidate_id},
        pinned_artifacts=pinned,
        gates=gates,
        metrics={"tokens_per_sec": tokens_per_sec, "step_ms": 1000.0 / (tokens_per_sec / 1000.0)},
        primary_metric="tokens_per_sec",
        direction="maximize",
        speedup_vs_baseline=speedup,
        timestamp_utc="2026-12-23T00:00:00Z",
    )


def test_canonical_json_and_digest_determinism() -> None:
    a = {"b": 1, "a": [True, 0.0, -0.0, "café"]}
    b = {"a": [True, -0.0, 0.0, "café"], "b": 1}
    assert canonical_json(a) == canonical_json(b)
    assert canonical_digest(a, domain="d") == canonical_digest(b, domain="d")
    assert canonical_digest(a, domain="d1") != canonical_digest(a, domain="d2")
    with pytest.raises(EvidenceError):
        canonical_json({"bad": float("nan")})


def test_ledger_persistence_metric_projection_and_agent_summary(tmp_path: Path) -> None:
    reg = MetricRegistry()
    ledger_path = tmp_path / "trials.jsonl"
    ledger = EvidenceLedger(ledger_path, registry=reg)

    base = _make_trial("base-0", proposer="baseline", tokens_per_sec=10000.0, speedup=1.0)
    bad = _make_trial(
        "cand-1",
        tokens_per_sec=20000.0,
        gates=(
            GateCheck("finite_loss", True, 1.0, None),
            GateCheck("loss_parity", False, 0.25, 0.05, "drifted"),
        ),
        speedup=2.0,
    )
    win = _make_trial("cand-2", tokens_per_sec=16500.0, speedup=1.65)

    ledger.append(base)
    ledger.append(bad)
    ledger.append(win)

    reloaded = EvidenceLedger(ledger_path)
    assert len(reloaded.records) == 3
    assert reloaded.ledger_digest == ledger.ledger_digest
    assert reloaded.best() is not None
    assert reloaded.best().candidate_id == "cand-2"

    summary = reloaded.summarize_for_agent(max_top_k=2, max_failures=2)
    assert summary["total_trials"] == 3
    assert summary["admitted_trials"] == 2
    assert summary["rejected_trials"] == 1
    assert summary["best"]["candidate_id"] == "cand-2"
    assert summary["rejection_counts"] == {"loss_parity": 1}
    assert len(summary["recent_failures"]) == 1
    assert summary["recent_failures"][0]["failed_gates"][0]["name"] == "loss_parity"

    prom = reg.render(prefix="megatrain")
    assert 'megatrain_search_trials{proposer="agent",status="rejected",target_kind="training_recipe"} 1' in prom
    assert 'megatrain_search_gate_rejections{gate="loss_parity",target_kind="training_recipe"} 1' in prom
    assert "megatrain_search_best_speedup" in prom


def test_ledger_detects_tampering(tmp_path: Path) -> None:
    ledger_path = tmp_path / "trials.jsonl"
    ledger = EvidenceLedger(ledger_path)
    ledger.append(_make_trial("base-0", proposer="baseline", tokens_per_sec=10000.0, speedup=1.0))

    raw = json.loads(ledger_path.read_text(encoding="utf-8").strip())
    raw["metrics"]["tokens_per_sec"] = 99999.0
    ledger_path.write_text(json.dumps(raw) + "\n", encoding="utf-8")

    with pytest.raises(EvidenceError, match="record_digest mismatch"):
        EvidenceLedger(ledger_path)


def test_evidence_lock_verify_and_artifact_tamper_detection(tmp_path: Path) -> None:
    kernel = tmp_path / "kernels" / "fast_op.py"
    kernel.parent.mkdir(parents=True)
    kernel.write_text("def run(x):\n    return x * 2\n", encoding="utf-8")
    pinned = PinnedArtifact(
        name="fast_op",
        path="kernels/fast_op.py",
        sha256=sha256_file(kernel),
        target="sm89",
    )

    base = _make_trial("base-0", proposer="baseline", tokens_per_sec=10000.0, speedup=1.0)
    win = _make_trial("cand-1", tokens_per_sec=15000.0, speedup=1.5, pinned=(pinned,))
    entry = EvidenceLockEntry.from_trials(win, base, sealed_at_utc="2026-12-23T00:00:00Z")
    lock = OptimizationEvidenceLock.create([entry])

    lock_path = lock.save(tmp_path / "evidence.lock.json")
    reg = MetricRegistry()
    loaded = OptimizationEvidenceLock.load(lock_path, base_dir=tmp_path, registry=reg)
    found = loaded.lookup(
        target_kind="training_recipe",
        hardware_fingerprint="cuda:sm89:rtx4090:1",
        model_digest="b" * 64,
        workload_signature="seq2048_bs4",
    )
    assert found is not None
    assert found.winner_candidate_id == "cand-1"
    assert found.speedup_vs_baseline == pytest.approx(1.5)

    # Tampering with pinned artifact on disk must trigger drift.
    kernel.write_text("def run(x):\n    return x * 3\n", encoding="utf-8")
    with pytest.raises(EvidenceError, match="digest mismatch"):
        loaded.verify(base_dir=tmp_path, registry=reg)
    assert "evidence_lock_drift" in reg.render(prefix="megainfer")
