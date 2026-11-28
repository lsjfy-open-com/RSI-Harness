# 探索即状态恢复：快照 / 恢复基准 — arXiv 2510.05556

## 来源
- URL：https://arxiv.org/abs/2510.05556 （全文读自 /pdf/2510.05556v1）
- 访问日期：2026-11-28
- 读取深度：全文（v1，2025-10-07，4 页短文；重点读 §1、§2、表 1）
- 题名：Toward Systems Foundations for Agentic Exploration。作者 Jiakai Xu, Tianle Zhou, Eugene Wu, Kostis Kaffes（Columbia University）

## 原文报告了什么
- 探索的价值：在 Terminal-Bench 的命令行任务上，\"disabling exploration reduces accuracy by 27.2 percentage points (30.6%→3.4%)\"。
- 三种恢复方式（§2）：(1) 重放；(2) 快照 / 恢复；(3) 回退，即对每个操作 o_i 预定义补偿操作 c_i = reverse(o_i)。
- 对回退的原话：\"Backtracking method, in practice, is therefore challenging because many system-level operations are inherently irreversible (e.g., file deletion, network I/O, time-sensitive actions). Therefore, the backtracking method is not good for general-purpose exploration.\"
- 表 1（快照 + 恢复，单位秒；56 核 Xeon Gold 5512U、128 GB、Ubuntu 24.04.2、内核 6.8）：

| 内存 / 磁盘改动 | CRIU | Docker | Podman | checkpoint-lite | Hybrid（Podman + CRIU checkpoint） | AWS-VM |
|---|---|---|---|---|---|---|
| 0 GB / 0 GB | 0.060 | 0.416 | 0.835 | 0.418 | 1.657 | 353 |
| 1 GB / 0 GB | 0.760 | / | / | 1.079 | 9.921 | - |
| 2 GB / 0 GB | 1.445 | / | / | 1.757 | 18.154 | - |
| 0 GB / 1 GB | / | 5.097 | 7.935 | 2.499 | 14.735 | - |
| 0 GB / 2 GB | / | 6.915 | 12.914 | 4.622 | 26.648 | - |

- Neon：\"Neon's \"branching\" Postgres clones let developers fork a live logical database, yet each branch takes seconds to materialize\"。没有给具体秒数。
- 开放问题：fork 语义、外部副作用、原生 fork。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> Columbia：探索式恢复（arXiv 2510.05556） | Terminal-Bench 上关掉中间状态探索，成功率从 30.6% 掉到 3.4%

> Columbia 那篇（arXiv 2510.05556）把恢复分成三种：重放（重执行到达该状态的所有命令）、快照 / 恢复、回退（对每个操作预定义补偿操作）。回退在实践中不可行，因为很多操作不可逆。

> | CRIU（只有内存，不含文件） | 0.060 s | 1.445 s | 不支持 |
> | Docker commit（只有文件系统，丢内存） | 0.416 s | 不支持 | 5–7 s |
> | Podman + CRIU | — | — | 最高 12 s |
> | AWS 虚机快照 | 353 s | — | — |

> Neon 的 Postgres 分支能即时克隆，但 Columbia 那篇指出每个分支仍需数秒才可用。

## 是否一致
- 30.6%→3.4%：一致。条件被省略：这是 Terminal-Bench 的命令行任务、单一基准（文档的保留意见已写"单一基准"）。
- 三种恢复方式：一致。
- "回退在实践中不可行"：**措辞偏强**。原文是 "challenging" 和 "not good for general-purpose exploration"，不是"不可行"。
- CRIU、Docker、AWS 三行：数字一致。Docker 的磁盘列 5.097 / 6.915 写成"5–7 s"，可以接受。
- "Podman + CRIU：最高 12 s"：**数字有出入**。文档表里叫 "Podman + CRIU" 的机制对应原文的 Hybrid（Podman + CRIU checkpoint），表里是 1.657 / 9.921 / 18.154 / 14.735 / 26.648 s，最高 26.648 s。原文另有一个单独的 "Podman" 列（0.835 / 7.935 / 12.914 s），最高 12.914 s。"最高 12 s" 与任何一行都对不上。
- Neon "每个分支仍需数秒才可用"：一致（原文 "seconds to materialize"），原文没有具体数字。
- 表的列名"1–2 GiB 磁盘改动"下的 CRIU 行写"不支持"、Docker 的内存列写"不支持"：对应原文的 "/"，我的理解是"不适用"，原文没有解释 "/" 的含义。

## 我们如何解读
§2.3 的分级设计（L0–L5）和"虚机快照含内存所以快"的论证不依赖那几个有出入的格子。但表是要给工程同学看的，应改成原文的数：Hybrid 行 1.657 / 9.921 / 18.154，磁盘改动下 14.7–26.6 s。回退那句改成"原文认为回退对通用探索不合适，因为很多系统操作不可逆"。"最高 12 s" 低估了容器整机恢复的成本，会让 L2 / L3 的耗时预期偏乐观。

## 保留意见
- 这是 4 页的 position 短文，表 1 没有给试验次数、方差和测量方法细节。
- 30.6%→3.4% 是在特定 agent 和预算下测的，原文没有在这 4 页里展开设置，我没有核对附录。
- "Neon 需要数秒"是作者引用 [10]（Neon 的 GitHub 仓库）的概括，不是他们测的。
