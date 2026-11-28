# 接口请求：optimizer / curriculum 模块对 `core/` 及相邻模块的需求

提出者：optimizer 与 curriculum 模块负责人。日期：2026-11-28。
**状态（2026-11-28 更新）：第 1–5、7、9 条和第 10–14 条都已由集成者裁决，optimizer 已按裁决落实并有测试。**
第 6、8 条在 `DECISIONS.md` 里没有对应条目，仍然开放。本文保留原始请求作为记录，
每节末尾的"裁决"是现行约定；"现状 / 当前绕法"描述的是裁决之前的情况，不再代表代码现状。

| 条目 | 请求 | 裁决 | optimizer 侧落实 |
|---|---|---|---|
| 1 | `AgentBundle.files` 内容 / `root` 含义 | D19：`root` 是文件系统路径；内容只能经 `core.load_files()` 读，逐文件核对 sha256 | 循环用 `load_files`；`test_rulings.py::test_baseline_is_read_through_load_files` |
| 2 | `OptimPolicy.gates` 无语义 | D18：字段删除；写 `gates` 即 `ContractError` | 循环不读 gates；门禁写进 docstring |
| 3 | 主指标 / minibatch / 方向 | D18：三个值成为带校验的正式字段 `primary_metric` / `train_minibatch` / `lower_is_better`；留在 `meta` 里即 `ContractError` | 循环只读字段；`test_the_settings_in_effect_come_from_the_policy_fields` |
| 4 | `cost` / `latency` 由谁产生 | D17：只由 runner 产生（`latency` = 墙钟秒，`cost` = token × 单价） | 循环不派生，只用 `scores` 里有的 |
| 5 | 数据摘要 | D14：保持约定 `trial.meta["dataset_digest"]`，runner 对每个 trial 写 | 循环在每次对比（含 train 筛）核对 |
| 6 | `compare` 的调用约定 | 无裁决条目；读 eval 代码可答，见该节 | 不变 |
| 7 | `frozen_token` 未被验证 | D27：`verify_token` 只是预检、永不消费封条；test 评估必须走 `run_final_test`；runner 提供 `seal_verifier()` | `final_test(verify_token=)` + docstring；`test_final_test_verifies_the_token_before_anything_runs` |
| 8 | canary 键名、轨迹事件 schema | 无裁决条目，开放 | 不变 |
| 9 | `Trial.tokens["total_tokens"]` | D16：键名固定 `prompt_tokens` / `completion_tokens` / `total_tokens` | `test_token_budget_is_charged_from_the_openai_usage_keys` |
| 10 | 只靠 `verify_token` 可以重复使用封条 | D27：同上；预检不消费，`run_final_test` 在第一次 rollout 前消费 | 见第 10 节 |
| 11 | test 任务集摘要依赖顺序 | D25：`core.tasks_digest` 与顺序无关，封条和 `EvalBundle.public_view` 共用 | `final_test` 改用 `tasks_digest`；见第 11 节 |
| 12 | `lower_is_better` 是否与缺省合并 | D26：完整替换，不合并（有意如此） | docstring 写明 |
| 13 | 主指标与 `EvalBundle` 不一致无人查 | D26：`core.check_primary_metric` 不一致即 `ContractError` | docstring 写明由调用方先查 |
| 14 | bootstrap p 下限与 Bonferroni 冲突 | D28：接受硬上限；循环不放大 `n_resamples`；换新 val 另起一轮 | docstring 保留，无代码改动 |

相关的已有请求：`eval-interface-request.md` 第 1 条（`Trial` 缺数据摘要）。本模块依赖同一条约定，
见下面第 5 条。

## 1. `AgentBundle.files` 只有摘要，没有内容；`root` 的含义没有定义

**现状**：`AgentBundle.files` 是 `{path: sha256}`。循环要读基线文件内容才能
（a）构造提案模型可改的文件视图，（b）把变更应用到父代上，（c）做 canary 检查。
`AgentBundle.root` 是一个字符串，docstring 没说它是文件系统路径还是标识符。

**需要什么**：二选一，由集成者定：
- (a) 明确 `root` 是相对于某个已知基准（仓库根？运行目录？）的路径，循环可以从中读文件；或
- (b) 提供一个官方的"按 bundle 物化文件"入口（core 或 runner），循环调用它，不自己读盘。

**为什么**：现在循环在 `root/path` 下读文件，读不到就抛 `ContractError`。如果 `root` 不是路径，
每个调用方都得自己传 `files=`，容易传错，而且"文件和 bundle 对不上"只能在启动时发现。

**当前绕法**：`EvolutionLoop(files=...)` 直接给内容；不给就读 `bundle.root/path`。两条路都会逐文件
核对 sha256，不一致就拒绝。候选的 digest 是 `digest(bundle.files)`，与内容来源无关。

**代价**：(a) 只是文档；(b) 一个函数。

**裁决（2026-11-28，D19）**：两者都采纳。`root` 是文件系统路径（绝对，或相对 `load_files` 的 `base_dir`）；
内容只能通过 `core.load_files()` 读取，它逐文件核对 sha256，缺失或不符即 `ContractError`。
循环自己读盘的那条路已删除。

## 2. `OptimPolicy.gates` 被序列化，但没有人定义它的语义

**现状**：`OptimPolicy` 有 `gates: tuple[str, ...]`，`to_dict` 会写出去。循环**不读**它。
循环执行的是一组固定门禁：train 筛、val 显著性与最小效应、`regression_slack` 回归检查、canary 检查。

**需要什么**：定义 `gates` 允许取哪些值、每个值对应什么检查；或者从契约里删掉这个字段。
如果保留，建议把循环的固定门禁命名（例如 `"train_screen"`、`"val_significance"`、`"no_regression"`、`"canary"`），
并让循环在遇到不认识的名字时**拒绝**，而不是忽略。

**为什么**：一个写进 policy 摘要、却不影响行为的字段，会让人以为"策略里写了就会执行"。
现在 policy 里写 `gates=["whatever"]` 不会有任何效果，也没有警告。这是我认为最该先裁的一条。

**当前绕法**：循环忽略 `gates`，模块 docstring 里写明实际门禁。

**代价**：定语义；若改为"拒绝未知名字"，旧 policy 里已有的名字需要全部登记。

**裁决（2026-11-28，D18）**：删除。门禁集合由硬规则固定，不可配置；`OptimPolicy.from_dict` 遇到 `gates` 即 `ContractError`。

## 3. `OptimPolicy` 没有主指标、minibatch 大小、方向这几个字段

**现状**：`OptimPolicy` 有 `objectives`、`min_effect`、`regression_slack`、`population`、`trials`，
没有"哪个是主指标"、"train minibatch 多大"、"哪个指标越小越好"。`EvalBundle` 倒是有 `primary_metric`，
但循环的入口是任务列表，不是 `EvalBundle`。

**需要什么**：把下面三个约定提升为契约字段，或明确认可放在 `meta` 里：
- `meta["primary_metric"]`（缺省：`"score"`，否则 `objectives[0]`）；
- `meta["train_minibatch"]`（缺省 8）；
- `meta["lower_is_better"]`：指标名列表（内置越小越好的有 `silent_error`、`cost`、`latency`）。

**为什么**：这三个值决定谁能晋升，却放在一个自由形式的 dict 里，拼错键名不会报错，只会静默用缺省值。

**当前绕法**：循环读 `policy.meta`，类型不对就抛 `ContractError`；实际生效的值写进报告的 `policy` 段。

**代价**：三个带缺省值的字段，不破坏兼容。

**裁决（2026-11-28，D18）**：三个都提升为带校验的正式字段；写在 `meta` 里即 `ContractError`。
`primary_metric` 缺省 `"score"`（不是 `objectives[0]`），`lower_is_better` 的缺省是
`core.LOWER_IS_BETTER = ("silent_error", "cost", "latency")`。是否与缺省合并见第 12 条。

## 4. 目标名必须等于 `Trial.scores` 的键；`cost` / `latency` 由谁产生没有规定

**现状**：`policy.objectives` 和 `regression_slack` 的键被循环当成 `Trial.scores` 的键。
`Trial` 已经有 `tokens` 和 `wall_s`，但它们不在 `scores` 里。

**需要什么**：定一条规则：`cost` 和 `latency` 是由 scorer 写进 `scores`，还是由 runner / 循环从
`tokens` 和 `wall_s` 派生。如果派生，公式（单价、单位）放哪里。

**为什么**：E2 的第二目标是 `cost`。scorer 不给的话，目标向量不完整，候选进不了 Pareto 前沿，
多目标就名存实亡（循环会退回用基线当父代，并在报告里留 note）。两处各派生一次还会得到两个不同的 `cost`。

**当前绕法**：循环不派生任何指标，只用 `scores` 里有的。

**代价**：一条规则；若派生，runner 多几行。

**裁决（2026-11-28，D17）**：`latency` 和 `cost` 只由 runner 产生：`latency` = rollout 墙钟秒数，
`cost` = token 用量 × 声明的单价（没配单价就没有这个分）；scorer 定义这两个名字直接报错。
循环维持"不派生"。

## 5. 数据摘要只在 `Trial.meta["dataset_digest"]` 里，是约定不是契约

**现状**：同 `eval-interface-request.md` 第 1 条。循环自己只核对模型身份和环境身份
（对每次 rollout 的 `trial.model` / `trial.env` 取摘要，整次运行必须一致）。数据摘要一致性目前由
`compare` 负责，循环没有重复检查。

**需要什么**：采纳 eval 的请求（`Trial.data_digest`）。采纳后循环会一并核对，这样不经过 `compare` 的
train 筛也能受益（train 筛现在是循环自己算均值，不调用 `compare`）。

**当前绕法**：依赖 `compare`。循环报告里记录了三个任务集各自的摘要（`dataset` 段）。

**代价**：见 eval 的请求。

**裁决（2026-11-28，D14）**：暂不加 `Trial` 字段，保持约定；runner 对它产出的每个 trial 写
`meta["dataset_digest"]`（按 split 取任务集摘要）。摘要的算法见第 11 条。
循环已在每次对比（含 train 筛）上执行"有一条带就必须全部相同"，见
`test_a_comparison_whose_trials_disagree_on_the_dataset_digest_is_refused`。

## 6. `compare` 的调用约定（给 eval 模块确认，不是改 core）

循环这样调用：`compare_fn(trials_a, trials_b, metric, alpha=..., n_resamples=2000, seed=..., k=...)`，
并读取返回值里的 `significant`、`paired_complete`、`delta`。证据问题时期待抛 `EvidenceError`。

2026-11-28 手工用 `rsi_harness.eval.stats.compare` 跑过一次循环（假 rollout，40 train / 60 val）：
签名和返回键都对得上，+0.30 的候选被接受，p ≈ 0.001。**这是一次手工核对，不在测试套件里**，
因为 eval 模块仍在开发；套件里的 `compare` 一直是假的。

需要确认的两点：
- 主指标是连续值（不是 0/1）时 `compare` 是否支持。循环只对主指标调用 `compare`，
  `regression_slack` 里的指标由循环自己比均值。
- `k > 1` 时 `delta` 的含义（每任务均值之差？通过率之差？）。循环把 `delta` 当成"越大越好"的增益，
  越小越好的指标会取反。

**状态：没有裁决条目，不是对 `core` 的请求。** 读 `rsi_harness/eval/stats.py` 的 `compare` docstring
（2026-11-28）可以回答这两点：它按"每任务均值"做配对比较，`delta = b − a` 的任务均值，所以连续值可用，
`k > 1` 时是每任务 k 次均值之差再对任务取平均。这是读代码得到的，不是 eval 负责人的确认；
`tests/optimizer/test_compare_integration.py` 现在用真的 `compare` 跑循环。上面那段"手工核对"的描述已过时。

## 7. `frozen_token` 只被要求非空，没有被验证

**现状**：`EvolutionLoop.final_test(candidate, tasks, frozen_token)` 是唯一接受 `test` 划分的入口。
它要求 token 是非空字符串，并且不落盘。但它**不验证** token 是否有效。
`runner.suite.TestSeal.verify(token, candidate_digest, eval_digest, model, env)` 能验证，
但循环手里没有 `eval_digest`（入口是任务列表），调用前也不知道 `model` / `env`。

**需要什么**：定一个顺序：调用方先 `TestSeal.verify`，再调 `final_test`；或者给循环一个可选的
`verify_token=` 回调。建议后者，并把"调用方必须验证"写进 docstring。

**当前绕法**：docstring 写明 token 只被要求非空。`tests/runner/test_runner.py` 覆盖 `TestSeal` 本身。

**代价**：一个可选参数。

**裁决（2026-11-28，D27；摘要算法见 D25）**：采纳 `verify_token=`，但它**只是预检，永不消费封条**。
test 评估必须走 `runner.run_final_test`，它在第一次 rollout 之前再校验一次并消费。
runner 提供 `seal_verifier(seal, model, env)` 作为现成的回调。循环侧的落实和仍需调用方负责的部分见第 10、11 节。

## 8. 两条自由形式的约定：canary 和轨迹事件

**canary**：循环从两处收 canary：显式的 `canaries=`，以及 val / regression 任务的
`task.meta["canary"]`（字符串）或 `task.meta["canaries"]`（列表）。候选文件里出现任何一个就拒绝晋升，
基线里出现就拒绝启动。请求把这两个键名定成约定，或者给 `Task` 加字段。

**轨迹事件**：`build_feedback` 读取事件的 `tool`（或 `name`）、`arguments`、`result`、`error`，
sanitized 模式下还读 `timed_out`、`truncated`、`returncode`（或 `exit_code`）。事件目前没有 schema，
runner 写什么就透传什么。请求 runner 定一个最小 schema 并写进 docstring。这直接影响 E1：
runner 写的字段少，两个臂的差别就小。

**代价**：canary 是文档或一个字段；轨迹 schema 归 runner。

**状态：开放。** `DECISIONS.md`（到 D28）没有针对这两点的条目。循环行为不变。

## 9. `Trial.tokens["total_tokens"]`

循环把 `trial.tokens["total_tokens"]`（整数）当作该次 rollout 的 token 用量，计入 `max_tokens`；
不是整数就计为"未测量"并计数，不按 0 算。请 runner / 模型网关确认这个键名。提案模型的用量
取自 `proposer.last_usage["total_tokens"]`，同样计入。

**裁决（2026-11-28，D16）**：确认。键名固定为 `prompt_tokens` / `completion_tokens` / `total_tokens`，与模型网关、提案器一致；缺值仍是 `None`。

## 10. 只靠 `verify_token` 回调，同一个封条可以被重复使用

**现状（第 7 条裁决之后）**：`final_test(verify_token=...)` 在任何 rollout 之前调用回调，回调抛异常就什么都不跑。
但回调只校验，不记账：同一个 token 可以再调一次 `final_test`，test 划分就被查询了第二次，
正是 D09 要防的多重比较泄漏。

**需要什么**：定清楚谁负责"只能用一次"。

**裁决（2026-11-28，D27）**：`verify_token` 只是预检，永不消费封条。test 评估必须走
`runner.run_final_test`，它在第一次 rollout 前校验并消费封条。

**optimizer 侧落实**：`final_test` 的 docstring 和模块 docstring 写明这条。
`test_the_runner_seal_verifier_accepts_the_loop_digest_and_leaves_the_seal_unspent` 用真的
`TestSeal` + `seal_verifier` 证明：预检通过后封条仍未消费（`seal.used(token)` 为假），仍可 `verify`。

**仍由调用方负责的一点**：`final_test` 通过注入的 `rollout_fn` 发起 rollout，而 `rollout_fn` 的签名
`(candidate_view, tasks, k, seed)` 里没有 token。循环无法检查 `rollout_fn` 是否真的走了 `run_final_test`。
调用方要把 test 划分的 `rollout_fn` 接成一个闭包了 token 的适配器：
`lambda view, tasks, k, seed: run_final_test(candidate(view), tasks, workload, ctx, seal, token, k=k, seed=seed)`。
见下面第 15 条。

## 11. test 任务集的摘要依赖顺序

**现状**：循环在 `final_test` 里算 `eval_digest = digest([task.to_dict() for task in tasks])`，依赖任务顺序。
封条和 `EvalBundle.public_view()` 报告的是另一个值。一个按封条写的 `verify_token` 回调因此永远对不上，
或者更糟：调用方为了让它对上，用循环的算法去封条，于是封条和 `public_view` 说的不是一回事。

**需要什么**：一个官方的、与顺序无关的任务集摘要，封条、`public_view` 和循环共用。

**裁决（2026-11-28，D25）**：`core.tasks_digest(tasks)` 与顺序无关（重复任务计数）；封条和
`EvalBundle.public_view` 共用它。

**optimizer 侧落实**：
- `final_test` 用 `core.tasks_digest(prepared)` 计算 `eval_digest`，不再为这个目的用 `digest`；
  docstring 写明它是 `public_view()["splits"]["test"]["digest"]`，调用方封的就是这个值。
- 顺带：循环报告的 `dataset` 段原来记 `digest([task.identity ...])`，同样依赖顺序，且与 `public_view` 不可比。
  现改为 `tasks_digest`，键名不变（`train_tasks` / `val_tasks` / `regression_tasks`）。**旧报告的 `dataset` 值与新报告不可比。**
- 测试：`test_final_test_hands_an_order_independent_digest_to_the_seal_precheck`（同一批 test 任务三种顺序，
  预检拿到的摘要都等于 `public_view` 的值；换一个任务则被拒绝、不跑任何 rollout）、
  `test_the_report_records_task_set_digests_the_way_the_eval_bundle_does`。
  `test_final_test_verifies_the_token_before_anything_runs` 原先断言顺序相关的值，已改。

## 12. `lower_is_better` 是替换还是合并

**现状（D18 之后）**：policy 的 `lower_is_better` 直接成为循环的方向表。一个只写了 `["cost"]` 的 policy，
`silent_error` 和 `latency` 就回到"越大越好"，与缺省列表不同，而且没有任何提示。

**需要什么**：明确这是有意的，还是应该与缺省合并。

**裁决（2026-11-28，D26）**：完整替换，不与缺省合并。有意如此。

**optimizer 侧落实**：模块 docstring 写明"REPLACES, does not merge"；报告的 `policy.lower_is_better` 记实际生效的列表。无代码改动。

## 13. 主指标与 `EvalBundle` 不一致时没有人查

**现状（D18 之后）**：`OptimPolicy.primary_metric` 和 `EvalBundle.primary_metric` 各说各的。
循环的入口是任务列表，不看 `EvalBundle`，所以 policy 说 `score`、bundle 说 `cost` 时循环照跑，
晋升按 policy 的指标判，而报告 bundle 的人以为按 bundle 的指标判。

**需要什么**：一处强制两者一致。

**裁决（2026-11-28，D26）**：`core.check_primary_metric(policy, eval_bundle)`，不一致即 `ContractError`。

**optimizer 侧落实**：循环不接收 `EvalBundle`，行为不变；模块 docstring 写明调用方在接上循环之前必须先跑
`check_primary_metric`，循环不重复检查。

## 14. bootstrap p 值下限与 Bonferroni 冲突

**现状（D20 之后）**：第 n 次晋升判定的阈值是 `alpha / n`。bootstrap p 不低于 `2 / (n_resamples + 1)`
（默认 2000 次重采样时约 0.001）。α = 0.05 时，第 51 次判定起 `alpha / n` 低于这个下限，
任何候选都不可能显著，而且循环不会因此报错或停止：之后的每个子代照常消耗 val rollout，
然后以 `not_significant` 被拒。

**需要什么**：要么接受这个上限并写明，要么让循环随 `n` 放大 `n_resamples`。

**裁决（2026-11-28，D28）**：接受。循环不自动放大 `n_resamples`。解法是在新的 val 任务上另起一轮，
而不是在同一份 val 上无限次判定。

**optimizer 侧落实**：模块 docstring 保留原有的下限说明。无代码改动。
"另起一轮"意味着新的归档目录和重新从 0 计数的判定次数，见 E1、E2 里的设计约束。

## 15. test 划分的 `rollout_fn` 适配器（新提出，开放，不阻塞）

**现状**：D27 要求 test 评估走 `run_final_test(candidate, tasks, workload, ctx, seal, frozen_token, k, seed, ...)`，
而循环只认识 `rollout_fn(candidate_view, tasks, k, seed)`。把两者接起来的是一个闭包了 token 的适配器，
每个调用方各写一遍，写错了循环查不出来（见第 10 节）。

**需要什么**：runner 提供一个官方的适配器，例如
`runner.final_test_rollout(seal, frozen_token, workload, ctx, max_workers=1) -> rollout_fn`，
docstring 写明它只能用在 `final_test` 上。不需要改 `core`。

**当前做法**：`final_test` 的 docstring 写明调用方的责任。循环侧可以加一个可选的 `final_rollout_fn=`
参数（未实现，等裁决）。

**代价**：runner 一个函数。

## 不属于接口、但相邻模块应该知道的行为

- 循环的 `rollout_fn` 约定是 `rollout_fn({"digest", "files"}, tasks, k, seed) -> list[Trial]`，
  必须对每个任务恰好返回 k 条，且 `trial.candidate` 等于传入的 digest。任何 `infra_failed` 都让整批证据作废
  （该候选标 `failed`，下次可重试）。runner 的 `rollout` 若签名不同，需要一个适配器。
- `failed` 状态可以重试（`failed -> accepted | rejected | failed`），`rejected` 是终态。
  这与本模块早先版本不同（当时 `failed` 也是终态）。改的原因：`failed` 的含义是"评估没能完成"
  （基础设施失败、证据不一致），对候选本身没有下结论；若它是终态，一次沙箱抖动就会永久丢掉一个好变更，
  因为再次提出同一个候选会被当作"已归档"跳过。有测试覆盖重试路径。
- **每次运行一个归档目录。** 归档里已有终态（`accepted` / `rejected`）的候选不会再被评估
  （`already_archived`），而 Bonferroni 的判定计数每次 `run` 从 0 开始。两次运行共用一个归档，
  同一个候选在两次里得到的就不是同一份证据。E1 / E2 的每个 (臂, 种子) 都必须用自己的归档。
