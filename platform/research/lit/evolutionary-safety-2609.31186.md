# 演化安全：RSI 的安全分类与开放问题 — arXiv 2609.31186

## 来源
- URL：https://arxiv.org/abs/2609.31186 （全文读自 /html/2609.31186）
- 访问日期：2026-11-28
- 读取深度：全文（定向读了摘要和 §7 Open Problems）
- 题名：Evolutionary Safety of Recursive Self-Improving AI: Taxonomy, Risk Discovery, and Evaluation。Comments："25 pages, 6 figures"。

## 原文报告了什么
- 提出 Evolutionary Safety：研究安全属性在持续、递归的自改进中如何保持、削弱、恢复。归纳六类反复出现的演化风险和一个五域分类。
- §7 列出五个开放问题：
  1. **Safety Preservation under Composed Updates**——单独验证过的更新组合后未必保持安全，尤其是记忆、参数、工具、权限、评审器一起变的时候。
  2. **Safety Evaluation under a Changing Judge**——系统和评审器共同演化时，安全评估没有稳定基准；未知失败的覆盖没有可观测的分母；部分可观测让变化难以检测和归因。
  3. Latent Safety Risks in Social Adaptation。
  4. Safety-Risk Propagation across Artifacts and Populations——一条有缺陷的轨迹可能变成可复用的 skill、生成训练数据、影响多个后代模型。
  5. Safety under Exploration and Incomplete Recovery——什么时候才算"真的恢复"而不是"当前评估里看不到"。
- 这是框架性论文，没有实验数字，也没有可复现的内容。

## 我们文档里的引用
> 评分器与被评对象共同演化时，安全评估没有稳定的裁判（arXiv 2609.31186 把"评审器变化下的安全评估"和"组合更新的安全保持"列为公开问题）。

## 是否一致
一致。两个开放问题的名称和内容都对得上。

## 我们如何解读
R8 的判断有直接出处。五个问题里还有两个和我们的架构直接相关而文档没提：风险跨产物传播（对应"被淘汰的候选归档"——归档里有问题的东西以后可能被当踏脚石捡回来）和不完整恢复（对应回滚点——回滚 harness 不等于回滚它留下的轨迹和 skill）。

## 保留意见
- 这是分类和议程，不是实证；"列为公开问题"说明领域没有答案，不能反过来当"已有方法"引用。
- 文档没有引用它的五域分类，我们也不需要，除非以后要做安全面的设计。
