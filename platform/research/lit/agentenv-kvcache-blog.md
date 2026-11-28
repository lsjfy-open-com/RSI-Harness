# AgentENV 开源公告 — KVCache.AI 博客（2026-07-27）

## 来源
- URL：https://kvcache.ai/blog/agentenv-open-sourced/
- 访问日期：2026-11-28
- 读取深度：全文
- 作者：AgentENV Team（清华 MADSys 实验室与月之暗面）

## 原文报告了什么
- 联合开源："Tsinghua University's MADSys Lab and Moonshot AI are jointly open-sourcing AgentENV"。
- 密度：128 核 / 512 GB 的单节点"has been measured to run 400 concurrent agent execution environments reliably"，环境规格 2 vCPU/4 GB 或 4 vCPU/8 GB；生产集群"30,000"个环境。
- 延迟："Template-based startup or restore latency can be as low as **49 ms**, while snapshot creation latency can be as low as **133 ms**. In concurrent fan-out scenarios, the amortized fork latency for each immediately executable child environment can be as low as **122 ms**."
- 成本："reduces the cost of agent execution environments by 88.6%–96.8%"（对比对象在表里，含按 vCPU 小时的价格）。
- 机制：OverlayBD 按需加载；增量快照；写时复制 fork；同一模板恢复的环境共享只读内存快照和主机 page cache；DAMON Reclaim 和 Firecracker Balloon 回收内存。
- 以上均为项目自述，没有独立复现。

## 我们文档里的引用
（文档未直接引用本篇；用于核对 C6 "自述恢复 <50ms、单节点可 fork 16 个子沙箱"。）

## 是否一致
—（间接）README 的 "under 50 ms" 在这里是 "as low as 49 ms"。fork 延迟 122 ms 这个数文档没有，应该补。

## 我们如何解读
这篇给了三个口径不同的延迟：恢复 49 ms、建快照 133 ms、fan-out 时每个子环境 122 ms。我们做 P0.5 和 §2.8 的实测时应该按这三个口径分别量，而不是只量恢复。400 并发/节点是在 2–4 vCPU 规格下的数，问数 agent 里如果嵌了数据库客户端，密度会低很多，这和电信文档 §2.6 "几百 MB 起"的估计一致。

## 保留意见
- "as low as" 是最好情况，没有给分布。
- 博客没有说"16 个子沙箱"，所以那个数的出处仍然只有第三方报道。
- 88.6%–96.8% 的成本降幅取决于对比的定价，不是资源用量的降幅。
