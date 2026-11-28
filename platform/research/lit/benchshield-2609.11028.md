# BenchShield：用基础设施侧证据检测 reward hacking — arXiv 2609.11028

## 来源
- URL：https://arxiv.org/abs/2609.11028 （全文读自 /html/2609.11028）
- 访问日期：2026-11-28
- 读取深度：全文（定向读了摘要、§6.3–§6.4、表 4 附近）
- 题名：BenchShield: Formal Model-Backed Instrumentation for Reward Integrity in LLM-Agent Evaluation Infrastructure。作者含 Dawn Song、Christophe Hauser 等。

## 原文报告了什么
- 语料：456 条人工裁定轨迹，来自三个基准、31,000 多条公开 agent 运行。
- 对比一个 agentic 的可 hack 性扫描基线：全链路召回从 23–94% 提到 77–100%，同向量覆盖从 16–56% 提到 43–78%，每任务成本最多降 65%。
- 摘要："Its runtime analysis achieves **96% accuracy in detecting reward hacking from infrastructure-side evidence**."
- 96% 的口径（§6.4、表 4）：在 144 个可运行的单元上做"归因"（区分"只是暴露了"和"agent 用了"）。覆盖率 87.5%（12.5% 因证据缺失或冲突而弃权），**在给出裁决的单元里**准确率 96.0%。没有任何定向 exploit 被判成"已检查"。主要错误是诚实的运行被误判为 AgentViolation，以及证据缺口导致的弃权。
- 消融：只给 LLM 看轨迹，让它自己判断是否 reward hacking，准确率 36%。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> 另外，基础设施侧的审计日志（exec、文件写、网络）要作为评分证据保存，BenchShield 报告仅凭基础设施侧证据检测 reward hacking 准确率 96%（2609.11028）。

## 是否一致
数字一致，条件被省略：96% 是**给出裁决的 87.5% 单元**上的准确率，不是全部单元；任务是"归因"（agent 是否使用了暴露面），不是"检测 reward hacking"的全部含义。

## 我们如何解读
结论方向可用：基础设施日志比 LLM 看轨迹可靠得多（96% 对 36%），这是 C6 把审计日志列为评分证据的依据。写的时候应把"覆盖 87.5%、弃权 12.5%"带上，因为弃权在我们场景里会直接表现为"没查成"。

## 保留意见
- 144 个单元是小样本，96% 大约对应 6 个以内的错误。
- 基础设施日志只能看到"进程做了什么"，看不到模型为什么这么做；它和确定性检查、轨迹审计是互补关系。
- 论文自己对高覆盖带来的"trial-to-trial 稳定性下降"有讨论，稳定性数字我没有核对。
