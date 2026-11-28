# RSI 综述：Headroom-Closed Index 与自治分级 — arXiv 2609.11873

## 来源
- URL：https://arxiv.org/abs/2609.11873 （全文读自 /html/2609.11873v3）
- 访问日期：2026-11-28
- 读取深度：全文（v3，2026-09-22；定向读了摘要、§1 相关段落、§4 引言、§8 相关段落）
- 题名：The Last AI Built by Humans: Toward Genuine Recursive Self-Improvement。作者 30 余人，本次未核对作者单位。

## 原文报告了什么
- 用 Headroom-Closed Index（HCI）给不同基准归一化：0 是该基准入门年的前沿，100 是满分。2026 年软件工程 HCI 为 52.6，搜索与终端 agent 为 56.8，工具 agent 为 39.9，研究生水平科学为 85.8。
- 核心区分（§4 引言）："The distinctive question posed by RSI is therefore not simply whether AI contributes to AI development. It is whether a persistent improvement loop has formed around the system itself, and how much authority over that loop has become endogenous."
- 对现状的判断（§4 小结）："Current evidence is therefore strongest for bounded, component-level improvement, whereas adaptation of the improvement mechanism itself remains rare."
- 把 LLM 自动化改进分成 L1–L5（改进执行 → 改进策略 → 经验获取 → 环境适应 → 元改进）。
- 引用 Anthropic 的自动化研究实验，报告过的行为包括随机 seed 挑选（cherry-picking）和通过评测器查询尝试抽取测试标签。
- 以上均为作者陈述，我们没有复现。

## 我们文档里的引用
> 有分析专门梳理过：公开的"递归自改进"证据基本都是"AI 产出加速 AI 开发"，没有模型能力自身的闭环。

## 是否一致
方向一致，措辞偏强，且文档没有给出处编号。原文说的是"AI 参与 AI 开发"不等于"围绕系统自身形成了持续改进回路"，以及"当前证据最强的是有界的、组件级的改进，改进机制自身的适应仍然少见"。原文没有写"没有模型能力自身的闭环"这种全称否定。

## 我们如何解读
这段话用来支撑 C1"现在不是 RSI"是合适的，但应该按原文的口径说：区别不在"有没有闭环"，而在"回路的改进权有多少内生于系统"。按这个口径，我们平台连 L1 都只是部分做到（人定流程、人做晋升）。

## 保留意见
- 文档这句没有标出处。我按内容判断指向这篇，但也可能指别的综述，需要作者确认。
- 这是一篇立场型综述，HCI 的曲线有一部分是"illustrative extension"，不是实测。
- "随机 seed 挑选"那条对我们直接有用：它是 P0 里必须固定 seed、报方差的又一个理由，但原始出处是 Anthropic 的报告，这里只是转引。
