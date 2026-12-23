//! Parity helper: verify an evidence lock or summarize a trial ledger JSONL.
//! Used by `scripts/check_evidence_parity.sh` to prove byte-identical output
//! between Python `tp_observability.evidence` and Rust `tensorplay_observability::evidence`.

use std::io::Read;
use std::path::Path;

fn main() {
    let mut args = std::env::args().skip(1);
    let mode = args.next().expect("mode required: lock | summarize");
    let mut input = String::new();
    std::io::stdin().read_to_string(&mut input).unwrap();

    match mode.as_str() {
        "lock" => {
            let base = args.next();
            let summary = tensorplay_observability::verify_evidence_lock_json(
                &input,
                base.as_deref().map(Path::new),
            )
            .unwrap();
            println!(
                "{}:{}:{}",
                summary.lock_digest, summary.entry_count, summary.artifacts_verified
            );
        }
        "summarize" => {
            let max_top_k: usize = args.next().and_then(|v| v.parse().ok()).unwrap_or(5);
            let max_failures: usize = args.next().and_then(|v| v.parse().ok()).unwrap_or(5);
            let val = tensorplay_observability::summarize_ledger_for_agent(
                &input,
                max_top_k,
                max_failures,
            )
            .unwrap();
            print!(
                "{}",
                tensorplay_observability::canonical_json(&val).unwrap()
            );
        }
        other => panic!("unknown mode: {other}"),
    }
}
