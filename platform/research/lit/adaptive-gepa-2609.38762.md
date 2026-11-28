# Adaptive-GEPA：按请求路由到不同 harness — arXiv 2609.38762

## 来源
- URL：https://arxiv.org/abs/2609.38762 （全文读自 /html/2609.38762）
- 访问日期：2026-11-28
- 读取深度：全文
- 题名：Adaptive-GEPA: Make Your Harness Fit Heterogeneous Requests。作者 Tianyu Chen, Yasi Zhang, Ruiyi Wang, Xinran Zhao, Taoran Li, Mingyuan Zhou。

## 原文报告了什么
- 方法：GEPA 的扩展，演化出多个专门化 harness，再学一个路由器，**按请求**把它分给合适的那个。路由发生在专门化的程序之间，不是在模型之间。
- 数字：Qwen3-8B 种子 agent 52.6 → 70.6；Gepa-Fpa-ALL（整程序版）62.5；GRPO 54.0（18k 预算）到 56.3（90k）。
- 预算口径：名义上 18,000 次计分调用，作者自己提醒"do not equate total compute"。
- 四个固定任务族：HotpotQA、AIME、PUPA、LiveBench-IF。
- 反思模型是 GPT-5.5。
- 路由分析：路由结果与任务划分在全部 651 条测试请求上一致，作者称之为"partition agreement, not best expert selection"。
- 上界：用真实标签路由的参照是 73.0，高于学出来的 70.6。
- 作者自述的局限：**单一随机 seed（43）**，"without establishing seed robustness or isolating component effects"。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> 模型路由 | 路由器 + 专家程序 | Adaptive-GEPA | Qwen3-8B：52.6→70.6，GEPA 整程序版 62.5（2609.38762）

> **切入点**：用 fork 做反事实（同一状态换一个组件重跑）；把 Adaptive-GEPA 的"路由器 + 专家库"思路用到组件归因上。

## 是否一致
- 数字：一致（52.6→70.6，62.5）。
- "模型路由"：**不一致，是对方法的误标**。Adaptive-GEPA 路由的是 harness 程序，模型始终是 Qwen3-8B。它应该归到"指令/控制流"这一行的扩展，不能作为"模型路由"的代表方法。
- 条件被省略：单 seed、GPT-5.5 做反思、四个任务族、标签路由上界 73.0。

## 我们如何解读
C3 表里"模型路由"这一行目前没有真实来源。Adaptive-GEPA 支持的命题是"请求是异构的，一个 harness 不够"，这和 C5 的"按 (agent, 模型) 成对演化再路由"是两件事。R3 里借用"路由器 + 专家库"做组件归因是我们的想法，来源没有做归因，而且作者明确说路由器学到的是任务划分而不是"哪个专家最强"，这对拿它做归因是个警示。

## 保留意见
- 单 seed。52.6→70.6 这 18 个点里有多少是 seed 效应，论文回答不了。
- 四个任务族是按领域分的，路由器等于学会了"识别题目类型"，这和垂域内细粒度归因差得很远。
- GPT-5.5 做反思模型，与我们"提案模型不一定强"的约束（电信文档 §1.6）不匹配。
