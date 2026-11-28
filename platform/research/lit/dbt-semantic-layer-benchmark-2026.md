# dbt：语义层 vs text-to-SQL 基准（2026 更新）— dbt Developer Blog

## 来源
- URL：https://www.getdbt.com/blog/semantic-layer-vs-text-to-sql-2026-benchmark-update （抓取时保存为 dbt-2026.html；基准代码 dbt-labs/dbt-llm-sl-bench）
- 访问日期：2026-11-28
- 读取深度：全文
- 作者：Jason Ganz、Benoit Perigaud（dbt Labs）。dbt Labs 卖语义层产品，这是厂商自测。

## 原文报告了什么
- 设置：ACME Insurance 基准（data.world 的 Juan Sequeda 等人创建），**11 个问题，每题跑 20 次**，15 张表。四种配置：直接 text-to-SQL、最小语义层、充分建模的语义层、在建模后数据上的 text-to-SQL。
- 2023 对 2026（GPT-4 2023-11 对 Sonnet 4.6 / GPT-5.3 Codex 2026-02/03）：text-to-SQL 全题集从 32.7% 升到 64.5%（两个模型都是 64.5%）。语义层在"能答的问题"上 2026 年两个模型都是 100%；但因为有些问题实体跳数太多，MetricFlow 答不了，全题集上语义层只有 72.7%。
- 让 LLM 建最少的模型：**3 个新模型**，没有手写代码。之后：Sonnet 4.6 text-to-SQL 90.0%、语义层 98.2%；GPT-5.3 Codex text-to-SQL 84.1%、语义层 100.0%。GPT-5.2 更弱（text-to-SQL 68%）。
- 失败形态："the Semantic Layer tells you it can't answer. It never returns invalid data. Text-to-SQL will cheerfully give you a wrong number."
- 作者自己的警告："to make text-to-SQL work, we loaded the entire schema as context, which isn't practical for larger datasets."
- 成本和延迟：GPT 在 xhigh 推理档平均 20 多秒/题，对比 high 档 8 秒，没有准确率收益。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> dbt 语义层基准（2026-04） | 11 个问题 × 20 次。直接 text-to-SQL 从 2023 年的 32.7% 升到 64.5%。让 LLM 补 3 个模型后，text-to-SQL 到 90.0%（Sonnet 4.6）/ 84.1%（GPT-5.3 Codex）；走语义层是 98.2% / 100%。语义层答不了的问题会报错，text-to-SQL 会给一个看起来合理的错数 | **建模本身就是最值钱的 harness 产物**，而且它对 text-to-SQL 也有帮助 | 厂商自测；只把全部 15 张表的 schema 塞进上下文，大库做不到；问题很少

> 运维问数的失败方式和代码任务不同：……dbt 那组结果里"语义层答不了就报错，text-to-SQL 给错数"说的就是这件事。

## 是否一致
一致。所有数字和三条保留意见都能在原文对上，是两份文档里引用条件最完整的一处。

## 我们如何解读
这张表支撑两个判断：(1) 建模对 text-to-SQL 也有帮助（64.5%→90.0%），所以"建模是最值钱的产物"有一定依据；(2) 失败形态不同，这是电信文档 §1.5 把"静默错数"列为头号风险的理由。但 11 个问题、15 张表、单基准，离电信的几百张宽表很远；"对 text-to-SQL 也有帮助"的幅度在另一个模型上只有 64.5%→84.1%。

## 保留意见
- 11 题 × 20 次 = 220 次试验，每题 5% 的粒度；没有给区间。
- 对比的 2023 基线是 GPT-4，模型和语义层产品两年间都变了，"32.7→64.5"不能只归因于模型。
- 语义层在建模前的全题集得分（72.7%）**低于**同模型直接 text-to-SQL 是不成立的——两者同为 64.5% 对 72.7%；但语义层在建模前答不了的问题直接计 0，这个口径对我们设计"覆盖率—准确率曲线"（电信文档 §1.5 第 4 条）有参考价值。
- 3 个新模型是 LLM 建的，但由 dbt 的人判断"够了"，没有说明评审过程。
