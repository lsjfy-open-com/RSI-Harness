# CTBench：电信网络排障 agent 基准 — arXiv 2608.12002

## 来源
- URL：https://arxiv.org/abs/2608.12002
- 访问日期：2026-11-28
- 读取深度：仅摘要
- 题名：CTBench: Evaluating Troubleshooting Capabilities of AI Agents in Realistic Telecom Network Operations。作者 Xingyu Yan, Tingting Dai, Antonio De Domenico, Mohamed Sana 等，单位我没有核对。

## 原文报告了什么
- 公开基准，评两类排障能力：根因分析（RCA）和路径恢复（path restoration）。
- 由领域专家构建，带"rich metadata"和"golden evidence trajectories"；指标同时看最终准确率和诊断推理过程。
- 发现：现有 agent 擅长识别路径端点，在 RCA 上严重不足；即使答对，也经常没有收集到运维实践要求的诊断证据；增加算力不保证诊断更好。
- 摘要没有给任务数量和具体准确率。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> 电信 agent 基准：CTBench（2608.12002）、FaulT-Bench（2608.27021） | 在仿真网络上用真实工单评排查类 agent；FaulT-Bench 强调工单本身不可靠 | 电信方向公开基准集中在**根因排查**，做**问数**的公开基准我没有找到 | 排查（RCA）和问数是两类任务，但共享数据、口径和拓扑

## 是否一致
- "排查类 agent 基准"：一致。
- "在仿真网络上"：**摘要无法核实**。CTBench 摘要没有说仿真网络；FaulT-Bench 摘要明确写了 Kathará 仿真。
- "用真实工单"：**摘要无法核实**。CTBench 摘要没有提工单；FaulT-Bench 提的是"troubleshooting scenarios"和"unreliable user tickets"，没有说工单来自真实生产。
- "做问数的公开基准没有找到"：这是文档作者自己的检索结论。我做了一次网络检索，只找到阿尔托大学一篇学位论文（Aalto Doc，2025-07-30），用 10 道手工题在电信数据上比较 NL2SQL agent 架构，不是公开基准。和文档的说法不冲突。

## 我们如何解读
"电信公开基准集中在排障"这个判断成立。两个修饰语建议改保守：写成"用排障场景和（不可靠的）用户工单评排查类 agent"。"没有找到问数基准"应标明检索时间和检索方式，因为这是 §1.6 建议自建仿真环境的理由之一。

## 保留意见
- 只读了摘要，没有核对任务规模、模型、指标定义。
- "真实"二字在两篇摘要里都没有出现，不要再往外传。
