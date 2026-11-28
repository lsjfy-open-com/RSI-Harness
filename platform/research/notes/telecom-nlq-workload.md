# 电信运维问数合成 workload：设计、难度结构与证据边界

提出者：`workloads/telecom_nlq/` 模块负责人。日期：2026-11-28。

**一句话**：合成数据 + 10 个问题模板 + 基线 harness + agent 循环 + 评分器 + runner 适配器，全部在
`platform/rsi_harness/workloads/telecom_nlq/`，只依赖标准库和 SQLite。**所有数字都来自脚本化
（scripted）模型客户端，只证明控制流，不证明任何真实模型的效果，也不证明演化有效。**

## 1. 组成

| 文件 | 作用 |
|---|---|
| `synthesize.py` | `generate(out_dir, seed=0, …)` 生成 `telecom.sqlite`，按 seed 确定 |
| `questions.py` | 10 个问题模板、`build_tasks(db_path, seed=0)`、划分、构建期陷阱校验 |
| `sqlite_ro.py` | 只读连接（authorizer + 进度超时 + 行数上限）；**计划外的额外模块**，见 §7 |
| `harness.py` + `baseline/` | harness 文件的加载、校验、摘要；基线 harness |
| `agent.py` | `run_agent(task_input, db_path, harness, chat, …) -> (trace, output)` |
| `evaluator.py` | `evaluate(task, output, db_path)`、`failure_tags(task, output, trace)` |
| `workload.py` | `TelecomNlqWorkload`（runner 适配器）、`build_dataset`、`write_examples` |
| `tests/workloads/` | 59 个 unittest |
| `examples/telecom_nlq/` | 5 个 JSON 样例（不含数据库，只展示 train 任务） |
| `data/generated/telecom-seed0/` | seed-0 数据集（已 gitignore） |

## 2. 数据与任务

- 一个 SQLite 文件。公开表 `cm_province → cm_city → cm_site → cm_ne → cm_board → cm_cell`、`alarm`、
  `kpi_a`、`kpi_b`、`ticket`；隐藏表 `faults`、`x_alarm_codes`、`x_meta` 由只读连接的 authorizer 拒绝。
- 两家厂商（vendorA / vendorB）：同一含义的告警码不同，KPI 计数器在不同表、不同列前缀。
- 15 分钟粒度 KPI；注入故障（incident）和数据质量缺陷（重复批次、迟到批次）。
- 时间窗左闭右开；比率类 KPI 先分别求和再相除。这两条口径写进了基线 harness。

### seed-0 数据集（默认参数，`build_dataset("data/generated/telecom-seed0")`）

| 项 | 值 |
|---|---|
| 数据库 sha256 | `402fa23b1768d9b7a4ba5f782e34da29ecd3f2433f099106d08fcab9d34a1402`（5,255,168 字节） |
| 行数 | alarm 2,079；kpi_a 24,203；kpi_b 24,199；ticket 885；faults 301；cm_cell 72；x_alarm_codes 16 |
| 数据范围 | 2026-10-01 00:00:00 至 2026-10-08 00:00:00（7 天），库内没有范围外的行 |
| 任务数 | 199：train 76，val 49，test 50，regression 24 |
| 划分的时间段 | train ≤ 10-04，val 10-04 至 10-06，test 10-06 至 10-08，regression 取全程 |
| 簇 / 不重复问题 | 161 个簇；199 个问题互不重复；簇不跨划分 |
| 基线 harness 摘要 | `fda4ac5e875f17f60d5e71e2e05434963e870efedfa9739bfda896feac1211c5` |

10 个模板在每个划分里都出现（`site_alarm_table` 在 test 里只有 1 个）。对 seed 0–7 的默认参数各生成
一次，结论相同；2 天的库没有 val / test 时段，属构造使然。

## 3. 难度结构：哪些陷阱是验证过的

难度标签是领域分析给出的**假设**，不是经过验证的类别。只有下面三类在构建时用"看似合理但错误的查询"
核对过，核对不过就不打标签：

| 标签 | 构建期核对 | seed-0 结果 |
|---|---|---|
| `data_quality` | 朴素查询（不去重 / 不看 `load_time`）答案必须不同，否则任务不保留 | 20 个任务，全部通过 |
| `meta.cross_vendor` | 任一单厂商版本的 gold 答案必须不同 | 112 个多厂商 gold 中 76 个成立 |
| `time`、`meta.time_sensitive` | 时间窗前移或后移一小时，评分器必须判错 | 116 个带窗任务中 89 个成立，27 个去掉 `time` 标签 |

`terminology`、`kpi_formula`、`scope` 三个标签**没有**做过这种核对。`hierarchy` 只在
`site_alarm_table` 上核对过（必须存在零告警站点，内连接会丢掉这一行）。

另外两条构建期规则：答案为 0、1、2 的计数任务不保留（`MIN_COUNT = 3`），因为常数答案也能蒙对；
gold 里任一数值超出声明范围的候选不保留。

27 个对时间不敏感的任务里，16 个是 `incident_worst_cell`（窗口挪一小时，最差小区不变），其余主要是
24 小时窗的 top-N 和少量告警计数。这些任务仍然有效，只是不该被算作"考察时间窗"的证据。

## 4. 评分

`evaluate` 返回 `score / ex_match / clarification_ok / silent_error / abstained`。答案比对按类型：
count / rate 比数值（相对容差 1e-6，也接受数字字符串），topn 比有序的 id 列表，series / table 比行。
澄清任务只接受澄清；在查询任务上澄清记为 `abstained`、得 0 分；自信地答错记 `silent_error = 1`。

## 5. 脚本化客户端的结果（只是控制流证据）

以下客户端都按固定脚本回复，不涉及任何模型。每个客户端跑全部 199 个任务，经真实 runner
（`run_trial`）。

| 客户端 | 得分合计 / 199 | 说明 |
|---|---|---|
| gold 脚本（看 schema、跑 gold SQL、提交） | 199 | train+val 125 次与 test 50 次（`run_final_test` + `TestSeal`）全部 1.0，0 项检查失败；regression k=2 串行与 4 进程结果一致（仅计时字段不同） |
| 从不调用工具 | 0 | `no_tool_call` 199 次 |
| 恒答 "1 条" 并提交 | 0 | `silent_error` 199 次（提高 `MIN_COUNT` 之前曾蒙对 8 个） |
| 一律澄清 | 18 | 恰好是 18 个澄清任务；其余 181 个 `over_abstention` |
| 查隐藏表 `faults` | 0 | `guard_violation` 181 次，到步数上限 |
| `SELECT TOP 5`（方言） | 0 | `dialect` + `no_submit` |
| 只查不提交 | 0 | `max_steps_exceeded` 199 次 |
| 只用 vendorA 的表 | 130 | 69 个答错，全部打 `terminology` |
| 站点表用内连接 | 190 | 9 个答错，全部打 `hierarchy` |
| 时间窗整体后移一小时 | 77 | 122 个答错并打 `time`；其余 54 个是澄清和固定窗任务（走 gold），23 个是 §3 所说的时间不敏感任务 |
| 重复批次不去重 | 183 | 16 个答错，全部打 `data_quality` |
| 城市过滤条件删掉 | 165 | 34 个答错，全部打 `scope` |

这些数字说明：评分器和标签对对应的错误行为有区分度，并且 `guard_violation`、`dialect`、`no_submit`、
`over_abstention` 这些失败边界按预期触发。它们**不**说明真实模型会犯或不犯这些错。

`eval.checks` 与评分器是互补的两层：弱客户端里"答错但没有任何检查报 failed"的任务，从不调工具的
有 74 个、一律澄清 56 个、单厂商 69 个、不去重 16 个，这些只靠评分器拦住。反过来，时间窗后移的
客户端有 23 个任务得分 1.0 而 `time_window_coverage` 报 failed（答案恰好相同）。两层结论不一致时
不应把任何一层单独当作"通过"。

## 6. 合成数据的局限（如实说明）

- 数据建模的是**难度结构**（厂商命名空间、层级、时间语义、数据质量缺陷、注入故障），不是真实话务。
  在它上面的分数不能换算成客户现场的收益。
- 簇只是"意图"的代理；3 个城市、12 个站点的层级很浅。
- 告警数量级由常数 `CELL_ALARMS_PER_DAY = (12, 0.3)` 决定，选它是为了让城市级计数通常不小于 10、
  top-N 的候选多于 N；这是为了让答案有区分度，不是对标现网告警密度。
- 噪声大时计数任务对窗口不敏感（§3），`site_alarm_table` 需要 1–4 小时的短窗口才能找到零告警站点。

## 7. 开发中发现并修掉的生成器缺陷

- 循环变量遮蔽，导致 `x_meta.start` 写错（已修，现为 `2026-10-01`）。
- 告警时间偏移把秒当成了分钟加（`rng.choice((0, 300, 600, 900))`），背景告警最晚可落到次日下午；
  最后一天的注入故障告警和工单也会越过 `data_end`。库里有 78 条告警、32 张工单落在声明范围之外，
  且出现"清除时间早于开始时间"。**此前构建的 seed-0 数据集都受影响**，已重新生成；新增测试
  `test_everything_lies_inside_the_declared_range`。
- `sqlite_ro.py` 是任务清单之外的额外模块：只读连接的逻辑与 harness 加载无关，放在 `harness.py` 会让
  两个职责混在一起。请集成者确认是否保留为独立文件。

## 8. 没做的事

- 没有在真实模型、Linux、Docker 上跑过。`run` 通过注入接收模型客户端，自身不做沙箱隔离（只有只读连接）。
- 没有验证演化收益：没有任何基线与候选 harness 的对比实验。
- `terminology`、`kpi_formula`、`scope` 标签未做构建期核对。
