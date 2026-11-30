# 能力状态板

更新：2026-11-30。状态的含义见 `AGENTS.md`。本机环境：macOS arm64，Python 3.12（uv 管理），
无 Docker、无 KVM。本机能做的只有单元测试；涉及真实容器、虚机、模型服务的能力靠 CI 的 x86 托管 runner 验证。

**一句话现状：全部模块的控制流在本地测试里是通的（594 个测试，全量命令见文末），端到端冒烟能在脚本化模型上走完
"演化 → 冻结 → 花掉封条 → 报告"。单元测试已在 Linux 上通过（CI 的 x86 和 arm runner），
主机探测在真实 Linux 上跑过，x86 runner 上打开过 `/dev/kvm`。2026-11-30 起 Docker provider 对真实 Docker 和真实
RSI-Infra 平台跑通过一次（用没有模型的夹具负载）。没有启动过任何虚机，没有连过模型服务；
"演化是否有效"没有任何证据。** 实测数字见 `research/notes/cloud-test-resources.md` §0。

全量命令：`cd platform && PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -t .`（2026-11-30 通过，594 个；CI 两种 runner 同时通过）。

| 能力 | 目录 | 状态 | 证据 |
|---|---|---|---|
| 内容寻址、原子/只写一次 JSON、文件锁 | `core/io.py` | 已实现，本地测试通过 | `tests/core/test_core.py` |
| 四个契约（Agent / Env / Eval / Policy）与记录类型；`load_files`；与顺序无关的任务集摘要；canary 键校验 | `core/bundles.py` `core/records.py` `core/errors.py` | 已实现，本地测试通过 | `tests/core/test_core.py` |
| 评测指标（pass@k、pass^k、一致性与答案一致性、静默错数率、token 汇总、检查汇总） | `eval/metrics.py` | 已实现，本地测试通过 | `tests/eval/test_metrics.py` |
| 配对统计（bootstrap、McNemar、compare、最小可检测效应、重复方差） | `eval/stats.py` | 已实现，本地测试通过；统计量为近似，小样本下 p 值偏乐观 | `tests/eval/test_stats.py`；功效数字是模型计算，不是测量 |
| 结果级确定性检查（问数） | `eval/checks.py` | 已实现，本地测试通过 | `tests/eval/test_checks.py`；与评分器不互覆：有 16–69 个错答不触发任何检查（见 `research/notes/telecom-nlq-workload.md` §5） |
| 变异的校验与应用（只动可演化面） | `optimizer/mutation.py` | 已实现，本地测试通过 | `tests/optimizer/test_mutation.py` |
| 谱系归档与 Pareto 选择 | `optimizer/archive.py` | 已实现，本地测试通过 | `tests/optimizer/test_archive.py` |
| 反思式提案（完整 train 轨迹反馈 + split 隔离） | `optimizer/proposer.py` `optimizer/feedback.py` | 已实现，本地测试通过 | `tests/optimizer/test_proposer.py` `test_feedback.py`；只用假模型客户端测过 |
| 代际演化循环与晋升门禁（固定门禁；policy 字段生效） | `optimizer/loop.py` | 已实现，本地测试通过 | `tests/optimizer/test_loop.py` `test_rulings.py`；只用假 rollout 测过 |
| 与 `eval.stats.compare` 的集成（连续指标、k>1、调用约定） | `optimizer/loop.py` | 已实现，本地测试通过 | `tests/optimizer/test_compare_integration.py`；真实的 `compare`，假的 rollout |
| 多重比较校正（Bonferroni，保守；未实现序贯方法） | `optimizer/loop.py` | 已实现，本地测试通过 | `tests/optimizer/test_rulings.py`；见 D28 的硬上限 |
| 失败模式课程（bandit） | `curriculum/bandit.py` | 实验候选 | `tests/curriculum/test_bandit.py` 只测机制；收益未测 |
| 恢复分级 L0–L5 与选择规则 | `sandbox/levels.py` | 已实现，本地测试通过 | `tests/sandbox/test_levels.py`；级别不支持一律 `reason="unsupported_level"` |
| Provider 接口、`Sandbox` 句柄、恢复后探针门禁（含逐探针 `timeout_s`/`workdir`） | `sandbox/provider.py` | 已实现，本地测试通过 | `tests/sandbox/test_provider.py`；只证明控制流和失败边界 |
| 错误原因词表与回收结果（每个 `SandboxError` 带 `reason`；回收后带 `detail.cleanup_verified`） | `sandbox/reasons.py` | 已实现，本地测试通过 | `tests/sandbox/test_reasons.py`，对整个包做静态检查，每条检查带变异测试 |
| 内存假 Provider（测试用） | `sandbox/fake.py` | 已实现，本地测试通过 | `tests/sandbox/test_fake.py`；restore 时间是配置值，不是测量值 |
| 并发池（沙箱槽位 / 模型槽位） | `sandbox/fleet.py` | 已实现，本地测试通过 | `tests/sandbox/test_fleet.py`；单进程，不是调度性能 |
| Docker Provider（适配 RSI-Infra v0.4.1） | `sandbox/docker.py` | 已在节点上验证 | 2026-11-30 在 x86 托管 runner（Docker 29.4.2）上对真实 RSI-Infra v0.4.1 `Platform` 跑通：生命周期、探针门禁（匹配的过、不匹配的以 `probe_failed` 拒绝且确认回收）、超时与 1 MiB 截断、两沙箱隔离、8 个并发、回收后守护进程上无残留。创建耗时中位 0.246 s（30 次循环，p90 0.258，最大 0.276）。证据：CI 任务 `node check - Docker provider`，`rsi_harness/node/docker_check.py` 的报告；`tests/sandbox/test_docker.py`。**没有**验证的：真实模型、客户依赖、arm、跨节点复用 |
| Firecracker Provider（快照/恢复） | `sandbox/firecracker.py` | 需节点验证 | `tests/sandbox/test_firecracker.py`，只对着内存假 API 测过；已知缺陷：`prepare` 在部分失败路径上不归还模板虚机（见 `research/notes/integrator-findings.md`） |
| 主机能力探测 | `sandbox/inventory.py` `sandbox/probe.py` | 需节点验证 | `tests/sandbox/test_inventory.py`、`test_probe.py`。2026-11-28 在 CI 上跑过（x86 和 arm 各一次）：KVM 有无、嵌套、Docker、架构、核数与独立的 shell 检查一致。只见过"没有"的情况，ZFS / btrfs / LVM thin 的肯定判定没见过；不报告当前用户能否打开 `/dev/kvm`（见 `integrator-findings.md` #6） |
| 无 Python 的节点探测脚本 | `scripts/probe_node.sh` | 需节点验证 | 2026-11-28 在 CI 上执行过（x86 和 arm 各一次，`sh`），退出码 0；arch、kernel、os、kvm、cpu_cores、存储快照、docker、firecracker、unknown 九项与 Python 版 `probe` 一致。仍需节点验证的是：在有 KVM 以外存储快照能力的节点上的输出 |
| L4 构建流水线 | — | 未实现 | 各 provider 的 `prepare` 拒绝或只做快照模板 |
| 运行中沙箱的内存快照 / fork（真实 provider） | — | 未实现 | 只有 fake 在 `allow_l3=True` 时提供 `fork` |
| "恢复两次并比较"的模板证明 | — | 未实现 | 模板的 `restore_verified` 恒为 `False` |
| QEMU Provider | — | 未实现 | `PROVIDERS` 里保留了名字 |
| 模型池网关（固定版本、指纹、预算、成本计量） | `model/gateway.py` | 已实现，本地测试通过 | `tests/model/test_gateway.py` |
| OpenAI 兼容 HTTP 客户端 | `model/gateway.py` `HttpChatClient` | 需节点验证 | 协议用假 urlopen 测过；从未连过真实模型服务。唯一一次对不可达端点的真实运行：正确失败（`ModelError`，退出码 3） |
| 单次 rollout 运行器（gold 隔离、三类失败区分、token 计量、`latency` / `cost` 派生、确定性检查接入） | `runner/rollout.py` `runner/workload.py` | 已实现，本地测试通过 | `tests/runner/test_runner.py` |
| 套件运行、测试集一次性封条、两个 `rollout_fn` 适配器 | `runner/suite.py` | 已实现，本地测试通过 | `tests/runner/test_runner.py` |
| 沙箱内运行负载（文件 staging、探针门禁、回收记录） | `runner/sandboxed.py` | 已在节点上验证 | 2026-11-30 在真实 Docker 上走通一次：客体镜像（`recipes/guest/Dockerfile`）里跑 `rsi_harness.node.guest_runner`，探针门禁先核对烤进镜像的数据库摘要，输出和轨迹与宿主上进程内的结果逐字段相同，沙箱确认销毁。**用的是 `BlindClient` 夹具（没有模型，固定三步），分数为 0，这是预期**；只证明文件、数据库、工具和结果回传这条链是通的。证据同上；`tests/node/test_node.py`。Firecracker 上仍未跑过 |
| 节点侧部署件（平台配置、客体 runner、Docker 节点检查、镜像配方） | `node/` `recipes/guest/` `scripts/node_docker.sh` | 已在节点上验证 | 同一次运行。`platform_config` 生成的配置被真实 `load_config` 接受；镜像构建时自检通过；检查 8 项全过，约 34 s。`guest_runner` 里的模型客户端是夹具，真实模型客户端在客体里**未实现**。Firecracker 的部署件（supervisor、vsock exec、客体 agent、rootfs、内核）**未实现** |
| 合成数据与任务生成（10 模板，构建期陷阱核对） | `workloads/telecom_nlq/{synthesize,questions}.py` | 已实现，本地测试通过 | `tests/workloads/test_synthesize.py`、`test_questions.py` |
| SQLite 只读防护 | `workloads/telecom_nlq/sqlite_ro.py` | 已实现，本地测试通过 | `tests/workloads/test_agent.py` |
| 基线 harness、agent 循环、评分器与失败标签、runner 适配器 | `workloads/telecom_nlq/{harness,agent,evaluator,workload}.py` | 已实现，本地测试通过 | `tests/workloads/`；199 个任务的脚本化客户端结果在 `research/notes/telecom-nlq-workload.md` §5 |
| 真实模型上的基线分数 | — | 需节点验证 | 尚未运行 |
| 命令行：`dataset` `smoke` `freeze` `final-test` `report` | `cli.py` | 已实现，本地测试通过 | `tests/cli/test_cli.py`（20 个）；全部用脚本化模型 |
| 命令行：`evolve`（真实模型池） | `cli.py` | 需节点验证 | 只跑过"端点不可达"这一条路径 |
| 端到端冒烟（脚本化模型 + 合成负载） | `cli.py smoke`、`scripted.py` | 已实现，本地测试通过 | `tests/cli/test_cli.py`；**只证明控制流**，其中的"提升"是写进夹具的 |
| 演化收益（基线 vs 候选 harness） | — | 实验候选 | 无实验 |
| BIRD 负载移植 | `workloads/bird/` | 未实现 | — |

## 读这份合成数据集时要先知道的一个数字

默认数据集（`dataset --seed 0`）的 val 只有 49 个任务。`eval.stats.required_tasks` 的模型计算说：要在 α=0.05 下
检出 10 个百分点的提升，约需要 393 个 val 任务；反过来，49 个任务的最小可检测效应约 28 个百分点。所以**这份默认
数据集上的任何"不显著"都不说明候选没用**，只说明 val 太小。命令行默认拒绝这种运行，要 `--allow-underpowered`，
并且把 `underpowered: true` 写进报告。这些都是模型计算，不是测量。

## 实验协议

| 实验 | 文件 | 状态 |
|---|---|---|
| E1 反馈策略 | `research/experiments/E1-feedback-policy.md` | 实验候选：协议已写，结果为空 |
| E2 搜索策略 | `research/experiments/E2-search-strategy.md` | 实验候选：协议已写，结果为空 |
| E3 方差基线 | `research/experiments/E3-variance-baseline.md` | 实验候选：协议和模型计算已写，实验未跑，没有经验数字 |
| E4 | — | 未实现 |

## 文档与核对（不适用四种状态）

- 文献卡片：`research/lit/`，38 个来源。17 个一致、6 个省略了原文条件、11 个有出入、3 个无法核实。
  勘误清单在 `research/notes/doc-corrections.md`，18 条已全部改进两份规划文档。
- 云上测试资源：`research/notes/cloud-test-resources.md`。**没有一项实际开通过。**
- 接口请求与裁决：`research/notes/*-interface-request.md`，裁决在 `DECISIONS.md`。
- 跨模块未决问题：`research/notes/integrator-findings.md`。
