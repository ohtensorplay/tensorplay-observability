<div align="center">

# tensorplay-observability

**Shared observability & evidence plane for the [TensorPlay Mega](https://www.tensorplay.cn/) ecosystem.**<br>
<sub>Travel light. Reach the frontier.</sub>

<p>
  <a href="https://www.tensorplay.cn/">Website</a> ·
  <a href="https://www.tensorplay.cn/docs/">Docs</a> ·
  <a href="https://mega.tensorplay.cn/">MegaHub</a> ·
  <a href="#about">About</a> ·
  <a href="#-install">Install</a> ·
  <a href="#-python-usage">Python</a> ·
  <a href="#-snapshot-contract">Contract</a> ·
  <a href="#-rust-usage">Rust</a> ·
  <a href="#-backends-and-mainline-panels">Backends</a> ·
  <a href="#-development">Development</a> ·
  <a href="./CONTRIBUTING.md">Contributing</a> ·
  <a href="./CHANGELOG.md">Changelog</a>
</p>

<p>
  <a href="./README.md"><strong>EN</strong></a> ·
  <a href="./README.zh.md"><strong>中文</strong></a>
</p>

<p>
  <img src="https://img.shields.io/badge/python-%E2%89%A53.12-23347A?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/rust-stable-23347A?style=flat-square&logo=rust&logoColor=white" alt="Rust stable">
  <a href="https://github.com/ohtensorplay/tensorplay-observability/actions/workflows/lint.yml"><img src="https://github.com/ohtensorplay/tensorplay-observability/actions/workflows/lint.yml/badge.svg" alt="Lint"></a>
  <a href="https://github.com/ohtensorplay/tensorplay-observability/actions/workflows/test.yml"><img src="https://github.com/ohtensorplay/tensorplay-observability/actions/workflows/test.yml/badge.svg" alt="Tests"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-23347A?style=flat-square" alt="License: Apache-2.0"></a>
</p>

</div>

---

## About

This package is the **observability and Agent-native evidence plane** for the
TensorPlay Mega ecosystem — shared across **MegaInfer** (inference), **megaTrain**
(training), and **megaRL** (RL post-training). Beyond passive human-facing
monitoring, it serves as the deterministic, tamper-evident feedback spine for
`kern` / `kern-train` offline optimization loops. One wire contract, five
signals, zero mandatory third-party dependencies in the data plane:

| Signal | API | Backend / format |
| --- | --- | --- |
| Metrics (pull) | `MetricRegistry.render(prefix=...)` / Rust `render_prometheus_metrics` | Prometheus text 0.0.4, native labels, real histograms |
| Metrics + traces (push) | `configure_telemetry(prefix=...)` | OpenTelemetry OTLP/HTTP (optional extra) |
| Logs | `JsonLogFormatter`, `HumanLogFormatter`, `configure_logging`, `log_event` | Human one-liner on a TTY, JSON to redirected stderr; Loki / ELK / Better Stack |
| Training curves | `Tracking.log(data, step)` | TensorBoard, W&B, JSONL, stdout, Prometheus |
| Optimization evidence | `EvidenceLedger`, `OptimizationEvidenceLock`, `summarize_for_agent` / Rust `evidence` | Append-only SHA-256 JSONL ledger, tamper-evident `evidence.lock.json`, compact Agent feedback digest |
| Unified search & lock (Plane 0.5) | `tp_observability.search` (`EvidenceSearch`, `SearchSpaceSpec`, `VerificationGate`, `seal_evidence_lock`, `load_locked_entry`) | Shared offline search-space, graph-safety gate (`require_graph_safe`), and deterministic lock loader across `megaInfer`, `megaTrain`, `megaRL`, and `tensorplay.serve.GraphRuntime` |

The Rust and Python Prometheus renderers, log formatters, and SHA-256 evidence
lock / Agent-summary verifiers produce **byte-identical** outputs (verified by
the cross-language contract scripts invoked by `./scripts/check.sh` in CI).
Services can render metrics, emit logs, and verify sealed optimization locks in
Python or in the shared `megaControlPlane` Rust gateway without changing
dashboards, parsers, or queries.

## 📦 Install

The package is pure Python and has **no required runtime dependencies**. The
OTLP exporter and training trackers are opt-in extras:

```bash
# From the repository (until the first PyPI release)
pip install "tensorplay-observability[otel,tracking] @ git+https://github.com/ohtensorplay/tensorplay-observability.git"

# Editable, for development
git clone https://github.com/ohtensorplay/tensorplay-observability.git
cd tensorplay-observability
python -m pip install -e ".[test]"
```

| Extra | Adds |
| --- | --- |
| `otel` | `opentelemetry-api/sdk` + OTLP/HTTP exporter |
| `tracking` | `tensorboard`, `wandb` |
| `test` | `pytest` |
| `dev` | `build`, `pre-commit`, `pytest`, `ruff` |
| `all` | `otel` + `tracking` |

Importing the package opens no socket, starts no thread and never mutates the
root logger; every backend is a no-op until explicitly configured.

## Why a shared package instead of only off-the-shelf libraries

- Open standards and SDKs are used wherever they fit: **OpenTelemetry SDK** for
  OTLP, **Prometheus 0.0.4** exposition, **TensorBoard / W&B** for training
  curves, **Grafana / Loki / Alertmanager / Better Stack** as backends.
- What is *not* off-the-shelf is the glue: a zero-dependency cross-language
  snapshot & evidence format shared by Rust gateways and Python runtimes,
  bounded cardinality, trace/log/metric correlation, tamper-evident SHA-256
  optimization locks, and fail-soft behaviour when a backend is down. That
  shared plane is this package — built for **MegaInfer**, **megaTrain**, and
  **megaRL**.
- Everything is a no-op until configured, so the same code runs unchanged in
  unit tests, embedded libraries, and production gateways.

## 🐍 Python usage

```python
from tp_observability import (
    MetricRegistry, configure_logging, configure_telemetry, Tracking,
    render_prometheus_metrics,
)

configure_logging("INFO", service="megarl")
configure_telemetry(service_name="megarl", prefix="megarl")  # optional extra

registry = MetricRegistry(max_series_per_metric=512)
registry.counter("rollout.generate", 1, model="qwen3")
registry.gauge("policy_version", 7)
registry.observe("tool_duration_ms_histogram", 23.4)

text = registry.render(prefix="megarl")  # scrape this at GET /metrics

with Tracking("megarl", "grpo-run", backends=("tensorboard", "wandb")) as t:
    t.log({"rollout/reward_mean@mean": 0.71, "train/pg_loss@sum": 0.03}, step=12)

# Agent-native Evidence Plane: verifiable trial ledger & sealed evidence lock
from tp_observability import (
    EvidenceLedger, EvidenceLockEntry, GateCheck, OptimizationEvidenceLock, TrialEvidence,
)

ledger = EvidenceLedger("runs/trials.jsonl", registry=registry)
trial = TrialEvidence.create(
    candidate_id="cand-1", target_kind="training_recipe", space_digest="a" * 64,
    hardware_fingerprint="cuda:sm89:rtx4090:1", model_digest="b" * 64,
    workload_signature="seq2048_bs4", proposer="agent",
    params={"amp": True, "amp_dtype": "bfloat16", "fused_optimizer": True},
    gates=(GateCheck("finite_loss", True, 1.5, None, "ok"),),
    metrics={"tokens_per_sec": 16000.0}, primary_metric="tokens_per_sec",
    direction="maximize", speedup_vs_baseline=1.6,
)
ledger.append(trial)
agent_digest = ledger.summarize_for_agent(max_top_k=5, max_failures=5)
lock = OptimizationEvidenceLock.create([EvidenceLockEntry.from_trials(trial)])
lock.save("runs/evidence.lock.json")

# Plane 0.5 Unified Offline Search & Deterministic Lock Loading
from tp_observability.search import (
    EvidenceSearch, HardwareTarget, SearchDimension, SearchSpaceSpec,
    VerificationGate, load_locked_entry, seal_evidence_lock,
)

space = SearchSpaceSpec(
    name="graph_runtime_tune",
    target_kind="graph_runtime",
    primary_metric="latency_ms",
    direction="minimize",
    dimensions=(SearchDimension.categorical("precision", ("fp16", "bf16")),),
)
hw = HardwareTarget(accelerator="cuda", device_name="rtx4090", compute_capability="sm89")
session = EvidenceSearch(
    work_dir="runs/search",
    space=space,
    hardware=hw,
    model_digest="b" * 64,
    workload_signature="img224_bs8",
    gate=VerificationGate(require_graph_safe=True),
)
candidates = session.propose_next(strategy="grid", count=2)
lock, lock_path = seal_evidence_lock(session.ledger, "runs/evidence.lock.json")
_, locked_entry = load_locked_entry(
    lock_path,
    target_kind="graph_runtime",
    hardware=hw,
    model_digest="b" * 64,
    workload_signature="img224_bs8",
)
```

## 📐 Snapshot contract

The snapshot is the cross-language contract shared across megaInfer, megaTrain, and megaRL:

```json
{
  "proxy": {"admitted": 3},
  "gpu": {"util": 0.5},
  "latency_ms_histogram": {"1": 5, "10": 3, "__sum__": 37.5, "__count__": 8},
  "http_requests": [
    {"__value__": 2, "__type__": "counter",
     "__labels__": {"status": "503", "route": "/v1/chat"}}
  ]
}
```

- Leaf numbers / booleans → `counter` by default; names containing gauge
  markers (`_mean`, `_rate`, `in_flight`, `capacity`, `_bytes`, ...) → `gauge`.
- A key ending in `_histogram` renders `_bucket{le=...}`, `_sum`, `_count`.
  Supply `__sum__` / `__count__` for exact totals.
- A descriptor with `__value__` / `__labels__` renders native labels; a list
  of them renders multiple samples of one metric with one HELP/TYPE header.
- Cardinality is bounded per metric: extra label sets increment
  `registry_dropped_label_sets` instead of growing memory.

Any change to this contract must be made in both renderers and covered by the
cross-language byte-identity check — see [CONTRIBUTING.md](CONTRIBUTING.md#the-shared-contract).

## 🦀 Rust usage

```toml
[dependencies]
tensorplay-observability = { path = "../../../../tensorplay-observability/rust" }
```

```rust
let text = tensorplay_observability::render_prometheus_metrics(&snapshot_json, "megarl")?;

let mut fields = serde_json::Map::new();
fields.insert("request_id".into(), serde_json::json!("req-1"));
tensorplay_observability::emit_event(
    "megarl.gateway.chat", "warning", "parser_degraded", fields,
);

// Verify sealed optimization locks & summarize trial ledgers without Python
let lock_summary = tensorplay_observability::verify_evidence_lock_file(
    std::path::Path::new("runs/evidence.lock.json"), None,
)?;
```

`emit_event` writes one line to stderr with the same envelope as Python. On a
TTY it uses the vLLM-style `WARNING 11-26 12:26:40 [file:line] event key=value`
form (with ANSI colours); redirected stderr keeps compact JSON with the
`+00:00` timestamp for Loki / ELK. `TP_OBS_LOG_FORMAT=human|json` and
`TP_OBS_LOG_COLOR=auto|always|never` override the auto choice. `emit_event!`
captures `file!()` / `line!()` at the call site. The stderr writer is locked for
the whole line, so concurrent requests cannot interleave log records.

The crate has a single dependency (`serde_json`) and no runtime, so gateways
can render metrics and logs without pulling in the Python package or an async
runtime.

## 🔌 Backends and mainline panels

- **Prometheus / Grafana / VictoriaMetrics / Thanos / Mimir / Cortex**: scrape
  `/metrics` (text) or `/metrics.json` (legacy JSON) from the gateway.
- **OTLP-only SaaS** (Better Stack, Grafana Cloud OTLP, Datadog, New Relic):
  either deploy an OTel Collector with a `prometheus` receiver → `otlphttp`
  exporter, or set `TP_OTEL_ENABLED=1` with the vendor's OTLP endpoint.
- **Better Stack logs**: set `BETTER_STACK_SOURCE_TOKEN` and attach
  `configure_betterstack(logger)`; records use the same JSON schema as stderr.
- **Loki / ELK / OpenSearch**: parse stderr JSON lines; `event`, `level`,
  `trace_id`, `span_id` are first-class fields.
- **TensorBoard / W&B / SwanLab-style trackers**: `Tracking` fans out from one
  `log()` call; reducer tags (`@mean`, `@sum`, `@p99`) are stripped before
  export and W&B step axes are declared per namespace.

A reference Grafana dashboard lives in [`grafana/service-overview.json`](grafana/service-overview.json).

## 🛠 Development

Requirements: Python ≥ 3.12 and a stable Rust toolchain. Run every CI gate
locally with one command:

```bash
./scripts/check.sh
```

Or individually:

```bash
ruff check src tests                                   # Python lint gate
python -m pytest tests -q                              # Python unit tests
cargo fmt --manifest-path rust/Cargo.toml --check      # Rust formatting
cargo clippy --manifest-path rust/Cargo.toml --all-targets -- -D warnings
cargo test --manifest-path rust/Cargo.toml --locked    # Rust unit tests
./scripts/check.sh                                     # Full lint, test, and Rust/Python byte-identity gates
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the full workflow, and
[CHANGELOG.md](CHANGELOG.md) for release history.

## 🌐 Ecosystem

| Project | Role | Relationship |
| --- | --- | --- |
| [TensorPlay](https://github.com/bluemoon-o2/TensorPlay) | Layer 0 tensor runtime, kernels, & `tensorplay.serve.GraphRuntime` | Consumes `tp_observability.search` for `graph_runtime` tuning/locks |
| [megaControlPlane](https://github.com/ohtensorplay/megacontrolplane) | Plane 0.5 shared Rust gateway, radix cache, & router | Wraps `tensorplay-observability` Rust crate for `/metrics`, logs, & lock verification |
| [megaModel](https://github.com/ohtensorplay/megamodel) | Layer 2 pure specs (`mega_spec`) & modules (`mega_models`) | Model digests feed `EvidenceLedger` & `EvidenceSearch` |
| [megaRecipe](https://github.com/ohtensorplay/megarecipe) | Layer 3 domain recipes (`diffusion`, `embodied`, `physics`, `cua`, `dllm`, `rl_envs`) | Emits trial evidence & verification bundles |
| [MegaInfer](https://github.com/ohtensorplay/megainfer) | Layer 1 `TokenRuntime` | Consumes logs, metrics, OTLP, `EvidenceSearch`, and `OptimizationEvidenceLock` |
| [megaTrain](https://github.com/ohtensorplay/megatrain) | Layer 1 `TrainRuntime` | Consumes `EvidenceSearch`, `EvidenceLedger`, `OptimizationEvidenceLock`, and `Tracking` |
| [megaRL](https://github.com/ohtensorplay/megarl) | Layer 1 `OrchestrationRuntime` | Consumes controller metrics, rollout histograms, `EvidenceSearch`, evidence locks, and `Tracking` |
| [tensorplay-tensorrt](https://github.com/ohtensorplay/tensorplay-tensorrt) | TensorRT compiler backend | Emits engine & partitioner telemetry via `tp_observability.trt_metrics` |
| [MegaHub](https://mega.tensorplay.cn/) | Open model & Space hub | Ecosystem model, dataset, and Space hub |

## License

Apache-2.0 (same as MegaInfer / megaTrain / megaRL). See [LICENSE](LICENSE) and [NOTICE](NOTICE).