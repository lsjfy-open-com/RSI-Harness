# E1 · 反馈策略：完整 train 轨迹 vs 清洗反馈

状态：**协议已写，实验未跑**（实验候选）。本文没有任何测量数字。第 5 节的表格全部是"—"。
本地用假 rollout 跑通的两个臂只证明控制流正确（两臂给提案模型的东西确实不同），不证明哪一臂更好。

- 代码：`rsi_harness/optimizer/feedback.py`（`build_feedback(trace_mode=...)`）、
  `rsi_harness/optimizer/loop.py`（`EvolutionLoop(trace_mode=...)`）
- 测试：`tests/optimizer/test_feedback.py`、`tests/optimizer/test_loop.py::test_trace_mode_selects_the_e1_arm_and_is_recorded`
- 起因：`DECISIONS.md` D04（"train 轨迹给完整的"，待验证）；v0.4.0 把反馈清洗到只剩工具名和退出码。

## 0. 设计约束（由循环的规则推出，不是测量）

下面两条是读 `rsi_harness/optimizer/loop.py` 和 `DECISIONS.md`（D20、D28）得到的后果，不是跑出来的数字。
它们决定了第 3 节的预算和目录怎么定。

- **每次运行一个归档目录。** 归档里已有终态（`accepted` / `rejected`）的候选不会再被评估（循环记
  `already_archived`），而 Bonferroni 的判定计数每次 `run` 从 0 开始。两次运行共用一个归档，
  同一个候选在两次里拿到的就不是同一份证据。所以 E1 需要 2 × 种子数 个归档目录，每个 (臂, 种子) 一个。
  跨运行的比较只用各次的循环报告，不合并归档。
- **一轮运行最多 50 次晋升判定（默认设置下）。** 第 n 次判定的阈值是 `alpha / n`，bootstrap p 不低于
  `2 / (n_resamples + 1)`（默认 2000 次重采样时约 0.001）。α = 0.05 时从第 51 次判定起没有候选能晋升；
  循环不会为此报错或停止，之后的子代照常消耗 rollout，然后以 `not_significant` 被拒。循环不放大
  `n_resamples`（D28）。到达 val 阶段的子代数最多是 `generations × population`，所以**预算要定在
  50 个判定以内**；超出的部分只买到确定的拒绝，要在结果里如实写 `summary.promotion_decisions`。
  想做更多判定，换新的 val 任务另起一轮。
- **封条与任务集摘要。** `final_test` 的 `verify_token` 只是预检，不消费封条；test 评估必须走
  `runner.run_final_test`，它在第一次 rollout 前消费封条（D27）。封条绑定候选摘要，所以每个 (臂, 种子)
  各封一次，共 2 × 种子数 个。任务集摘要用 `core.tasks_digest`，与 `EvalBundle.public_view()` 一致（D25）。
- 接上循环之前先跑 `core.check_primary_metric(policy, eval_bundle)`；循环不接收 `EvalBundle`，不重复检查（D26）。

## 1. 问题

提案模型要做诊断，就得看到失败的 rollout 长什么样。看多少？D04 的判断是"给完整的，
防泄漏靠 split 隔离和 canary，不靠削弱信号"。反方理由是：完整轨迹更长（提案更贵）、
噪声更多，可能反而让提案模型抓错重点。这是一个经验问题，本文定怎么测。

## 2. 两个臂

| 臂 | `trace_mode` | 提案模型在 `cases[*].trace[*]` 里看到的 |
|---|---|---|
| T（处理臂） | `"full"` | 每个事件原样透传：工具名、参数、返回结果、错误 |
| C（对照臂） | `"sanitized"` | 只有工具名、`timed_out` / `truncated` 标志、退出码 |

两臂**只**差 trace 事件的内容。以下两臂完全相同：任务输入（`Task.input`，不含 gold）、
模型最终输出、分数、失败优先的排序、截断上限（`max_cases=20`、`max_events_per_case=80`、
`max_field_chars=20000`）、谱系教训（历次提案的理由和结局）。

两臂都不给的东西：gold 答案、任何 `val` / `regression` / `test` 任务的内容或轨迹。
这一条不是实验设置，是 `build_feedback` 的硬约束（非 train 划分的 trial 直接抛 `EvidenceError`）。

## 3. 协议

1. **固定项**：基线 agent bundle、模型身份、环境身份、任务集摘要（`EvalBundle.public_view()` 的各 split 摘要，
   即 `core.tasks_digest`）、`OptimPolicy`
   （`trace_mode` 不属于 policy，所以两份 policy 的摘要相同）、`rng_seed`、预算。预算按第 0 节定在 50 个判定以内。
2. **配对**：同一个种子跑 T 和 C。循环里 minibatch 抽样和 rollout 种子都由 `rng_seed` 决定，
   所以同一种子下两臂拿到相同的 train minibatch 和相同的评测种子。
   提案模型自身的采样若服务端支持固定种子，也固定；不支持就记在结果表里。
3. **预算对齐**：两臂 `max_rollouts` 相同。提案模型的 token 计入 `max_tokens`
   （T 臂的提案更长，所以这是唯一会不等的地方，必须如实报 `budget_used.tokens`）。
4. **种子数**：每个臂至少 6 个种子，建议 10–12 个。6 是双侧符号检验在 α=0.05 下
   能拒绝的最少配对数（需要全部 6 个同向，2·2⁻⁶ = 0.031；这是组合事实，不是测量）。
   6 个种子里出现 1 个平局或反向就无法下结论，所以实际建议多跑。
5. **冻结**：每个 (臂, 种子) 跑完预算后取循环报告的 `winner`，冻结，然后**只跑一次** `final_test`
   （经 `runner.run_final_test`，每次运行自己的封条和归档目录，见第 0 节）。
6. **记录**：第 5 节的表，外加每次运行的报告路径和归档目录。被拒绝和失败的候选都在归档里，不删。

## 4. 终点与判定规则（跑之前定）

**主终点**：冻结赢家在 `test` 划分上的主指标（每任务 k 次的均值）。每个 (臂, 种子) 一个数，
按种子配对做双侧符号检验。

**次终点**（只描述，不单独做检验，避免多重比较）：被接受的候选数、第一次被接受时已用的 rollout 数、
赢家的 val 均值（有选择偏差：赢家就是按 val 挑的）、提案模型总 token。

**判定**：

- **支持 D04**：主终点符号检验显著且方向为 T > C。
- **反对 D04**：显著且 C > T。
- **没差别**：不显著。照写"没差别"，并给出配对差的方向计数，让读者看到是不是接近零。
- **证据不足**：val 任务数 < 100 时（E3 的 G1），循环内部的晋升判定本身不可信，
  两个臂的赢家都可能是噪声挑出来的。这时主终点的比较仍然成立（它只用 test），
  但结论要标"underpowered"，不能当成对 D04 的支持或反对。

不因为次终点好看就改判。

## 5. 结果（待填，跑完 E1 才有）

| 项 | 值 | 备注 |
|---|---|---|
| 候选 / 模型 / 环境 / 数据摘要 | — | 未跑 |
| 种子数 | — | 未跑 |
| 预算（rollout / token） | — | 未跑 |
| 归档目录数（应为 2 × 种子数，每次运行一个） | — | 未跑 |
| 每次运行的晋升判定数（`summary.promotion_decisions`，上限 50） | — | 未跑 |
| T 赢家 test 主指标（逐种子） | — | 未跑 |
| C 赢家 test 主指标（逐种子） | — | 未跑 |
| 配对差方向计数（T>C / C>T / 平） | — | 未跑 |
| 符号检验 p | — | 未跑 |
| 被接受数（T / C） | — | 未跑 |
| 提案 token（T / C） | — | 未跑 |

## 6. 保留

- 轨迹事件目前没有 schema（见 `research/notes/optimizer-interface-request.md`）。`"full"` 透传的是
  runner 写什么就是什么；runner 写得少，T 和 C 的差别就比协议描述的小。跑之前要先核对真实轨迹的字段。
- `"sanitized"` 是对 v0.4.0 白名单的**近似**，不是复现：没有逐字段对照过 v0.4.0 的代码。
- 结论依赖提案模型。换一个模型可能反过来，所以结果表必须写模型身份。
- test 划分会被用 2 × 种子数 次。每个 (臂, 种子) 内部只用一次，但跨种子是重复使用同一批 test 任务；
  跨种子的符号检验把它们当独立样本，这一点偏乐观。
- 本机（macOS，无 Docker / KVM，无模型服务）跑不了 E1。需要节点和模型服务。
