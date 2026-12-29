<div align="center">

# tensorplay-observability

**[TensorPlay Mega](https://www.tensorplay.cn/zh-CN/) 生态共享的可观测性与证据基础设施。**<br>
<sub>轻装上阵，直抵前沿。</sub>

<p>
  <a href="https://www.tensorplay.cn/zh-CN/">官网</a> ·
  <a href="https://www.tensorplay.cn/docs/">文档</a> ·
  <a href="https://mega.tensorplay.cn/">MegaHub</a> ·
  <a href="#简介">简介</a> ·
  <a href="#-安装">安装</a> ·
  <a href="#-python-用法">Python</a> ·
  <a href="#-快照契约">契约</a> ·
  <a href="#-rust-用法">Rust</a> ·
  <a href="#-后端与主面板">后端</a> ·
  <a href="#-开发">开发</a> ·
  <a href="./CONTRIBUTING.md">贡献指南</a> ·
  <a href="./CHANGELOG.md">更新日志</a>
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

## 简介

本包是 TensorPlay Mega 生态的**新一代可观测性与 Agent 证据反馈面**，统一服务于
**MegaInfer**（推理）、**megaTrain**（训练）与 **megaRL**（强化学习后训练）。
不止于给人看仪表盘与日志，更承担 `kern` / `kern-train` 离线调优闭环的确定性
验证账本与防篡改证据锁。一套跨语言契约、五类信号、数据面零强制第三方依赖：

| 信号 | API | 后端 / 格式 |
| --- | --- | --- |
| 指标（拉取） | `MetricRegistry.render(prefix=...)` / Rust `render_prometheus_metrics` | Prometheus text 0.0.4，原生标签，真实直方图 |
| 指标 + 链路（推送） | `configure_telemetry(prefix=...)` | OpenTelemetry OTLP/HTTP（可选 extra） |
| 日志 | `JsonLogFormatter`、`HumanLogFormatter`、`configure_logging`、`log_event` | TTY 用人读单行格式，重定向时输出 JSON；Loki / ELK / Better Stack |
| 训练曲线 | `Tracking.log(data, step)` | TensorBoard、W&B、JSONL、stdout、Prometheus |
| 优化证据与锁 | `EvidenceLedger`、`OptimizationEvidenceLock`、`summarize_for_agent` / Rust `evidence` | SHA-256 防篡改 JSONL 试次账本、`evidence.lock.json` 与紧凑 Agent 反馈摘要 |
| 统一搜索与锁（Plane 0.5） | `tp_observability.search`（`EvidenceSearch`、`SearchSpaceSpec`、`VerificationGate`、`seal_evidence_lock`、`load_locked_entry`） | 供 `megaInfer`、`megaTrain`、`megaRL` 与 `tensorplay.serve.GraphRuntime` 共享的离线搜索空间、图安全门禁与确定性锁加载器 |

Rust 与 Python 的 Prometheus 渲染器、日志格式化器以及 SHA-256 证据锁 / Agent
反馈摘要输出**逐字节一致**（CI 中由 `./scripts/check.sh` 统一执行跨语言一致性门禁），
因此服务既可以在 Python 侧，也可以在共享的 `megaControlPlane` Rust 网关侧完成指标渲染、
日志输出与冷启动证据锁校验，仪表盘、解析器与 Agent 闭环工具无需任何改动。

## 📦 安装

本包是纯 Python 实现，**没有必需的运行时依赖**。OTLP 导出器与训练跟踪器都是
可选 extra：

```bash
# 从仓库安装（首个 PyPI 版本发布前）
pip install "tensorplay-observability[otel,tracking] @ git+https://github.com/ohtensorplay/tensorplay-observability.git"

# 可编辑安装，用于开发
git clone https://github.com/ohtensorplay/tensorplay-observability.git
cd tensorplay-observability
python -m pip install -e ".[test]"
```

| Extra | 新增依赖 |
| --- | --- |
| `otel` | `opentelemetry-api/sdk` + OTLP/HTTP 导出器 |
| `tracking` | `tensorboard`、`wandb` |
| `test` | `pytest` |
| `dev` | `build`、`pre-commit`、`pytest`、`ruff` |
| `all` | `otel` + `tracking` |

导入本包不会打开 socket、不会启动线程，也不会修改 root logger；所有后端在
显式配置前都是 no-op。

## 为什么需要共享包，而不是只用现成库

- 凡是适合用标准的场景都用标准与官方 SDK：**OpenTelemetry SDK** 负责 OTLP，
  **Prometheus 0.0.4** 负责暴露格式，**TensorBoard / W&B** 负责训练曲线，
  **Grafana / Loki / Alertmanager / Better Stack** 作为后端。
- 真正不现成的是跨语言公共平面：Rust 网关与 Python 运行时共享的零依赖快照与
  证据格式、有界基数、trace/log/metric 关联、防篡改 SHA-256 优化证据锁，以及
  后端不可用时的 fail-soft 行为。这部分就是本包，统一服务于 **MegaInfer**、
  **megaTrain** 与 **megaRL**。
- 一切在配置前都是 no-op，因此同一份代码可以原样运行在单元测试、嵌入式库和
  生产网关中。

## 🐍 Python 用法

```python
from tp_observability import (
    MetricRegistry, configure_logging, configure_telemetry, Tracking,
    render_prometheus_metrics,
)

configure_logging("INFO", service="megarl")
configure_telemetry(service_name="megarl", prefix="megarl")  # 可选 extra

registry = MetricRegistry(max_series_per_metric=512)
registry.counter("rollout.generate", 1, model="qwen3")
registry.gauge("policy_version", 7)
registry.observe("tool_duration_ms_histogram", 23.4)

text = registry.render(prefix="megarl")  # 在 GET /metrics 中返回

with Tracking("megarl", "grpo-run", backends=("tensorboard", "wandb")) as t:
    t.log({"rollout/reward_mean@mean": 0.71, "train/pg_loss@sum": 0.03}, step=12)

# Agent-Native 证据面：防篡改试次账本与优化证据锁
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

# Plane 0.5 统一离线搜索与确定性锁加载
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

## 📐 快照契约

快照是 megaInfer / megaTrain / megaRL 共享的跨语言契约：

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

- 叶子数字 / 布尔值默认渲染为 `counter`；名称中包含 gauge 标记
  （`_mean`、`_rate`、`in_flight`、`capacity`、`_bytes` 等）时渲染为 `gauge`。
- 以 `_histogram` 结尾的 key 渲染为 `_bucket{le=...}`、`_sum`、`_count`。
  通过 `__sum__` / `__count__` 提供精确总量。
- 带 `__value__` / `__labels__` 的描述符渲染为原生标签；描述符列表表示同一
  指标的多条样本，只输出一次 HELP/TYPE。
- 每个指标的基数有上限：超出的标签集合会递增
  `registry_dropped_label_sets`，而不是无限增长内存。

对该契约的任何修改都必须同时落到两个渲染器，并由跨语言逐字节一致检查覆盖 —— 参见
[CONTRIBUTING.md](CONTRIBUTING.md#the-shared-contract)。

## 🦀 Rust 用法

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

// 零 Python 依赖校验优化证据锁与试次账本
let lock_summary = tensorplay_observability::verify_evidence_lock_file(
    std::path::Path::new("runs/evidence.lock.json"), None,
)?;
```

`emit_event` 向 stderr 写一行日志，信封与 Python 一致：TTY 上使用参考实现风格的
`WARNING 11-26 12:26:40 [file:line] event key=value`（带 ANSI 颜色），重定向时写
紧凑 JSON 与 `+00:00` 时间戳。`TP_OBS_LOG_FORMAT=human|json`、
`TP_OBS_LOG_COLOR=auto|always|never` 可以覆盖自动选择；`emit_event!` 在调用点捕获
`file!()` / `line!()`。整行持有 stderr 锁，并发请求不会交错。

该 crate 只有一个依赖（`serde_json`）且无需运行时，网关因此可以在不引入
Python 包或异步运行时的情况下渲染指标和日志。

## 🔌 后端与主面板

- **Prometheus / Grafana / VictoriaMetrics / Thanos / Mimir / Cortex**：抓取
  网关的 `/metrics`（文本）或 `/metrics.json`（旧版 JSON）。
- **仅支持 OTLP 的 SaaS**（Better Stack、Grafana Cloud OTLP、Datadog、
  New Relic）：部署带 `prometheus` receiver → `otlphttp` exporter 的 OTel
  Collector，或设置 `TP_OTEL_ENABLED=1` 并使用厂商的 OTLP endpoint。
- **Better Stack 日志**：设置 `BETTER_STACK_SOURCE_TOKEN` 后挂载
  `configure_betterstack(logger)`；日志记录与 stderr 使用同一 JSON schema。
- **Loki / ELK / OpenSearch**：直接解析 stderr 的 JSON 行；`event`、`level`、
  `trace_id`、`span_id` 都是一等字段。
- **TensorBoard / W&B / SwanLab 类跟踪器**：`Tracking` 从一次 `log()` 调用
  fan-out 到所有后端；导出前会去掉 reducer 标记（`@mean`、`@sum`、`@p99`），
  并按命名空间声明 W&B 的 step 轴。

参考 Grafana 仪表盘位于 [`grafana/service-overview.json`](grafana/service-overview.json)。

## 🛠 开发

环境要求：Python ≥ 3.12 和稳定版 Rust 工具链。用一条命令在本地运行全部 CI 检查：

```bash
./scripts/check.sh
```

或分别运行：

```bash
ruff check src tests                                   # Python lint
python -m pytest tests -q                              # Python 单元测试
cargo fmt --manifest-path rust/Cargo.toml --check      # Rust 格式
cargo clippy --manifest-path rust/Cargo.toml --all-targets -- -D warnings
cargo test --manifest-path rust/Cargo.toml --locked    # Rust 单元测试
./scripts/check.sh                                     # 完整 lint、单测与 Rust/Python 逐字节一致门禁
```

完整流程见 [CONTRIBUTING.md](CONTRIBUTING.md)，版本历史见
[CHANGELOG.md](CHANGELOG.md)。

## 🌐 生态

| 项目 | 角色 | 与本包的关系 |
| --- | --- | --- |
| [TensorPlay](https://github.com/bluemoon-o2/TensorPlay) | Layer 0 张量运行时、算子与 `tensorplay.serve.GraphRuntime` | 使用 `tp_observability.search` 管理 `graph_runtime` 调优与锁 |
| [megaControlPlane](https://github.com/ohtensorplay/megacontrolplane) | Plane 0.5 共享 Rust 网关、Radix 缓存与路由 | 封装 `tensorplay-observability` Rust crate 渲染 `/metrics`、日志与证据锁校验 |
| [megaModel](https://github.com/ohtensorplay/megamodel) | Layer 2 纯数据结构（`mega_spec`）与模型库（`mega_models`） | 模型摘要接入 `EvidenceLedger` 与 `EvidenceSearch` |
| [megaRecipe](https://github.com/ohtensorplay/megarecipe) | Layer 3 领域工作流（`diffusion`/`embodied`/`physics`/`cua`/`dllm`/`rl_envs`） | 输出试次证据与验证报告 |
| [MegaInfer](https://github.com/ohtensorplay/megainfer) | Layer 1 `TokenRuntime` | 使用日志、指标、OTLP、`EvidenceSearch` 与 `OptimizationEvidenceLock` |
| [megaTrain](https://github.com/ohtensorplay/megatrain) | Layer 1 `TrainRuntime` | 使用 `EvidenceSearch`、`EvidenceLedger`、`OptimizationEvidenceLock` 与 `Tracking` |
| [megaRL](https://github.com/ohtensorplay/megarl) | Layer 1 `OrchestrationRuntime` | 使用控制器指标、rollout 直方图、`EvidenceSearch`、证据锁与 `Tracking` |
| [tensorplay-tensorrt](https://github.com/ohtensorplay/tensorplay-tensorrt) | TensorRT 编译后端 | 通过 `tp_observability.trt_metrics` 上报引擎与分区遥测 |
| [MegaHub](https://mega.tensorplay.cn/) | 模型与体验社区 | 生态开放模型、数据集与在线体验平台 |

## 许可证

Apache-2.0（与 MegaInfer / megaTrain / megaRL 相同）。参见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。