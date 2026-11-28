# 接口请求：eval 模块对 `core/` 的两点需求

提出者：eval 模块负责人。日期：2026-11-28。
**状态：两点都已由集成者裁决（2026-11-28），eval 已按裁决实现并有测试。** 本文保留原始请求作为记录，
每节末尾的"裁决"是现行约定。

| 请求 | 裁决 | eval 侧实现 |
|---|---|---|
| 1. 数据摘要字段 | 暂不加 `Trial` 字段，保持约定：`trial.meta["dataset_digest"]`，runner 对每个 trial 都写 | `stats.compare` 的 `_dataset_identity`：全部一致；部分有部分没有 → `EvidenceError`；全都没有 → 允许 |
| 2. 检查结果的落脚处 | `trial.meta["checks"]` + `scores["check_violations"]` + `meta["checks_unknown"]`，由 runner 写 | `metrics.check_summary`、`summarize(...)["checks"]` |
| 3. `Trial.tokens` 键名（集成者附带裁定） | OpenAI usage 名：`prompt_tokens` / `completion_tokens` / `total_tokens` | `metrics.summarize` 读取这三个键，输出仍叫 `prompt` / `completion` / `total` |

## 1. `Trial` 没有数据摘要字段

**现状**：`core.records.Trial` 有 `model` 和 `env` 两个身份字典，没有数据摘要。
`AGENTS.md` 的硬规则是"任何对比要求模型身份、环境身份、数据摘要一致，否则拒绝"。
`env` 里可能带数据文件的 sha256（`EnvBundle.identity` 会放进 `data`），但那只是"挂了什么数据文件"，
不是"评的是哪一版任务集"。

**需要什么**：`Trial` 上一个显式的 `data_digest: str`（或 `dataset_digest`），由 runner 在写 Trial 时
填入 EvalBundle 对应 split 的摘要（`EvalBundle.public_view()["splits"][split]["digest"]` 已经算好了这个值）。

**为什么**：`eval.stats.compare` 现在只能这样执行这条规则：读 `trial.meta["dataset_digest"]`，
有任何一条 trial 带了就要求全部一致，否则 `EvidenceError`。这是一条约定，不是契约：
runner 不写就查不了，"查不了"和"一致"在返回值里目前无法区分。

**当前绕法**：`compare` 里 `_dataset_identity`，加上 docstring 里写明"when present in trial.meta"。
runner 模块若按此约定写 `meta["dataset_digest"]`，规则即可生效。

**裁决（2026-11-28）**：数据摘要暂时保持为约定，不加 `Trial` 字段。runner（`runner/rollout.py`）
对它产出的每个 trial 写 `meta["dataset_digest"]`（按 split）。

eval 按裁决执行：
- 一次 `compare` 里所有有效 trial 的摘要必须相同，否则 `EvidenceError`；
- **部分 trial 有、部分没有**也是 `EvidenceError`（混合记录是不一致的证据）；
- 全都没有仍然允许（手工构造的记录）。
- 只检查有效 trial；有 infra 失败的任务本来就会被拒绝。
- 测试：`tests/eval/test_stats.py::CompareRefusalTests::test_dataset_digest_*`。

以后若要改成 `Trial` 字段，上面的检查逻辑不用变，只是取值位置不同。

**代价**：`Trial.to_dict` / `from_dict` 多一个可选字段；旧记录读入时为 `None`，不破坏兼容。

## 2. 确定性检查结果没有落脚处

**现状**：`EvalBundle.checks: tuple[str, ...]` 声明要跑哪些检查，但 `Trial` 上没有字段承载结果。
`eval.checks.run_all` 返回 `list[CheckResult]`（name / status ∈ {passed, failed, unknown} / detail）。

**需要什么**：两件事之一，由集成者选：
- (a) 定一个约定：检查结果写进 `trial.meta["checks"]`，形状是 `[{"name", "status", "detail"}]`；或
- (b) 给 `Trial` 加一个 `checks: list` 字段。

并且定一条评分规则：`unknown` 不等于 `passed`，不能因为检查"没失败"就给分。

**为什么**：结果级检查存在的目的是抓静默错数（专题 1.5）。如果结果没地方放，
scorer 只能自己决定怎么用，各 workload 会各写一套。

**当前绕法**：没有。eval 只提供 `run_check` / `run_all`，怎么落盘、怎么影响分数留给 runner / scorer。
`CheckResult.detail` 不含任何 gold 内容（只有计数和任务 `meta.expected` 里的期望），
所以放进轨迹或给提案模型看是安全的；这一点有测试（`tests/eval/test_checks.py::DetailHygieneTests`）。

**裁决（2026-11-28）**：选 (a)，由 runner 在评分后写入，三个东西一起写：
- `trial.meta["checks"]` = `[{"name", "status", "detail"}]`；
- `scores["check_violations"]` = 状态为 `failed` 的检查个数（`unknown` 既不算违规也不算通过）；
- `trial.meta["checks_unknown"]` = `unknown` 的个数。
检查结果只记录，不推翻 scorer。

eval 按裁决执行：
- `metrics.check_summary(trials) -> dict | None`：把一个候选的有效 trial 的 `meta["checks"]` 汇总成
  `{name: {"passed": n, "failed": n, "unknown": n}}`；没有任何 trial 带检查时返回 `None`。
  状态不在 passed / failed / unknown 之内的一律计入 `unknown`，永远不会进 `passed`。
- `metrics.summarize(...)["checks"]` 就是它。
- infra 失败的 trial 不计入（runner 本来也不对它们跑检查）。
- 测试：`tests/eval/test_metrics.py::CheckSummaryTests`、`SummarizeTests::test_checks_in_summary`。
- `rsi_harness/runner/rollout.py::_with_checks` 写出的形状已用一次性的 smoke 核对过
  （能被 `check_summary` 正确读出），但没有写成测试，以免 `tests/eval` 依赖 runner。

## 3. `Trial.tokens` 的键名（集成者附带裁定，eval 原先没有提）

eval 原先读 `tokens["prompt"]` / `["completion"]`。裁定：`Trial.tokens` 固定为 OpenAI usage 名
`{"prompt_tokens", "completion_tokens", "total_tokens"}`（整数或 None = 未测量），runner、模型网关、
optimizer 都用这一套。

eval 已改：`metrics.summarize` 读这三个键；**输出**的键保持 `{"prompt", "completion", "total"}`
（optimizer 和报告读这两个短名），映射写在 docstring 里。`total` 的规则与 runner 一致：
有测量到的 `total_tokens` 就用它，否则在 prompt 和 completion 都有测量值时相加得到。
每个分量只有在所有有效 trial 都有测量值时才报数，否则为 `None`。
测试：`tests/eval/test_metrics.py::SummarizeTests::test_runner_shaped_tokens` 等。

## 不属于 core、但相关的一点

`EvalBundle.from_dict` 不校验 `checks` 里的名字是否存在（core 不能 import eval）。
建议 runner 在加载 bundle 时调用 `eval.checks.available()` 校验一次；未知名现在会在 `run_check` 时抛 `ContractError`。
