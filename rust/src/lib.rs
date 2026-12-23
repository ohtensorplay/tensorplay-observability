//! Shared observability & Agent-native evidence primitives for the TensorPlay ecosystem.
//!
//! Shared across `megaInfer`, `megaTrain`, and `megaRL`:
//! * Dependency-free Prometheus 0.0.4 text exposition renderer;
//! * Single-line JSON and TTY human log formatters;
//! * Verification-first optimization `evidence` module (canonical JSON, SHA-256,
//!   tamper-evident `evidence.lock.json` verification, `trials.jsonl` ledger
//!   verification, and compact Agent feedback summarization).

pub mod evidence;
pub mod humanlog;
pub mod jsonlog;
pub mod metrics;

pub use evidence::{
    canonical_digest, canonical_json, sha256_bytes, sha256_file, summarize_ledger_for_agent,
    verify_evidence_lock_file, verify_evidence_lock_json, verify_trial_ledger_jsonl, EvidenceError,
    EvidenceLockSummary, LedgerSummary, EVIDENCE_LOCK_DOMAIN, EVIDENCE_SCHEMA_VERSION,
    TRIAL_LEDGER_DOMAIN,
};
pub use humanlog::{emit_event_at, render_human_log};
pub use jsonlog::{emit_event, render_json_log};
pub use metrics::{render_prometheus_metrics, render_service_metrics};
