# AlphaEvolve：LLM 驱动的算法演化 — DeepMind 白皮书

## 来源
- URL：https://storage.googleapis.com/deepmind-media/DeepMind.com/Blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/AlphaEvolve.pdf （arXiv 对应 2506.13131，本次读的是 DeepMind 托管的 PDF）
- 访问日期：2026-11-28
- 读取深度：全文（PDF；按关键词定位读了摘要、§2.3 评测器、§3 工程应用）

## 原文报告了什么
- 系统由一组 LLM（Gemini 2.0 Flash 与 2.0 Pro 的集成）生成、批评、演化程序，"grounded using code execution and automatic evaluators"。底层模型权重不变。
- 评测器（§2.3）：每个新解法"automatically evaluated"。三种子机制：自动评测、**evaluation cascade**（一组测试用例，先小规模过滤错误程序，再上主测试集）、LLM 生成的反馈分数。
- 工程应用：优化 Gemini 训练用的矩阵乘法 kernel，"average 23% kernel speedup across all kernels over the existing expert-designed heuristic, and a corresponding 1% reduction in Gemini's overall training time"；数据中心调度启发式平均回收 Google 全网算力的 0.7%。
- 以上均为作者自述（Google DeepMind 自报），我们没有复现。

## 我们文档里的引用
> AlphaEvolve 最常被引用的成果是让 Gemini 训练快 1%，同样是模型不动、搜索程序。

> 第 6 步的分级筛选（便宜的先跑）来自 AlphaEvolve 的 evaluation cascade，是控制成本的主要手段。

## 是否一致
一致。"训练快 1%" 对应原文 "1% reduction in Gemini's overall training time"；"模型不动、搜索程序" 与原文一致；evaluation cascade 的描述也准确。

## 我们如何解读
两处用法都站得住。要补一个条件：AlphaEvolve 的前提是**有自动评测器**，而 cascade 能省钱也正是因为评测是自动、可分级的。垂域任务恰恰缺这个前提（G5），所以"分级筛选"要等 EvalBundle 做出来才有地方挂。

## 保留意见
- 1% 是训练时间，不是 kernel 速度（23%）；两个数不能混用。
- 白皮书不是同行评审论文，评测细节和可复现性有限。
- "0.7%" 是调度回收的算力比例，文档未引用，这里只作背景。
