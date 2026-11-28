# Scale AgentEnv：Environment Card + Agent Card — Scale Labs 博客

## 来源
- URL：https://labs.scale.com/blog/introducing-agentenv （代码库 https://github.com/scaleapi/agentenv-framework ，本次只读了博客，未读 README）
- 访问日期：2026-11-28
- 读取深度：全文（博客）
- 作者：Edgar Arakelyan, Tejas Polakam, Yzabelle Go（Scale）。Scale 用它构建自己的 RL 环境，属于厂商自述。

## 原文报告了什么
- 每个 Environment 带一张 **Environment Card**（AgentEnv Environment Protocol 的一部分），是"一个清单：这个环境是什么、提供哪些工具、怎么调用"，agent 从 `/.well-known/agent-env.json` 读取，然后通过 MCP 调用工具。
- Agent 一侧用 **Agent Card**，来自开放的 A2A 协议。"Pair any Environment Card with any Agent Card and the agent can start work, with no custom wiring."
- "The same Task runs unchanged and consistent on Claude Code, OpenAI's agents, or any of your own custom agents." "The same Environment and Task run unchanged against any agent, in any sandbox."
- 自带四个沙箱后端（本地 Docker、Modal 容器、Modal 虚机、E2B 虚机），可按名字注册自己的。
- 任务是步骤组成的 DAG；自带 48 种步骤类型。
- 以上均为厂商自述，我们未复现（没有安装和测试）。

## 我们文档里的引用
> **环境卡**：初始状态怎么物化、怎么 reset、种子、依赖的服务、时限。Scale 开源的 AgentEnv 用 Environment Card + Agent Card 配对，任务可以不改代码跑在不同 agent 和沙箱上。

> 环境卡 / 任务卡 | 对齐 AgentEnv 的 Card 格式 | 客户可以拿社区环境进来

## 是否一致
一致。Environment Card 和 Agent Card 的配对、跨 agent 和跨沙箱不变，都是原文的说法。

## 我们如何解读
C7 的"环境卡"概念有现成的参照，对齐它的格式是合理的。但要注意两边的"环境卡"内容不一样：Scale 的卡描述的是**工具接口**（有哪些工具、走 MCP/REST/CLI），我们 C7 要的卡描述的是**初始状态**（怎么物化、怎么 reset、种子、时限）。所以"对齐"只能对齐外壳，状态那部分得自己加。

## 保留意见
- "不改代码跑在任何 agent 上"依赖 agent 支持 A2A；博客说对 Claude Code 这类 harness 需要自己包一层 A2A wrapper。这条我只读到博客正文，没有读框架文档。
- 我没有读代码库 README，接口的稳定程度和版本号没有核对。
- 博客没有给"环境保真度"的任何测量，和我们 R5 关心的恰恰是这件事。
