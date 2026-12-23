//! Agent-native optimization evidence ledger & tamper-evident evidence lock.
//!
//! Byte-for-byte mirror of Python `tp_observability.evidence`, using only
//! `serde_json` and a built-in FIPS 180-4 SHA-256 implementation so Rust
//! gateways and CLIs can verify `evidence.lock.json`, `trials.jsonl`, and
//! pinned kernel artifacts with zero extra crate dependencies.

use std::collections::{BTreeMap, HashSet};
use std::fmt::{self, Write as _};
use std::fs::File;
use std::io::Read;
use std::path::{Component, Path};

use serde_json::{Map, Value};

pub const EVIDENCE_SCHEMA_VERSION: u64 = 1;
pub const EVIDENCE_LOCK_DOMAIN: &str = "tp-observability-evidence-lock-v1";
pub const TRIAL_LEDGER_DOMAIN: &str = "tp-observability-trial-ledger-v1";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EvidenceError(pub String);

impl fmt::Display for EvidenceError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for EvidenceError {}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EvidenceLockSummary {
    pub lock_digest: String,
    pub entry_count: usize,
    pub artifacts_verified: usize,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LedgerSummary {
    pub ledger_digest: String,
    pub total_trials: usize,
    pub admitted_trials: usize,
    pub rejected_trials: usize,
}

// ---------------------------------------------------------------------------
// Minimal dependency-free FIPS 180-4 SHA-256
// ---------------------------------------------------------------------------

const SHA256_K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

struct Sha256 {
    state: [u32; 8],
    buf: [u8; 64],
    buf_len: usize,
    total_len: u64,
}

impl Sha256 {
    fn new() -> Self {
        Self {
            state: [
                0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
                0x5be0cd19,
            ],
            buf: [0u8; 64],
            buf_len: 0,
            total_len: 0,
        }
    }

    fn compress(state: &mut [u32; 8], block: &[u8; 64]) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                block[4 * i],
                block[4 * i + 1],
                block[4 * i + 2],
                block[4 * i + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }

        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = *state;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let temp1 = h
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(SHA256_K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(maj);

            h = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }

        state[0] = state[0].wrapping_add(a);
        state[1] = state[1].wrapping_add(b);
        state[2] = state[2].wrapping_add(c);
        state[3] = state[3].wrapping_add(d);
        state[4] = state[4].wrapping_add(e);
        state[5] = state[5].wrapping_add(f);
        state[6] = state[6].wrapping_add(g);
        state[7] = state[7].wrapping_add(h);
    }

    fn update(&mut self, mut data: &[u8]) {
        self.total_len = self.total_len.wrapping_add(data.len() as u64);
        if self.buf_len > 0 {
            let take = (64 - self.buf_len).min(data.len());
            self.buf[self.buf_len..self.buf_len + take].copy_from_slice(&data[..take]);
            self.buf_len += take;
            data = &data[take..];
            if self.buf_len == 64 {
                let block = self.buf;
                Self::compress(&mut self.state, &block);
                self.buf_len = 0;
            }
        }
        while data.len() >= 64 {
            let block: [u8; 64] = data[..64].try_into().unwrap();
            Self::compress(&mut self.state, &block);
            data = &data[64..];
        }
        if !data.is_empty() {
            self.buf[..data.len()].copy_from_slice(data);
            self.buf_len = data.len();
        }
    }

    fn finalize_hex(mut self) -> String {
        let bit_len = self.total_len.wrapping_mul(8);
        self.buf[self.buf_len] = 0x80;
        self.buf_len += 1;
        if self.buf_len > 56 {
            self.buf[self.buf_len..64].fill(0);
            let block = self.buf;
            Self::compress(&mut self.state, &block);
            self.buf_len = 0;
        }
        self.buf[self.buf_len..56].fill(0);
        self.buf[56..64].copy_from_slice(&bit_len.to_be_bytes());
        let block = self.buf;
        Self::compress(&mut self.state, &block);

        let mut out = String::with_capacity(64);
        for word in self.state {
            let _ = write!(&mut out, "{word:08x}");
        }
        out
    }
}

pub fn sha256_bytes(data: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(data);
    hasher.finalize_hex()
}

pub fn sha256_file(path: &Path) -> Result<String, EvidenceError> {
    let mut file = File::open(path)
        .map_err(|e| EvidenceError(format!("cannot open {}: {e}", path.display())))?;
    let mut hasher = Sha256::new();
    let mut chunk = [0u8; 65536];
    loop {
        let n = file
            .read(&mut chunk)
            .map_err(|e| EvidenceError(format!("cannot read {}: {e}", path.display())))?;
        if n == 0 {
            break;
        }
        hasher.update(&chunk[..n]);
    }
    Ok(hasher.finalize_hex())
}

// ---------------------------------------------------------------------------
// Canonical JSON + domain-separated SHA-256 (Python parity)
// ---------------------------------------------------------------------------

fn write_canonical(value: &Value, out: &mut String) -> Result<(), EvidenceError> {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                let _ = write!(out, "{i}");
            } else if let Some(u) = n.as_u64() {
                let _ = write!(out, "{u}");
            } else if let Some(f) = n.as_f64() {
                if !f.is_finite() {
                    return Err(EvidenceError(
                        "non-finite float cannot be canonicalized".into(),
                    ));
                }
                let norm = if f == 0.0 { 0.0 } else { f };
                let rendered = serde_json::to_string(&norm)
                    .map_err(|e| EvidenceError(format!("float render error: {e}")))?;
                out.push_str(&rendered);
            } else {
                return Err(EvidenceError("unsupported JSON number".into()));
            }
        }
        Value::String(s) => {
            let rendered = serde_json::to_string(s)
                .map_err(|e| EvidenceError(format!("string render error: {e}")))?;
            out.push_str(&rendered);
        }
        Value::Array(items) => {
            out.push('[');
            for (idx, item) in items.iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                }
                write_canonical(item, out)?;
            }
            out.push(']');
        }
        Value::Object(map) => {
            out.push('{');
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort();
            for (idx, key) in keys.iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                }
                let rendered_key = serde_json::to_string(key)
                    .map_err(|e| EvidenceError(format!("key render error: {e}")))?;
                out.push_str(&rendered_key);
                out.push(':');
                write_canonical(&map[*key], out)?;
            }
            out.push('}');
        }
    }
    Ok(())
}

pub fn canonical_json(value: &Value) -> Result<String, EvidenceError> {
    let mut out = String::new();
    write_canonical(value, &mut out)?;
    Ok(out)
}

pub fn canonical_digest(value: &Value, domain: &str) -> Result<String, EvidenceError> {
    let body = canonical_json(value)?;
    let mut hasher = Sha256::new();
    if !domain.is_empty() {
        hasher.update(domain.as_bytes());
        hasher.update(b"\n");
    }
    hasher.update(body.as_bytes());
    Ok(hasher.finalize_hex())
}

fn validate_sha256_hex(s: &str, label: &str) -> Result<(), EvidenceError> {
    if s.len() != 64 || !s.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(EvidenceError(format!("{label} must be 64 hex chars")));
    }
    Ok(())
}

fn is_safe_relative_path(path_str: &str) -> bool {
    let p = Path::new(path_str);
    if p.is_absolute() || path_str.is_empty() {
        return false;
    }
    !p.components().any(|c| {
        matches!(
            c,
            Component::ParentDir | Component::RootDir | Component::Prefix(_)
        )
    })
}

// ---------------------------------------------------------------------------
// Evidence Lock Verification
// ---------------------------------------------------------------------------

pub fn verify_evidence_lock_json(
    raw_json: &str,
    base_dir: Option<&Path>,
) -> Result<EvidenceLockSummary, EvidenceError> {
    let parsed: Value = serde_json::from_str(raw_json)
        .map_err(|e| EvidenceError(format!("invalid evidence lock JSON: {e}")))?;
    let obj = parsed
        .as_object()
        .ok_or_else(|| EvidenceError("evidence lock must be a JSON object".into()))?;

    let schema_version = obj
        .get("schema_version")
        .and_then(Value::as_u64)
        .ok_or_else(|| EvidenceError("evidence lock missing schema_version".into()))?;
    if schema_version != EVIDENCE_SCHEMA_VERSION {
        return Err(EvidenceError(format!(
            "unsupported evidence lock schema_version {schema_version}"
        )));
    }
    let domain = obj
        .get("domain")
        .and_then(Value::as_str)
        .ok_or_else(|| EvidenceError("evidence lock missing domain".into()))?;
    if domain != EVIDENCE_LOCK_DOMAIN {
        return Err(EvidenceError(format!(
            "unexpected evidence lock domain {domain:?}"
        )));
    }
    let declared_digest = obj
        .get("lock_digest")
        .and_then(Value::as_str)
        .ok_or_else(|| EvidenceError("evidence lock missing lock_digest".into()))?;
    validate_sha256_hex(declared_digest, "lock_digest")?;

    let entries = obj
        .get("entries")
        .and_then(Value::as_array)
        .ok_or_else(|| EvidenceError("evidence lock missing entries array".into()))?;

    let mut seen_keys: HashSet<(String, String, String, String)> = HashSet::new();
    let mut keyed_entries: Vec<((String, String, String, String), Value)> =
        Vec::with_capacity(entries.len());
    let mut artifacts_verified = 0usize;

    for entry in entries {
        let eobj = entry
            .as_object()
            .ok_or_else(|| EvidenceError("lock entry must be an object".into()))?;
        let target_kind = eobj
            .get("target_kind")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| EvidenceError("lock entry missing target_kind".into()))?;
        let hw = eobj
            .get("hardware_fingerprint")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| EvidenceError("lock entry missing hardware_fingerprint".into()))?;
        let model = eobj
            .get("model_digest")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| EvidenceError("lock entry missing model_digest".into()))?;
        let workload = eobj
            .get("workload_signature")
            .and_then(Value::as_str)
            .unwrap_or("");
        let winner_digest = eobj
            .get("winner_record_digest")
            .and_then(Value::as_str)
            .ok_or_else(|| EvidenceError("lock entry missing winner_record_digest".into()))?;
        validate_sha256_hex(winner_digest, "winner_record_digest")?;

        let key = (
            target_kind.to_string(),
            hw.to_string(),
            model.to_string(),
            workload.to_string(),
        );
        if !seen_keys.insert(key.clone()) {
            return Err(EvidenceError(format!("duplicate lock entry key {key:?}")));
        }

        if let Some(arts) = eobj.get("pinned_artifacts").and_then(Value::as_array) {
            for art in arts {
                let aobj = art
                    .as_object()
                    .ok_or_else(|| EvidenceError("pinned artifact must be an object".into()))?;
                let aname = aobj
                    .get("name")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .ok_or_else(|| EvidenceError("pinned artifact missing name".into()))?;
                let apath = aobj
                    .get("path")
                    .and_then(Value::as_str)
                    .ok_or_else(|| EvidenceError("pinned artifact missing path".into()))?;
                if !is_safe_relative_path(apath) {
                    return Err(EvidenceError(format!(
                        "pinned artifact {aname:?} path must stay relative: {apath:?}"
                    )));
                }
                let expected_sha = aobj
                    .get("sha256")
                    .and_then(Value::as_str)
                    .ok_or_else(|| EvidenceError("pinned artifact missing sha256".into()))?;
                validate_sha256_hex(expected_sha, aname)?;
                if let Some(root) = base_dir {
                    let full = root.join(apath);
                    let actual_sha = sha256_file(&full)?;
                    if actual_sha != expected_sha {
                        return Err(EvidenceError(format!(
                            "pinned artifact {aname:?} digest mismatch: expected {expected_sha}, got {actual_sha}"
                        )));
                    }
                    artifacts_verified += 1;
                }
            }
        }
        keyed_entries.push((key, entry.clone()));
    }

    keyed_entries.sort_by(|a, b| a.0.cmp(&b.0));
    let sorted_entries: Vec<Value> = keyed_entries.into_iter().map(|(_, v)| v).collect();

    let mut body = Map::new();
    body.insert("domain".into(), Value::String(domain.into()));
    body.insert("entries".into(), Value::Array(sorted_entries));
    body.insert(
        "schema_version".into(),
        Value::Number(schema_version.into()),
    );

    let computed = canonical_digest(&Value::Object(body), EVIDENCE_LOCK_DOMAIN)?;
    if computed != declared_digest {
        return Err(EvidenceError(format!(
            "evidence lock_digest mismatch: expected {computed}, got {declared_digest}"
        )));
    }

    Ok(EvidenceLockSummary {
        lock_digest: computed,
        entry_count: entries.len(),
        artifacts_verified,
    })
}

pub fn verify_evidence_lock_file(
    lock_path: &Path,
    base_dir: Option<&Path>,
) -> Result<EvidenceLockSummary, EvidenceError> {
    let raw = std::fs::read_to_string(lock_path)
        .map_err(|e| EvidenceError(format!("cannot read {}: {e}", lock_path.display())))?;
    verify_evidence_lock_json(&raw, base_dir)
}

// ---------------------------------------------------------------------------
// Trial Ledger Verification & Agent Feedback Digest
// ---------------------------------------------------------------------------

fn verify_trial_value(trial: &Value) -> Result<(String, bool), EvidenceError> {
    let obj = trial
        .as_object()
        .ok_or_else(|| EvidenceError("trial record must be an object".into()))?;
    let candidate_id = obj
        .get("candidate_id")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| EvidenceError("trial missing candidate_id".into()))?;
    let declared_digest = obj
        .get("record_digest")
        .and_then(Value::as_str)
        .ok_or_else(|| EvidenceError("trial missing record_digest".into()))?;
    validate_sha256_hex(declared_digest, "record_digest")?;

    let passed = obj
        .get("passed")
        .and_then(Value::as_bool)
        .ok_or_else(|| EvidenceError("trial missing passed bool".into()))?;
    if let Some(gates) = obj.get("gates").and_then(Value::as_array) {
        let all_gates_ok = gates
            .iter()
            .all(|g| g.get("passed").and_then(Value::as_bool).unwrap_or(false));
        if passed && !all_gates_ok {
            return Err(EvidenceError(format!(
                "trial {candidate_id:?} cannot be passed=true with failed gates"
            )));
        }
    }

    let mut body = obj.clone();
    body.remove("record_digest");
    let computed = canonical_digest(&Value::Object(body), TRIAL_LEDGER_DOMAIN)?;
    if computed != declared_digest {
        return Err(EvidenceError(format!(
            "trial {candidate_id:?} record_digest mismatch: expected {computed}, got {declared_digest}"
        )));
    }
    Ok((computed, passed))
}

pub fn verify_trial_ledger_jsonl(raw_jsonl: &str) -> Result<LedgerSummary, EvidenceError> {
    let mut digests: Vec<Value> = Vec::new();
    let mut seen_ids: HashSet<String> = HashSet::new();
    let mut admitted = 0usize;
    let mut rejected = 0usize;

    for (idx, raw_line) in raw_jsonl.lines().enumerate() {
        let line = raw_line.trim();
        if line.is_empty() {
            continue;
        }
        let val: Value = serde_json::from_str(line)
            .map_err(|e| EvidenceError(format!("invalid JSON on line {}: {e}", idx + 1)))?;
        let cid = val
            .get("candidate_id")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if !seen_ids.insert(cid.clone()) {
            return Err(EvidenceError(format!("duplicate candidate_id {cid:?}")));
        }
        let (digest, passed) = verify_trial_value(&val)?;
        digests.push(Value::String(digest));
        if passed {
            admitted += 1;
        } else {
            rejected += 1;
        }
    }

    let ledger_digest = canonical_digest(&Value::Array(digests), TRIAL_LEDGER_DOMAIN)?;
    Ok(LedgerSummary {
        ledger_digest,
        total_trials: admitted + rejected,
        admitted_trials: admitted,
        rejected_trials: rejected,
    })
}

fn compact_trial_value(trial: &Value) -> Value {
    let primary_metric = trial
        .get("primary_metric")
        .and_then(Value::as_str)
        .unwrap_or("");
    let primary_value = trial
        .get("metrics")
        .and_then(Value::as_object)
        .and_then(|m| m.get(primary_metric))
        .cloned()
        .unwrap_or(Value::Null);

    let mut out = Map::new();
    out.insert(
        "candidate_id".into(),
        trial.get("candidate_id").cloned().unwrap_or(Value::Null),
    );
    out.insert(
        "metrics".into(),
        trial
            .get("metrics")
            .cloned()
            .unwrap_or_else(|| Value::Object(Map::new())),
    );
    out.insert(
        "params".into(),
        trial
            .get("params")
            .cloned()
            .unwrap_or_else(|| Value::Object(Map::new())),
    );
    out.insert(
        "parent_id".into(),
        trial
            .get("parent_id")
            .cloned()
            .unwrap_or_else(|| Value::String(String::new())),
    );
    out.insert(
        "pinned_artifacts".into(),
        trial
            .get("pinned_artifacts")
            .cloned()
            .unwrap_or_else(|| Value::Array(Vec::new())),
    );
    out.insert("primary_value".into(), primary_value);
    out.insert(
        "proposer".into(),
        trial.get("proposer").cloned().unwrap_or(Value::Null),
    );
    out.insert(
        "record_digest".into(),
        trial.get("record_digest").cloned().unwrap_or(Value::Null),
    );
    out.insert(
        "speedup_vs_baseline".into(),
        trial
            .get("speedup_vs_baseline")
            .cloned()
            .unwrap_or(Value::Null),
    );
    Value::Object(out)
}

pub fn summarize_ledger_for_agent(
    raw_jsonl: &str,
    max_top_k: usize,
    max_failures: usize,
) -> Result<Value, EvidenceError> {
    let summary = verify_trial_ledger_jsonl(raw_jsonl)?;
    let mut records: Vec<Value> = Vec::new();
    for raw_line in raw_jsonl.lines() {
        let line = raw_line.trim();
        if !line.is_empty() {
            records.push(serde_json::from_str(line).unwrap());
        }
    }

    let primary_metric = records
        .first()
        .and_then(|r| r.get("primary_metric"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let direction = records
        .first()
        .and_then(|r| r.get("direction"))
        .and_then(Value::as_str)
        .unwrap_or("maximize")
        .to_string();

    let mut admitted: Vec<&Value> = Vec::new();
    let mut rejected: Vec<&Value> = Vec::new();
    let mut baseline: Option<&Value> = None;
    let mut rejection_counts: BTreeMap<String, u64> = BTreeMap::new();

    for rec in &records {
        let passed = rec.get("passed").and_then(Value::as_bool).unwrap_or(false);
        let proposer = rec.get("proposer").and_then(Value::as_str).unwrap_or("");
        if passed && baseline.is_none() && proposer == "baseline" {
            baseline = Some(rec);
        }
        let pm = rec
            .get("primary_metric")
            .and_then(Value::as_str)
            .unwrap_or("");
        let has_primary = rec
            .get("metrics")
            .and_then(Value::as_object)
            .and_then(|m| m.get(pm))
            .and_then(Value::as_f64)
            .is_some();
        if passed && has_primary {
            admitted.push(rec);
        } else if !passed {
            rejected.push(rec);
            if let Some(gates) = rec.get("gates").and_then(Value::as_array) {
                for g in gates {
                    if !g.get("passed").and_then(Value::as_bool).unwrap_or(false) {
                        if let Some(gname) = g.get("name").and_then(Value::as_str) {
                            *rejection_counts.entry(gname.to_string()).or_insert(0) += 1;
                        }
                    }
                }
            }
        }
    }

    fn score_of(rec: &Value) -> (f64, &str) {
        let pm = rec
            .get("primary_metric")
            .and_then(Value::as_str)
            .unwrap_or("");
        let dir = rec
            .get("direction")
            .and_then(Value::as_str)
            .unwrap_or("maximize");
        let val = rec
            .get("metrics")
            .and_then(Value::as_object)
            .and_then(|m| m.get(pm))
            .and_then(Value::as_f64)
            .unwrap_or(f64::INFINITY);
        let s = if dir == "maximize" { -val } else { val };
        let cid = rec
            .get("candidate_id")
            .and_then(Value::as_str)
            .unwrap_or("");
        (s, cid)
    }

    admitted.sort_by(|a, b| {
        let sa = score_of(a);
        let sb = score_of(b);
        sa.0.total_cmp(&sb.0).then_with(|| sa.1.cmp(sb.1))
    });

    let top_k: Vec<Value> = admitted
        .iter()
        .take(max_top_k)
        .map(|r| compact_trial_value(r))
        .collect();
    let best = admitted
        .first()
        .map(|r| compact_trial_value(r))
        .unwrap_or(Value::Null);
    let baseline_val = baseline.map(compact_trial_value).unwrap_or(Value::Null);

    let start_fail = rejected.len().saturating_sub(max_failures);
    let recent_failures: Vec<Value> = rejected[start_fail..]
        .iter()
        .map(|rec| {
            let failed_gates: Vec<Value> = rec
                .get("gates")
                .and_then(Value::as_array)
                .map(|gs| {
                    gs.iter()
                        .filter(|g| !g.get("passed").and_then(Value::as_bool).unwrap_or(false))
                        .map(|g| {
                            let mut fm = Map::new();
                            fm.insert(
                                "message".into(),
                                g.get("message")
                                    .cloned()
                                    .unwrap_or_else(|| Value::String(String::new())),
                            );
                            fm.insert("name".into(), g.get("name").cloned().unwrap_or(Value::Null));
                            fm.insert(
                                "observed".into(),
                                g.get("observed").cloned().unwrap_or(Value::Null),
                            );
                            fm.insert(
                                "threshold".into(),
                                g.get("threshold").cloned().unwrap_or(Value::Null),
                            );
                            Value::Object(fm)
                        })
                        .collect()
                })
                .unwrap_or_default();
            let mut fobj = Map::new();
            fobj.insert(
                "candidate_id".into(),
                rec.get("candidate_id").cloned().unwrap_or(Value::Null),
            );
            fobj.insert("failed_gates".into(), Value::Array(failed_gates));
            fobj.insert(
                "params".into(),
                rec.get("params")
                    .cloned()
                    .unwrap_or_else(|| Value::Object(Map::new())),
            );
            fobj.insert(
                "proposer".into(),
                rec.get("proposer").cloned().unwrap_or(Value::Null),
            );
            fobj.insert(
                "rationale".into(),
                rec.get("rationale")
                    .cloned()
                    .unwrap_or_else(|| Value::String(String::new())),
            );
            Value::Object(fobj)
        })
        .collect();

    let mut rej_map = Map::new();
    for (k, v) in rejection_counts {
        rej_map.insert(k, Value::Number(v.into()));
    }

    let mut out = Map::new();
    out.insert(
        "admitted_trials".into(),
        Value::Number((admitted.len() as u64).into()),
    );
    out.insert("baseline".into(), baseline_val);
    out.insert("best".into(), best);
    out.insert("direction".into(), Value::String(direction));
    out.insert("ledger_digest".into(), Value::String(summary.ledger_digest));
    out.insert("primary_metric".into(), Value::String(primary_metric));
    out.insert("recent_failures".into(), Value::Array(recent_failures));
    out.insert(
        "rejected_trials".into(),
        Value::Number((rejected.len() as u64).into()),
    );
    out.insert("rejection_counts".into(), Value::Object(rej_map));
    out.insert(
        "schema_version".into(),
        Value::Number(EVIDENCE_SCHEMA_VERSION.into()),
    );
    out.insert("top_k".into(), Value::Array(top_k));
    out.insert(
        "total_trials".into(),
        Value::Number((summary.total_trials as u64).into()),
    );
    Ok(Value::Object(out))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn sha256_matches_nist_vectors() {
        assert_eq!(
            sha256_bytes(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            sha256_bytes(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert_eq!(
            sha256_bytes(b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"),
            "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"
        );
    }

    #[test]
    fn canonical_json_sorts_nested_keys() {
        let v = json!({"z": 1, "a": {"d": true, "b": "café"}});
        assert_eq!(
            canonical_json(&v).unwrap(),
            r#"{"a":{"b":"café","d":true},"z":1}"#
        );
    }
}
