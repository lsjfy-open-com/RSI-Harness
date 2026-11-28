# RELAI 博客：开放权重模型的 harness 优化 — 2026-09-02

## 来源
- URL：https://relai.ai/blog/harness-optimization-brought-open-weight-agents-to-frontier-performance-at-3-of-the-inference-cost
- 访问日期：2026-11-28
- 读取深度：全文
- 作者：Soheil Feizi（RELAI；"In collaboration with Wenxiao Wang"）。RELAI 是商业公司，本文是在评测自家优化器。

## 原文报告了什么
- 设置：AutomationBench finance v1.0.5，100 个工作流任务；每个 agent 约 50 次模型调用上限；用其中 **20 个任务**学习，其余 **80 个保留**；模型权重、任务定义、评分断言不变。
- 三个开放权重模型：DeepSeek-V4-Flash、MiMo-V2.5、Nemotron-3-Super。
- 结果（100 题平均）：默认 harness 13.3%、$3.38；优化后 38.7%、$1.64。推理成本降幅 = (3.38−1.64)/3.38 ≈ 51.5%。三个前沿 agent（Opus 5、Gemini 3.5 Flash、GPT-5.5）默认 harness 平均 37.7%、$49.92。
- 仅看 80 个保留任务：优化后 45% / 33% / 30%，优化前 20% / 15% / 8%。
- 失败模式各不相同："Three models. Three failure modes. Three different fixes." DeepSeek 搜索过多，Nemotron 一次只调一个工具，MiMo 步子太浅。
- 成本是"estimated from recorded token counts and published prices"。博客没有说明每题试验次数，也没有给置信区间。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> 平台的价值主张是：**不训练模型，把垂域 agent 的软件层优化到位**。RELAI 的报告是开放权重模型经 harness 优化后从 13.3% 到 38.7% 通过率、推理成本降 51%，用的是 20 个学习任务、80 个保留任务。

> RELAI 的标题就是"三个模型，三种失败模式，三种不同修法"。不存在"通用更好的 prompt"。

## 是否一致
- 数字：一致。13.3→38.7、−51%、20 学习 + 80 保留都对。
- "标题"：**有出入**。这句话是正文里的一行，不是标题。标题是 "Harness Optimization Brought Open-Weight Agents to Frontier Performance at 3% of the Inference Cost"。
- 条件被省略：13.3/38.7 是三个模型的 100 题平均，**包含 20 个学习任务**；厂商自评；单基准单领域。

## 我们如何解读
这是 C1"价值主张"目前最直接的外部例证，值得保留，但要把三个条件写上：厂商自评、含学习任务、只在 AutomationBench finance 上。C5 的论点（不同模型需要不同 harness）本身有支撑，"没有通用更好的 prompt"这句是我们从三个案例归纳的，不是实验结论。

## 保留意见
- MiMo 的总成本反而涨了 36%（$0.44→$0.60），只是每个成功任务的成本降了。"成本降 51%" 是三模型平均，不是每个模型都降。
- 没有试验次数和方差。"每个 agent 约 50 次调用上限"下，跑满上限的任务只有 9% 通过（九个 agent 合计，没跑满的是 32%），结果对预算设置敏感。
- "达到前沿水平"是和三个特定前沿 agent 的默认 harness 比，不是和调优过的前沿 agent 比。
