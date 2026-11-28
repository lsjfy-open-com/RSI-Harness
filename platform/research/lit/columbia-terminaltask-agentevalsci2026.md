# fork 内评审：评终端任务本身就是终端任务 — Columbia（AgentEvalSci 2026 海报）

## 来源
- URL：https://www.cs.columbia.edu/~alexxu/uploads/agentevalsci2026_terminaltask.pdf
- 访问日期：2026-11-28
- 读取深度：全文（PDF，17 页）
- 题名：Evaluating a Terminal Task Is Itself a Terminal Task: What LLM Graders Need to Judge Agent Work。作者 Tiancheng Ge, Jiakai Xu, Zhou Yu, Eugene Wu, Kostis Kaffes（Columbia University）。海报发表于 AgentEvalSci 2026（2026-11-20 前后）。
- 披露：资助方列有 Amazon、IntellectAI、Shopify、Microsoft、Thinking Machines、DAPLab 等。

## 原文报告了什么
- 设置：Terminal-Bench 2.1 全部 89 题；执行环境 Waypoint（CRIU + OverlayFS，fork 约 60 ms）；actor 是 Harbor 的 Terminus-2；**所有** LLM 调用都是 GPT-5.6 Luna（Amazon Bedrock）；每题 5 次试验。
- 三种评审：C_traj（只看轨迹）、C_read（在 fork 里用只读工具）、C_act（在 fork 里可跑任意命令，包括测试和破坏性操作）。
- 覆盖率（对 406 个最终状态能给出裁决的比例）：C_act 92% [88%, 96%]，C_read 63% [56%, 70%]，C_traj 43% [36%, 50%]。放弃裁决的比例分别是 8% / 37% / 57%。
- 准确率（给出裁决的那些）：三者接近，C_traj 84%、C_read 81%、C_act 80%。作者的结论是环境访问**扩大了可判定的集合**，而不是让每个判断更准。
- 中间状态：评审在 25% 和 50% 处排序只比随机略好；75% 处为 64%–69%。
- 用作提交前检查（Probe-and-Resume）：pass@1 从 63.4% 升到 72.4%，+9.0 [+5.6, +12.6]，模型成本 $23.14 对 $10.70。
- 再给评审一个初始状态的 fork：准确率 +4.0 [+0.7, +7.3]。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> 让评审器在**最终状态的 fork** 里自己跑命令，能对 92% 的状态给出裁决；只读轨迹是 43%（Columbia，Terminal-Bench 2.1）。

> 评审器在最终状态的 fork 里跑检查（C2 引用的 92% 那个结果）。

## 是否一致
一致。92% / 43% 对得上，文档写的是"给出裁决"而不是"判对"，这和原文的口径一致，没有把覆盖率误写成准确率。

## 我们如何解读
这是 C6 "fork 是评分基础设施"的主要依据，成立。要防一个误读：fork 内评审的**准确率并不比只看轨迹高**（80% 对 84%），它的价值在于把"没法判断"变成"能判断"。所以我们设计评分流程时，fork 内评审解决的是覆盖率问题，误判问题要靠确定性检查和审计。

## 保留意见
- actor 和评审是同一个模型（GPT-5.6 Luna），评审器自己的盲区和 actor 重合的情况没有单独拆出来。
- 是海报，不是完整论文；附录里的显著性检验范围有限。
- "中间状态几乎评不准"对我们在 R3 里想做的"第 t 步 fork 做反事实"是个坏消息：fork 出来之后还得真跑完才能判断，不能指望评审直接给中间状态打分。
- Waypoint 是作者自己的系统，60 ms 的 fork 时间没有和别的实现对比。
