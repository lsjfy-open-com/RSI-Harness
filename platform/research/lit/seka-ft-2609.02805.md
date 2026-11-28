# SEKA-FT：电信 RCA 的结构化推理微调 — arXiv 2609.02805

## 来源
- URL：https://arxiv.org/abs/2609.02805 （全文读自 /html/2609.02805v1）
- 访问日期：2026-11-28
- 读取深度：全文（v1，2026-09-02；重点读 §III 方法、§IV 实验、表 1 附近、作者简介）
- 题名：Large Language Models (LLMs) for Telecom Root Cause Analysis (RCA): A Structured Reasoning Framework for Evidence-Grounded Diagnosis
- 作者：Hao Zhou, Mandar Kulkarni, Hao Chen, Yan Xin, Charlie (Jianzhong) Zhang。五位作者的单位都是 **Samsung Research America**（多伦多 / Berkeley Heights / Plano）。

## 原文报告了什么
- 方法三步：把异构遥测整理成规范化的证据上下文；按预设的决策路径逐项检查；生成有证据支撑的解释。
- 微调设置：Qwen2.5-1.5B-Instruct + LoRA（只加在最后四个 Transformer 块），12 个 epoch。所有结果是 **10 个随机 seed 的均值 ± 95% 置信区间**，并做了配对的 McNemar 检验。
- TeleLogs 准确率（表 1）：SEKA-FT **0.942 ± 0.006**；SFT + Structured Input **0.256 ± 0.018**；Vanilla SFT 0.007 ± 0.003；SFT + Explanation 0.030；LSTM 0.132；Qwen3-32B 不微调、in-context **0.126 ± 0.010**。
- TelecomTS 准确率：SEKA-FT 0.647 ± 0.004；SFT + Structured Input 0.132 ± 0.009。
- 检查项的来源（作者自述）：\"deterministic evidence abstractions derived from the original RCA definitions rather than thresholds tuned on test results\"，例如车速 > 40 km/h、平均调度 RB < 160。
- 解释文本的来源（作者自述）：\"The explanation targets are automatically constructed from the ground-truth label, deterministic check results, and domain-rule-based hypothesis refinement templates.\"
- TelecomTS 的来源：\"a 5G observability dataset derived from a lab-deployed testbed\"。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> SEKA-FT（arXiv 2609.02805，三星） | 电信 5G 吞吐下降的根因分类。把异构遥测整理成固定的证据块、按决策路径逐项检查后，1.5B 模型微调到 0.942；只做结构化输入是 0.256；32B 模型不微调只有 0.126 | **把检查规则做成 harness 里的工具和 skill，可能不需要微调就能拿到这部分收益** | 它是微调论文；检查项和阈值来自基准定义，解释文本是按模板从标准答案生成的，本质上是让模型学会一套规则引擎；数据集是实验室数据

> SEKA-FT 的结果说明微调在这个领域收益可能很大，如果客户接受，R9 要提前。

## 是否一致
一致。0.942 / 0.256 / 0.126 三个数和三条保留意见都能在原文逐条对上，"三星"也对。条件被省略：0.942 是 TeleLogs 上的，另一个数据集 TelecomTS 上是 0.647；0.256 的区间是 ± 0.018。

## 我们如何解读
这张表是两份文档里引用质量最高的一处：数字对，保留意见对，而且保留意见正好说清了 0.942 的水分——检查阈值是确定性的，模型学的是"按模板把检查结果讲一遍"。所以"把检查做成 harness 工具、不微调"的推论是合理的，但要注意 0.256 是"给结构化输入但不做决策路径"的结果，它不是"规则引擎"的上限。真正该和 SEKA-FT 比的是"把同一套确定性检查直接写成代码"，这个基线论文里没有。

## 保留意见
- 0.942 的部分来自标签和解释是同构的（都由同一套检查结果生成），任务被简化了。
- 两个数据集都来自路测 / 实验室，不是运营商生产网络的告警和工单。
- 1.5B 模型只在分类上评测，没有评测生成的解释是否可信。
- 实验硬件是 RTX 6000 Ada 一级，客户离线环境大概率具备。
