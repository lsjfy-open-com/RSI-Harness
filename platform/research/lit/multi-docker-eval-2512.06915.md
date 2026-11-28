# Multi-Docker-Eval：自动构建环境的基准 — arXiv 2512.06915

## 来源
- URL：https://arxiv.org/abs/2512.06915
- 访问日期：2026-11-28
- 读取深度：仅摘要
- 题名：Multi-Docker-Eval: A `Shovel of the Gold Rush' Benchmark on Automatic Environment Building for Software Engineering。作者 Kelin Fu, Tianyu Liu 等。

## 原文报告了什么
- 规模：40 个真实仓库，9 种编程语言；同时衡量"达到可执行状态"的成功率和"现实约束下的效率"。
- 结果：(1) 现有模型总成功率低，F2P 最高 **37.7%**，环境构建是主要瓶颈；(2) 模型大小和推理长度不是决定因素，DeepSeek-V3.1、Kimi-K2 这类开源模型在效率和效果上都有竞争力；(3) agent 框架和编程语言也显著影响成功率。
- 摘要没有逐语言、逐模型的数字。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> 用 agent 自动搭环境是活跃方向：EnvBench（2503.14443）、Multi-Docker-Eval（2512.06915）、EnvAgent（2611.23258）都把"自动配置环境"当作规模化的瓶颈。

## 是否一致
一致。"环境构建是主要瓶颈"就是摘要的原话（"environment construction being the primary bottleneck"）。

## 我们如何解读
三篇里这篇最贴近我们的场景：9 种语言、衡量效率，而且专门评价构建 Docker 环境。如果 §2.4 想给"活跃方向"配一个数字，用这篇的 37.7% 比用 EnvBench 的 6.69% 更合适（更新、更一般的语言分布）。"模型大小不是决定因素"和电信文档 §1.6 对提案模型不能太乐观的担心是一致的：小模型能搭，但成功率仍然低。

## 保留意见
- 只读了摘要。
- 40 个仓库是小样本，逐语言只有几个。
- 摘要没有展开 F2P 的定义和逐语言数字。
