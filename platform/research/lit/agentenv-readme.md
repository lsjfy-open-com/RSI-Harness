# AgentENV：Firecracker 上的 agent 环境平台 — GitHub README 与文档

## 来源
- URL：
  - https://github.com/kvcache-ai/AgentENV （README 读自 raw.githubusercontent.com 的 main 分支）
  - https://github.com/kvcache-ai/AgentENV/blob/main/docs/src/concepts/sandboxes/working.md
  - https://kvcache-ai.github.io/AgentENV/v0.1.2/concepts/sandboxes.html （发布时的版本化文档）
- 访问日期：2026-11-28
- 读取深度：全文（README、main 分支的三篇概念文档和 architecture.md、v0.1.2 的 Sandboxes 页）

## 原文报告了什么
- 定位：\"a platform for running agent environments at scale, powering agentic RL training for Kimi K3\"。
- 基于 Firecracker；通过 OverlayBD 按需加载 OCI 镜像；README 链接到 Kimi K3 技术报告，称生产环境 \"1.5 million images\"；内存超分 \"a 9.6x memory overcommit ratio in production\"。
- \"Snapshot-backed environments boot or resume in **under 50 ms** and pause in under 100 ms.\" 增量快照 \"under 100 ms even under heavy disk modification\"。
- fork（main 分支 working.md）：\"Forking clones a running sandbox into independent child sandboxes on the same node.\" 请求参数 `count`：\"minimum 1, **maximum 100**\"。每个子环境可以独立成功或失败。
- fork（v0.1.2 文档）：\"Forking clones a running sandbox into **up to 16 child sandboxes on the same node**.\"
- **main 分支的 README 和文档里没有 \"16\"。**16 是 v0.1.2 文档里的数；当前文档写的是单次请求最多 100 个子环境。两者都是接口上限，不是实测的容量或性能。
- v0.1.2 文档还说恢复后 \"including running processes and open network connections\"；main 分支的 working.md 只说恢复文件系统、运行中的进程和环境变量，不再提打开的网络连接。Firecracker 官方文档明确说恢复后客体网络连接不保证保留。
- \"AgentENV exposes an E2B-compatible HTTP API\"，可用 E2B 的 Python / TypeScript SDK 不改代码接入。
- 前提：Linux kernel 6.8+；`/dev/kvm`。README 提示 API 不加密流量，不要在不可信的明文网络上跑。
- 以上均为项目自述，没有独立复现，我们也没有测。

## 我们文档里的引用
> 业界已经收敛到 one-sandbox-per-rollout，关键能力是**快照、恢复、fork**。Moonshot 开源的 AgentENV（Firecracker microVM，E2B 兼容 API）自述恢复 <50ms、单节点可 fork 16 个子沙箱，这些数字是项目自报、无独立复现，需要我们自己测。

> microVM 沙箱 | 复用（AgentENV 或 E2B OSS） | E2B 兼容 API 已是事实标准；自测性能数字

## 是否一致
- 恢复 < 50 ms：一致。
- Firecracker、E2B 兼容 API：一致。
- \"单节点可 fork 16 个子沙箱\"：**数字有出入（过时）**。这个数来自 v0.1.2 的官方文档，发布时是对的；当前文档的上限是单次请求 100 个。
- \"Moonshot 开源\"：不准确。官方博客说是**清华 MADSys 实验室与月之暗面联合**开源。
- 文档自己标注\"项目自报、无独立复现\"，这一点做得对。

## 我们如何解读
选 AgentENV 做参考实现的理由（Firecracker + E2B 兼容 + 原生 fork）成立。两个数字里，< 50 ms 是\"启动或恢复\"，不是 fork 的耗时；官方博客给的 fan-out 场景下每个子环境的摊销 fork 延迟是 122 ms。我们关心 fork 多半是为了 C6 的三个场景（评审、反事实、best-of-n），所以更该记的是 fork 延迟而不是恢复延迟。子沙箱数量上限会随版本变（16 → 100），文档里不该把它写成特征。

## 保留意见
- \"16\" 和 \"100\" 都是接口允许的上限，单节点实际能并发多少取决于资源配额；官方博客的数是 128 核 / 512 GB 的节点上 400 个并发环境（2 vCPU / 4 GB 或 4 vCPU / 8 GB 规格）。
- 生产数字（150 万镜像、9.6 倍内存超分）都来自 Kimi K3 训练这种大规模集群，和单节点原型关系不大。
- v0.1.2 文档里\"恢复后打开的网络连接还在\"的说法和 Firecracker 官方文档冲突，而且新文档已经删掉。电信文档 §2.3 的\"快照里不要带打开的连接\"应保留，并且值得实测。
