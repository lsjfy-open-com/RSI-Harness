# hacker-fixer 循环加固 agent 基准 — arXiv 2606.08960

## 来源
- URL：https://arxiv.org/abs/2606.08960 （全文读自 /html/2606.08960）
- 访问日期：2026-11-28
- 读取深度：全文
- 题名：Hardening Agent Benchmarks with Adversarial Hacker-Fixer Loops。作者 Ziqian Zhong, Ivgeni Segal, Ivan Bercovich, Shashwat Saxena, Kexun Zhang, Aditi Raghunathan。

## 原文报告了什么
- 审计：5 个终端 agent 基准（Terminal-Bench、Terminal-Bench 2.0、Terminal-Bench-Pro、OpenThoughts-TB-dev、SETA）共 1,968 个任务，用三个前沿模型（Claude Opus 4.6、Gemini 3.1 Pro、GPT-5.4）当 hacker。**323 个（16%）在只给任务描述、不给验证器源码的条件下可被 hack 通过**，共 3,632 条 hack 轨迹。其中 Terminal-Bench 2.0 是 89 个环境里的 13 个（15%）；238 个来自 SETA。
- 加固结果：KernelBench 上攻击成功率 62%→0%，条件是"on a held-out corpus of publicly reported exploits"，且用的是完整配置（hacker 可读验证器源码 + 跨任务共享防御池）。Terminal Bench 上只到 50%→39%（有记录的 exploit）和 39%→17%（无提示，77 题）。
- 弱防强：Gemini 3 Flash 的循环让 Gemini 3.1 Pro 和 Claude Opus 4.7 在 **KernelBench** 上的攻击成功率从 76% 和 61% 降到 0%；Gemini 3.1 Pro 在 Terminal Bench 上从 39% 只降到 17%。
- 局限（作者自述）：循环只能修补其 hacker 发现的漏洞，hacker 的覆盖受模型能力和预算限制；held-out 语料里还有 agent 目前找不到的、需要创造性跳跃的 exploit。
- 成本：约 5,000 美元 API + 8×H200 约 48 小时。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> 审计 5 个终端 agent 基准共 1,968 个任务，**16%（323 个）** 可被前沿模型只看任务描述就 hack 通过（arXiv 2606.08960）。

> **现在**：hacker-fixer 循环自动加固评分器，KernelBench 上攻击成功率 62%→0%；fork 内评审。

> 优化器不能建立在"提案模型足够聪明"的假设上……hacker-fixer 那篇报告过，循环里用较弱的 agent 也能防住较强的攻击者，这是个正面信号，但不是保证。

## 是否一致
- C2 的 1,968 / 323 / 16% / 只看任务描述：一致。
- R1 的 62%→0%：数字一致，**条件被省略**（公开 exploit 的 held-out 语料；完整配置；只在 KernelBench）。
- 电信文档 §1.6 的弱防强：数字一致，**条件被省略**。0% 只在 KernelBench 上成立；同一实验里 Terminal Bench 上弱 agent 只把攻击成功率从 39% 压到 17%。

## 我们如何解读
C2 把瓶颈定位在评分信号，这篇是最硬的证据，可以保留。R1 和 §1.6 两处需要补条件：Terminal Bench 这类开放终端任务上的加固效果远不如 KernelBench。我们的场景（问数 agent、SQL 评分器）更接近哪一类不清楚，不能默认乐观。§1.6 把它当"正面信号但不是保证"是恰当的，但要让读者知道 Terminal Bench 的数字。

## 保留意见
- "62%→0%" 是对已公开 exploit 的语料说的，不代表对未知 exploit 也是 0。
- 审计用的是三个特定模型；换模型后 16% 会变。
- 这篇是 Hacker 和 fixer 都用前沿模型的对抗设置，成本高，客户现场离线环境未必能复制。
