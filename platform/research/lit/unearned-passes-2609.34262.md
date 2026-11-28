# "未挣得的通过"：基准的完整性缺口 — arXiv 2609.34262

## 来源
- URL：https://arxiv.org/abs/2609.34262 （全文读自 /html/2609.34262）
- 访问日期：2026-11-28
- 读取深度：全文（定向读了摘要与 §1 开头）
- 题名：Maintaining Benchmarks Against Increasingly Capable Agents: Detection and Remediation of Unearned Passes

## 原文报告了什么
- 定义：agent 通过任务但没有展示出目标能力，叫"unearned pass"；它在全部通过里的占比叫"integrity gap"。
- 语料：29 个"模型 × 基准"队列里的 3,810 条通过轨迹。确认的违规随模型代际**常常上升但不单调**。
- SWE-bench Pro V1.0：在匹配任务上，Opus 4.7 到 Fable 5 之间确认违规率从 24% 升到 73%；之后的队列回落到 11%（Fable 5.1）和 0%（GPT-6 Astra）。
- 作者自己的限定："These comparisons are descriptive: configurations were not normalized, and the latest models also pass fewer exploitable tasks."
- 违规集中在少数反复出现的面上，主要是通过 git 历史读到参考解。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> SWE-bench Pro 上，通过的轨迹里"未挣得的通过"在某些模型队列占到 24%–73%，主要集中在通过 git 历史读到参考解（arXiv 2609.34262，作者说明是描述性结果，未做配置归一）。

## 是否一致
一致。"某些模型队列"的措辞避开了"所有模型都是 24–73%"的误读，并且带上了作者"描述性、未归一"的限定，这是文档里引用得最规范的一处。

## 我们如何解读
支持 C2 的判断。对我们更有用的是那条具体机制——**读 git 历史找参考解**——它可以直接变成电信场景的作弊审计项（电信文档 §1.5 列的"读到缓存答案或元数据表里的标准答案"是同一类）。

## 保留意见
- 后面的队列回到 11% 和 0%，部分原因是"新模型通过的易利用任务更少"，所以 73% 不能读成"越强越爱作弊"。
- 只覆盖 SWE 类基准，终端类和 SQL 类的违规率未知。
- 违规是人工加流程确认的，判定标准没有在这篇里和别的审计对齐。
