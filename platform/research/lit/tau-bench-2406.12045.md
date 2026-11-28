# τ-bench 与 pass^k — arXiv 2406.12045

## 来源
- URL：https://arxiv.org/abs/2406.12045 （全文读自 /html/2406.12045v1）
- 访问日期：2026-11-28
- 读取深度：全文
- 题名：τ-bench: A Benchmark for Tool-Agent-User Interaction in Real-World Domains。作者 Shunyu Yao, Noah Shinn, Pedram Razavi, Karthik Narasimhan（Sierra）。

## 原文报告了什么
- 设置：两个域。τ-retail（115 个任务；500 用户、50 商品、1,000 订单）和 τ-airline（50 个任务；20 个城市间 300 个航班）。用户由 gpt-4-0613 模拟；agent 通过函数调用使用领域 API 和政策文档；每个任务最多 30 个 agent 动作。
- 评分：对话结束后比较数据库终态与唯一的标准终态，再乘上"回答里是否包含必要信息"。
- pass^k：k 次独立试验**每次都成功**的概率；默认主指标 pass^1 = pass@1。主结果每题至少 3 次试验。
- 数字：gpt-4o 函数调用 agent 的 pass^1 在 τ-retail 约 61%，在 τ-airline 约 35%（表里 35.2%）。"Even for the best-performing gpt-4o function calling agent which has a >60% average task success, pass^8 drops to <25%."摘要里的说法是"succeed on <50% of the tasks"（跨两个域），"pass^8 <25% in retail"。
- 失败分析：115 条 retail 轨迹里 40 题失败，其中 4 条是用户指令本身的问题，其余 36 条是 agent 的问题。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> 单次运行不是测量。每个任务 k 次试验，同时报 pass@k（至少一次成功）和 pass^k（每次都成功）。τ-bench 里 GPT-4o 在 τ-retail 平均成功率 >60%，pass^8 低于 25%。

## 是否一致
一致。">60%" 和 "<25%" 都是原文的写法，而且是 retail 一个域，文档标明了。条件被省略：用的是 2024 年的 gpt-4o 函数调用 agent，用户由 gpt-4-0613 模拟。

## 我们如何解读
pass@k 和 pass^k 的定义是 C8 和电信文档 §1.5"一致性"指标的来源，定义准确。数字本身是旧模型的，只用来 illustrate 两个指标的差距会很大，不代表现在的水平。

## 保留意见
- 随机性同时来自 agent 采样和用户模拟器，pass^k 低有一部分是模拟用户的不稳定造成的。
- 任务只有 115 + 50 个，pass^8 是用有限次试验估的。
- 原文的 pass^k 是"k 次都成功"的经验估计，不是 k→∞ 的一致性；电信文档 §1.5 把 pass^k 当"同一问题跑 k 次答案是否相同"来用，口径更严，要自己定义。
