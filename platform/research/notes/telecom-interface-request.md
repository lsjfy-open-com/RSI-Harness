# 接口请求：telecom_nlq workload 对 `core/`、`runner/`、`eval/` 的约定与观察

提出者：`workloads/telecom_nlq/` 模块负责人。日期：2026-11-28。
**状态：没有未决的改动请求。** 本文记录本模块依赖的约定、两处已经自行适配的地方，以及对其他模块的观察。
本模块没有修改 `core/`、`runner/`、`eval/` 的任何文件。

## 1. 基础设施失败如何穿过 `run_agent`（依赖 D11）

**约定**：模型客户端抛出的 `HarnessError` 子类（`ModelError`、`SandboxError`、`BudgetError`，以及
runner 的 `RolloutDeadline`）由 `run_agent` 记入 trace 后**原样重新抛出**，由 runner 记为 `infra_failed`。
其余客户端异常被转成 `output.error = "model_error: <类型名>"`，按正常计分的失败处理。

**为什么**：D11 要求传输失败不计分、workload 自身的 bug 直接抛出。`run_agent` 无法区分二者，只能按
异常类型分流。若 runner 以后改了 `RolloutDeadline` 的基类，需要通知本模块。

**测试**：`tests/workloads/test_agent.py` 里的 HarnessError 传播用例。

## 2. 划分摘要：已改用 `core.tasks_digest`

`workload.split_digests` 最初用 `digest([task.to_dict() for task in tasks])`（与顺序有关）。`run_final_test`
用 `TestSeal.verify` 校验的是 `core.tasks_digest(tasks)`（与顺序无关），两者不相等，封印被拒。本模块已
改为直接调用 `core.tasks_digest`，`RolloutContext.dataset_digests` 与封印现在是同一个值。

**观察**：`TestSeal.verify` 抛的是 `EvidenceError`（"seal does not match this candidate / task set / model /
environment"），不指出是哪一个身份不匹配。排查时需要逐个比对四个摘要。不请求改动，只是记录。

## 3. trace 事件的结构（供 runner 与 eval 读取）

`run_agent` 返回的 `trace` 是事件列表，每步两条：

| 键 | 含义 |
|---|---|
| `step` | 从 1 开始的步号 |
| `kind` | `model` 或 `tool` |
| `tool` | 工具名（model 事件为 `None`） |
| `arguments` | 模型给出的工具参数（model 事件为 `None`） |
| `result` | 模型消息（含 `finish_reason`）或工具结果（query 结果含 `truncated`） |
| `error` | 错误文本或 `None` |
| `latency_s` | 模型事件的客户端延迟；**工具事件为 `None`**（未测量） |
| `tokens` | 模型事件的 usage；工具事件为 `None` |

工具事件的 `latency_s` 是 `None` 而不是 0：按 `AGENTS.md`，缺值不能悄悄当成 0。`Trial.scores` 里的
`latency` 和 `cost` 由 runner 产生（D17），本模块的评分器不定义这两个名字。

## 4. 对 `eval/checks.py` 的观察

以下是在 seed-0 数据集上用脚本化客户端跑出的，只涉及检查与评分器的关系，不涉及模型。

- gold 脚本的 125 次 train+val rollout：0 项检查 `failed`，226 项 `unknown`（主要是澄清任务上的
  `time_window_coverage`，以及部分 kpi / hierarchy / no_truncation 用例）。本模块把 `unknown` 视为"未判定"，
  从不当作通过。
- 弱客户端里有一批任务**评分器判错、但没有任何检查报 `failed`**：从不调工具 74 个、一律澄清 56 个、
  只用单厂商 69 个、重复批次不去重 16 个。也就是说只靠结果级检查不能替代答案比对。
- 反方向也存在：时间窗整体后移一小时时，有 23 个任务答案恰好相同、得分 1.0，而 `time_window_coverage`
  报 `failed`（声明的窗口确实不对）。这类任务现在带 `meta.time_sensitive = False`，见 §5。

不请求改动。两层结论不一致时应由使用者决定以哪层为准，本模块的建议是都不单独当作"通过"。

## 5. 任务 `meta` 里由构建期核对产生的字段

| 字段 | 含义 | 出现条件 |
|---|---|---|
| `meta.cross_vendor` | 是否任一单厂商查询会改变答案 | 所有任务（布尔值） |
| `meta.time_sensitive` | 时间窗挪一小时是否会改变答案 | 仅带时间窗的查询任务；为 `False` 时 `tags` 里没有 `time` |

这两个字段是对 `tags` 的限定，不是新的契约。`tags` 仍然是任务唯一的标签来源。

## 6. 其他模块曾出现、现已消失的故障（仅作记录）

当天早些时候，完整测试命令曾因以下两处失败，均不在本模块路径内，本模块未改动：

- `tests/optimizer/test_rulings.py`：`cannot import name 'sha256_text' from 'rsi_harness.core.io'`；
- `rsi_harness/runner/suite.py` 的 `run_final_test`：`NameError: name 'tasks_digest' is not defined`。

最后一次运行（2026-11-28）完整测试命令为 `Ran 517 tests … OK`，两处都已由各自负责人修复。

## 7. 对 `STATUS.md` 的请求

第 36 行仍把 `workloads/telecom_nlq/` 记为"进行中"。建议的行见交付报告；`STATUS.md` 归集成者，本模块未改。
