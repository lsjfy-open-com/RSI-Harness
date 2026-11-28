# 文献卡片索引

两份规划文档（`docs/rsi-harness-plan.md`、`docs/telecom-nlq-and-vm-sandbox.md`）里引用的来源，一个来源一张卡片。所有来源的访问日期都是 2026-11-28。卡片里的数字都是原作者报告的数字，我们没有复现任何一项。

状态说明：
- **一致**：文档里的数字和条件都能在原文对上。
- **一致（省略条件）**：数字对，但文档没写原文的测量条件或样本量。
- **有出入**：数字、措辞或出处和原文不一致，需要改文档。详见 `../notes/doc-corrections.md`。
- **无法核实**：读到的材料里找不到对应的说法。

共 38 张卡片：一致 17，一致（省略条件）6，有出入 11，无法核实 3，另有 1 张是文档没有直接引用、只用来核对的补充来源。

| 主题 | 标识 | URL | 读取深度 | 状态 |
|---|---|---|---|---|
| GEPA 反思式提示演化 | 2507.19457 | https://arxiv.org/abs/2507.19457 | 仅摘要 | 一致 |
| Darwin Gödel Machine | 2505.22954 | https://arxiv.org/abs/2505.22954 | 全文 | 一致（省略条件：200 题子集、约 2.2 万美元） |
| AlphaEvolve 白皮书 | whitepaper | https://storage.googleapis.com/deepmind-media/DeepMind.com/Blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/AlphaEvolve.pdf | 全文 | 一致 |
| RSI 综述（HCI） | 2609.11873 | https://arxiv.org/abs/2609.11873 | 全文 | 有出入（措辞比原文强，文档未给出处） |
| RELAI 开放权重博客 | 2026-09-02 | https://relai.ai/blog/harness-optimization-brought-open-weight-agents-to-frontier-performance-at-3-of-the-inference-cost | 全文 | 有出入（"标题"实为正文句子；省略条件） |
| RELAI-VCL 持续学习评测 | 2607.14004 | https://arxiv.org/abs/2607.14004 | 全文 | 有出入（结论措辞比论文强；省略条件） |
| hacker-fixer 循环加固 | 2606.08960 | https://arxiv.org/abs/2606.08960 | 全文 | 一致（省略条件：62%→0% 只在 KernelBench） |
| 未挣得的通过 | 2609.34262 | https://arxiv.org/abs/2609.34262 | 全文 | 一致 |
| Claw-Eval | 2604.06132 | https://arxiv.org/abs/2604.06132 | 全文 | 一致（省略条件：44% = 27 条里 12 条、5 个模型） |
| Columbia fork 内评审 | agentevalsci2026 | https://www.cs.columbia.edu/~alexxu/uploads/agentevalsci2026_terminaltask.pdf | 全文 | 一致 |
| Adaptive-GEPA | 2609.38762 | https://arxiv.org/abs/2609.38762 | 全文 | 有出入（"模型路由"是误标） |
| MoMHa 多目标 harness 优化 | 2609.30967 | https://arxiv.org/abs/2609.30967 | 全文 | 一致（省略条件：联合比两阶段只高 2.7 个百分点） |
| ActiveSaddler 课程 | 2610.00906 | https://arxiv.org/abs/2610.00906 | 全文 | 一致 |
| Harness 内的模型路由 | 2607.11399 | https://arxiv.org/abs/2607.11399 | 仅摘要 | 一致 |
| AgentENV README 与文档 | readme | https://github.com/kvcache-ai/AgentENV | 全文 | 有出入（"fork 16 个"是 v0.1.2 文档的数，当前文档上限 100；"Moonshot 开源"不准确） |
| AgentENV 开源公告 | kvcache-blog | https://kvcache.ai/blog/agentenv-open-sourced/ | 全文 | 间接（文档未引用；补 fork 延迟 122 ms） |
| BenchShield | 2609.11028 | https://arxiv.org/abs/2609.11028 | 全文 | 一致（省略条件：96% 是已覆盖的 87.5% 单元上的准确率） |
| Scale AgentEnv 博客 | blog | https://labs.scale.com/blog/introducing-agentenv | 全文 | 一致 |
| τ-bench 与 pass^k | 2406.12045 | https://arxiv.org/abs/2406.12045 | 全文 | 一致 |
| 演化安全分类 | 2609.31186 | https://arxiv.org/abs/2609.31186 | 全文 | 一致 |
| Spider 2.0 | 2411.07763 | https://arxiv.org/abs/2411.07763 | 全文 | 有出入（"噪声文档、未记录的语义"不是原文说法） |
| dbt 语义层基准 | 2026-04 | https://www.getdbt.com/blog/semantic-layer-vs-text-to-sql-2026-benchmark-update | 全文 | 一致 |
| SEKA-FT 电信 RCA 微调 | 2609.02805 | https://arxiv.org/abs/2609.02805 | 全文 | 一致 |
| CTBench | 2608.12002 | https://arxiv.org/abs/2608.12002 | 仅摘要 | 无法核实（"真实工单"） |
| FaulT-Bench | 2608.27021 | https://arxiv.org/abs/2608.27021 | 仅摘要 | 有出入（"真实工单"） |
| Columbia 探索即状态恢复 | 2510.05556 | https://arxiv.org/abs/2510.05556 | 全文 | 有出入（Podman + CRIU "最高 12 s"；"回退不可行"） |
| Firecracker NSDI'20 论文 | nsdi20 | https://www.usenix.org/conference/nsdi20/presentation/agache | 全文 | 有出入（论文里没有 28 ms，也没有快照恢复测量） |
| Firecracker 官方文档（快照、指标口径） | docs | https://github.com/firecracker-microvm/firecracker/blob/main/docs/snapshotting/snapshot-support.md | 全文 | 一致（省略条件："5 个设备"无法核实） |
| Firecracker "约 28 ms" 的出处 | practitioner-blogs | https://dev.to/adwitiya/how-i-built-sandboxes-that-boot-in-28ms-using-firecracker-snapshots-i0k | 全文 | 有出入（数字来自博客，不是论文） |
| Nix 可复现构建 | reproducible-builds | https://reproducible.nixos.org/ | 全文 | 一致 |
| Stargz Snapshotter README | readme | https://github.com/containerd/stargz-snapshotter | 全文 | 一致 |
| Nydus README | readme | https://github.com/dragonflyoss/nydus | 全文 | 一致 |
| SOCI Snapshotter README | readme | https://github.com/awslabs/soci-snapshotter | 全文 | 有出入（SOCI 不要求转换镜像格式） |
| EnvBench | 2503.14443 | https://arxiv.org/abs/2503.14443 | 仅摘要 | 一致 |
| Multi-Docker-Eval | 2512.06915 | https://arxiv.org/abs/2512.06915 | 仅摘要 | 一致 |
| EnvAgent | 2611.23258 | https://arxiv.org/abs/2611.23258 | 仅摘要 | 一致 |
| Cloud Hypervisor README | readme | https://github.com/cloud-hypervisor/cloud-hypervisor | 全文 | 无法核实（"启动慢几十毫秒"、"嵌套 KVM"） |
| microVM 隔离综述博客 | 2026-03-27 | https://emirb.github.io/blog/microvm-2026/ | 全文 | 无法核实（"慢几十毫秒"、"5 个设备"只有这一个来源） |

## 按状态汇总

- 一致（17）：2507.19457、AlphaEvolve、2609.34262、Columbia fork 内评审、2610.00906、2607.11399、Scale AgentEnv、2406.12045、2609.31186、dbt、2609.02805、Nix、Stargz、Nydus、2503.14443、2512.06915、2611.23258。
- 一致（省略条件）（6）：2505.22954、2606.08960、2604.06132、2609.30967、2609.11028、Firecracker 官方文档。
- 有出入（11）：2609.11873、RELAI 博客、2607.14004、2609.38762、AgentENV README 与文档、2411.07763、2608.27021、2510.05556、Firecracker NSDI'20、Firecracker 28 ms 博客、SOCI。
- 无法核实（3）：CTBench、Cloud Hypervisor README、microVM 博客。
- 补充来源（1）：AgentENV 开源公告。文档没有直接引用它，它用来核对 C6 的数字。

每张卡片的文件名是 `<主题>-<标识>.md`，例如 `gepa-2507.19457.md`、`firecracker-nsdi20.md`。
