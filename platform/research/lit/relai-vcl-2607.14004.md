# RELAI-VCL：优化器增益能否叠加 — arXiv 2607.14004

## 来源
- URL：https://arxiv.org/abs/2607.14004 （全文读自 /html/2607.14004v1；配套博客 https://relai.ai/blog/continual-learning-evaluation-on-terminal-bench-2-0 ，2026-07-15，已读全文）
- 访问日期：2026-11-28
- 读取深度：全文
- 题名：Do Agent Optimizers Compound? A Continual-Learning Evaluation on Terminal-Bench 2.0。arXiv Comments 写明 "Technical Report by RELAI"。作者 Wenxiao Wang, Priyatham Kattakinda, Soheil Feizi。

## 原文报告了什么
- 协议：Terminal-Bench 2.0 的困难任务。Phase 1 用 12 题（超时 ≤900 s），Phase 2 新增 10 题（超时 ≤1800 s），并集 22 题。每阶段每个优化器 200 次 rollout。
- 每题**只评 2 次**，任务得分是两次里解出的比例（0、1/2、1）。1 次试验 ≈ 2.3 个百分点。
- 表 1：

| 方法 | Phase 1（12 题） | 迁移（22 题并集） | 第二轮后 | 终身平均 |
|---|---|---|---|---|
| 基线 | 62.5% | 56.8% | 56.8% | 58.7% |
| GEPA | 70.8% | 54.5% | 72.7% | 66.0% |
| Meta Harness | 66.6% | 68.2% | 59.1% | 64.6% |
| RELAI-VCL | 79.2% | 72.7% | 77.3% | 76.4% |

- 终身平均是三个数的**无权平均**。
- GEPA 只报了 prompt-only 变体；GEPA-code 在 Phase 1 "failed to produce a valid candidate"，被排除。GEPA 的提案模型是 GPT-5.5；Meta Harness 的提案 agent 是 Codex（GPT-5.5）；agent 本身也是 GPT-5.5。
- 结论的措辞："We report this as an evidence-based conclusion tied to this specific protocol and task population, not as a general law about agent optimizers."
- 局限（§7）：任务彼此松散相关；假设可重复执行且有可靠验证器。
- 以上均为作者自述（RELAI 评测自家方法），我们没有复现。

## 我们文档里的引用
> **"多轮"** | 多轮不等于增益可叠加。已有评测显示 GEPA 优化一轮后在新任务上 **低于未优化基线**。多轮是一个持续学习问题，需要回归门禁。

> RELAI 的两阶段持续学习评测（arXiv 2607.14004，Terminal-Bench 2.0 困难任务，等预算）：[表] 作者结论：只有把回归控制做进优化循环，增益才会叠加。

## 是否一致
- 表格数字：全部一致。
- "GEPA 低于未优化基线"：一致（54.5% 对 56.8%），但条件被省略：差 2.3 个百分点 = **22 题 × 2 次里的 1 次试验**，论文没有报告显著性。
- "作者结论：只有把回归控制做进优化循环，增益才会叠加"：**比论文原文强**。论文写的是"与本协议和这批任务绑定的证据性结论，不是一般规律"。博客里才有 "compounded only when" 的说法。另外回归控制与搜索空间是混在一起的：RELAI-VCL 和两个基线的搜索空间、提案模型都不同。
- 其他被省略的条件：厂商技术报告；22 题；每题 2 次；没有置信区间和 seed；GEPA 是 prompt-only 变体；单一模型 GPT-5.5。

## 我们如何解读
这是 §0 #4 和 C4 的唯一证据。它足以说明"多轮不等于可叠加"是一个**真实的风险**（GEPA 在迁移上确实掉到基线下），但不足以说明"加回归控制就能解决"。C4 的三条建议（回归套件、归档全部候选、显著性门禁）方向没问题，只是来源比文档写的弱。我们自己的 P0 本来就要测方差，应该把"多轮是否叠加"也作为一个待测问题，而不是当作已有定论。

## 保留意见
- 样本太小：Phase 1 只有 12 题 × 2 次 = 24 个试验单元。
- "等预算"指 rollout 数相同（每阶段 200），但三种方法的搜索空间不同，token 和 wall-clock 没有对齐。
- GEPA-code 被排除，所以这不能说明"GEPA 改代码也不行"。
- 任务彼此松散相关（论文 §7.1 自述），与垂域里任务高度相关的情况正好相反，外推方向不明。
