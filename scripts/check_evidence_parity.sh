#!/usr/bin/env bash
# Verify Python and Rust evidence digests, lock verification, and Agent
# feedback summaries are byte-for-byte identical.
set -euo pipefail
cd "$(dirname "$0")/.."

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

python3 - "$tmp" <<'PY'
import sys
from pathlib import Path
from tp_observability import (
    EvidenceLedger,
    EvidenceLockEntry,
    GateCheck,
    OptimizationEvidenceLock,
    PinnedArtifact,
    TrialEvidence,
    canonical_json,
    sha256_file,
)

tmp = Path(sys.argv[1])
art_path = tmp / "kernels" / "fused_rms.py"
art_path.parent.mkdir(parents=True, exist_ok=True)
art_path.write_text("def run(x):\n    return x\n", encoding="utf-8")
art_sha = sha256_file(art_path)
pinned = PinnedArtifact(
    name="fused_rms",
    path="kernels/fused_rms.py",
    sha256=art_sha,
    target="sm89",
    entrypoint="run",
)

ledger = EvidenceLedger(tmp / "trials.jsonl")
base = TrialEvidence.create(
    candidate_id="base-0",
    target_kind="training_recipe",
    space_digest="a" * 64,
    hardware_fingerprint="cuda:sm89:rtx4090:1",
    model_digest="b" * 64,
    workload_signature="seq2048_bs4",
    proposer="baseline",
    params={"amp": False, "fused_optimizer": False},
    gates=(GateCheck("finite_loss", True, 1.5, None, "ok"),),
    metrics={"step_ms": 40.0, "tokens_per_sec": 10000.0},
    primary_metric="tokens_per_sec",
    direction="maximize",
    speedup_vs_baseline=1.0,
    rationale="reference baseline",
    timestamp_utc="2026-12-23T00:00:00Z",
)
ledger.append(base)

rejected = TrialEvidence.create(
    candidate_id="cand-1",
    parent_id="base-0",
    target_kind="training_recipe",
    space_digest="a" * 64,
    hardware_fingerprint="cuda:sm89:rtx4090:1",
    model_digest="b" * 64,
    workload_signature="seq2048_bs4",
    proposer="agent",
    params={"amp": True, "amp_dtype": "float16", "note": "café"},
    gates=(
        GateCheck("finite_loss", True, 1.51, None, "ok"),
        GateCheck("max_loss_delta", False, 0.09, 0.05, "loss drift"),
    ),
    metrics={"step_ms": 20.0, "tokens_per_sec": 20000.0},
    primary_metric="tokens_per_sec",
    direction="maximize",
    speedup_vs_baseline=2.0,
    rationale="fp16 drifted",
    timestamp_utc="2026-12-23T00:01:00Z",
)
ledger.append(rejected)

winner = TrialEvidence.create(
    candidate_id="cand-2",
    parent_id="base-0",
    target_kind="training_recipe",
    space_digest="a" * 64,
    hardware_fingerprint="cuda:sm89:rtx4090:1",
    model_digest="b" * 64,
    workload_signature="seq2048_bs4",
    proposer="agent",
    params={"amp": True, "amp_dtype": "bfloat16", "fused_optimizer": True},
    pinned_artifacts=(pinned,),
    gates=(
        GateCheck("finite_loss", True, 1.501, None, "ok"),
        GateCheck("max_loss_delta", True, 0.001, 0.05, "ok"),
    ),
    metrics={"step_ms": 25.0, "tokens_per_sec": 16000.0},
    primary_metric="tokens_per_sec",
    direction="maximize",
    speedup_vs_baseline=1.6,
    rationale="bf16 + fused adamw",
    timestamp_utc="2026-12-23T00:02:00Z",
)
ledger.append(winner)

lock = OptimizationEvidenceLock.create(
    [
        EvidenceLockEntry.from_trials(
            winner, base, sealed_at_utc="2026-12-23T00:03:00Z"
        )
    ]
)
lock_path = lock.save(tmp / "evidence.lock.json")
lock.verify(base_dir=tmp)

(tmp / "py_lock.txt").write_text(
    f"{lock.lock_digest}:{len(lock.entries)}:1\n", encoding="utf-8"
)
(tmp / "py_summary.txt").write_text(
    canonical_json(ledger.summarize_for_agent(max_top_k=5, max_failures=5)),
    encoding="utf-8",
)
PY

(cd rust && cargo run --locked -q --example evidence -- lock "$tmp" < "$tmp/evidence.lock.json") > "$tmp/rs_lock.txt"
(cd rust && cargo run --locked -q --example evidence -- summarize 5 5 < "$tmp/trials.jsonl") > "$tmp/rs_summary.txt"

diff -u "$tmp/py_lock.txt" "$tmp/rs_lock.txt"
diff -u "$tmp/py_summary.txt" "$tmp/rs_summary.txt"
echo "Python/Rust evidence lock & agent feedback summaries are byte-identical."
