# Spider 2.0：企业级 text-to-SQL 工作流 — arXiv 2411.07763

## 来源
- URL：https://arxiv.org/abs/2411.07763 （全文读自 /html/2411.07763v2）
- 访问日期：2026-11-28
- 读取深度：全文（v2，2025-03-17；arXiv Comments 写 "ICL 2025 Oral"）

## 原文报告了什么
- 规模：632 个真实企业 text-to-SQL 工作流问题，数据库来自真实应用，"often containing over 1,000 columns"，存在 BigQuery、Snowflake 等本地或云系统里。
- agent 结果：基于 o1-preview 的 Spider-Agent 解出 21.3%，对比 Spider 1.0 上 91.2%、BIRD 上 73.0%。
- 传统 text-to-SQL 方法（Spider 2.0-lite）：最好的 DAIL-SQL + GPT-4o 执行准确率只有 5.68%，同一方法在 Spider 1.0 上 86.6%、BIRD 上 57.4%；微调的 CodeS-15B 只有 0.73%；Spider 2.0-snow 上最好 2.20%。
- 原文列的难点：把极大数据库的 schema 关联对；处理不同 SQL 方言（85.98% 的样例要用方言特有函数）；规划嵌套查询序列；"effectively leveraging external documentations and understanding project-level codebases"。
- 错误分析（随机抽 300 个样例）：复杂数据分析 35.5%（其中方言函数 10.3%、高级计算 7.5%、查询规划 17.7%）；schema 关联错误 27.6%（Spider 2.0-lite 每库平均列数 755 以上，BIRD 约 54）；JOIN 错误 8.3%。
- 外部文档：需要外部文档的任务上模型"correctly answering only 11 examples ... just 11.54%"。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> Spider 2.0（arXiv 2411.07763）是 632 个企业级 text-to-SQL 工作流问题，数据来自真实企业库。同一类 code agent 在 Spider 1.0 上解 91.2%、BIRD 73.0%，在 Spider 2.0 上只解 **21.3%**。差距来自超大 schema、噪声文档、未记录的语义、需要调外部接口和写代码。这些正是电信问数的特点，而且电信还多了厂商私有词汇和数据不能出场。

## 是否一致
- 数字：一致（632、91.2%、73.0%、21.3%）。
- 归因：**部分对应**。"超大 schema"和"需要利用外部文档、理解项目级代码库"是原文的说法。"噪声文档、未记录的语义"不是原文的措辞，我在全文里没有找到对应的表述；原文说的是需要读方言文档和外部知识，而模型在这些任务上表现差。"调外部接口"大致对应"写代码、走项目代码库"。
- "同一类 code agent"：原文是同一个 Spider-Agent 框架，但三个基准上的底层模型可能不同，我没有核对 §4 里 Spider 1.0 / BIRD 那两个数用的是哪个模型。

## 我们如何解读
"BIRD 上的成绩不代表企业级场景"这个判断有很强的支撑，而且传统 text-to-SQL 方法掉得更狠（5.68%），比 21.3% 更能说明问题。难点的归因应该按原文改写：大 schema、方言、嵌套查询规划、外部文档和项目代码库。原文没有说的"未记录的语义"是我们对电信场景的推断，应该标成我们的判断，而不是 Spider 2.0 的发现。

## 保留意见
- 21.3% 是 2024–2025 年的模型（o1-preview）；现在的模型会高不少，但"比 BIRD 难得多"的相对关系还在。
- Spider 2.0 里有 dbt 项目，和电信文档引用的 dbt 语义层是同一个生态，两者可以互相印证。
- 原文的错误分析是在 Spider 2.0-lite 上做的，Spider-Agent 全量任务的错误分布我没有核对。
