# 文档勘误：两份规划文档里的引用核对

核对范围：`docs/rsi-harness-plan.md` 和 `docs/telecom-nlq-and-vm-sandbox.md` 里所有带数字或带出处的对外引用。来源卡片在 `../lit/`，索引见 `../lit/README.md`。访问日期 2026-11-28。所有数字都是原作者报告的，我们没有复现任何一项。

## 总览

共核对 38 个来源（37 个被文档直接引用，1 个补充来源）。

| 状态 | 数量 |
|---|---|
| 一致 | 17 |
| 一致，但省略了原文的条件 | 6 |
| 有出入（数字、措辞或出处） | 11 |
| 无法核实 | 3 |
| 补充来源 | 1 |

有出入的 11 个里有 3 个是事实性错误，需要改；其余是数字过时、措辞比原文强、或把我们的推断写成了原文的发现。下面按优先级排。

## 一、必须改（事实性错误）

### 1. Firecracker "约 28ms" 被归到 NSDI'20 论文

- **位置**：`docs/telecom-nlq-and-vm-sandbox.md` §2.3 末尾一段；§2.6 选型表"快照恢复"一格。
- **问题**：NSDI'20 论文全文里 "snapshot" 和 "mmap" 各出现 0 次，没有任何快照恢复的测量。论文的数是**启动**到应用代码 < 125 ms、内存开销 < 5 MB。28 ms 来自实践者博客（dev.to，2026-03-16，个人开发机 AMD Ryzen 7、约 512 MB 虚机、含 vsock 重连），mmap 按需分页的机制来自 Firecracker 官方文档，文档只说 "very fast"、不给毫秒数。
- **改为**（§2.3）：

  > Firecracker 的 NSDI'20 论文报告的是启动到应用代码 <125ms、内存开销 <5MiB，没有测快照恢复。快照恢复的机制（mmap 内存文件、按需分页）来自官方文档，官方不给毫秒数；实践者博客报告端到端约 28ms（个人开发机、约 512MB 虚机、含 vsock 重连，无独立复现）。官方要求快照在相同的软件和硬件配置上恢复，只有"相同机型、更新的主机内核"这一个有限例外，且明确不保证；恢复后客体的网络连接不保证保留。

- **改为**（§2.6 表格"快照恢复"一行，Firecracker 格）：

  > 论文报告启动 <125ms；官方文档称恢复用 mmap 按需加载、不给毫秒数；实践者报告约 28ms（无独立复现）。要求同 CPU 型号、同内核

- **证据**：`firecracker-nsdi20.md`、`firecracker-snapshot-docs.md`、`firecracker-28ms-practitioner-blogs.md`。
- **说明**：这句错误的来源很可能就是 §2.6 另一格引用的那篇 microVM 博客，它把两件事写在了一句话里。

### 2. "RELAI 的标题" 不是标题

- **位置**：`docs/rsi-harness-plan.md` C5 第一个要点。
- **问题**："Three models. Three failure modes. Three different fixes." 是博客正文里的一行。博客标题是 "Harness Optimization Brought Open-Weight Agents to Frontier Performance at 3% of the Inference Cost"。
- **改为**：

  > - **演化维度**：RELAI 的报告里，三个开放权重模型各有各的失败模式，最后学出三套不同的 harness（"Three models. Three failure modes. Three different fixes."，RELAI 博客 2026-09）。没有证据支持"通用更好的 prompt"。

- **证据**：`relai-blog-openweight.md`。

### 3. Adaptive-GEPA 被标成"模型路由"

- **位置**：`docs/rsi-harness-plan.md` C3 "维度一"表格第 3 行。
- **问题**：Adaptive-GEPA 路由的是**专门化的 harness 程序**，模型始终是 Qwen3-8B。它不是模型路由的代表方法，放在"模型路由"一行是误标。另外它是单 seed（43）、反思模型是 GPT-5.5。
- **改为**（二选一）：

  > | harness 路由 | 路由器 + 专家 harness 程序 | Adaptive-GEPA（按请求分给不同的 harness，模型不变） | Qwen3-8B：52.6→70.6，GEPA 整程序版 62.5；单 seed，反思模型 GPT-5.5（2609.38762） |

  或保留"模型路由"一行但换成真实来源：

  > | 模型路由 | 步级路由，以 harness 状态为条件 | Harness-Native agentic routing（2607.11399，仅读摘要，无数字） | — |

- **证据**：`adaptive-gepa-2609.38762.md`、`agentic-routing-2607.11399.md`。
- **连带**：R3 里"把 Adaptive-GEPA 的'路由器 + 专家库'思路用到组件归因上"可以保留，但要知道原文作者说路由器学到的是"任务划分"而不是"哪个专家最强"。

## 二、应该改（数字、措辞或出处与原文有出入）

### 4. AgentENV "单节点可 fork 16 个子沙箱" 已过时

- **位置**：`docs/rsi-harness-plan.md` C6 第一段。
- **问题**："16" 是 v0.1.2 官方文档的数（"up to 16 child sandboxes on the same node"），发布时写是对的；当前 main 分支的文档写的是单次 fork 请求 `count` 最小 1、**最大 100**，README 里没有这个数。两者都是接口上限，不是实测容量，而且会随版本变。另外"<50ms"是"启动或恢复"，不是 fork 的耗时；官方博客给的 fork 延迟是另一组数。AgentENV 是清华 MADSys 实验室和月之暗面**联合**开源。
- **改为**：

  > 业界已经收敛到 one-sandbox-per-rollout，关键能力是**快照、恢复、fork**。清华 MADSys 和月之暗面联合开源的 AgentENV（Firecracker microVM，E2B 兼容 API）自述启动或恢复 <50ms；官方博客给的数是恢复最低 49ms、建快照 133ms、并发 fan-out 时每个子环境摊销 fork 延迟 122ms。这些数字是项目自报、无独立复现，需要我们自己测。

- **证据**：`agentenv-readme.md`、`agentenv-kvcache-blog.md`。
- **说明**：原文"项目自报、无独立复现"这句标注是对的，保留。

### 5. "Podman + CRIU 最高 12 s" 和原文表格对不上

- **位置**：`docs/telecom-nlq-and-vm-sandbox.md` §2.3 恢复路径表第 3 行。
- **问题**：原文表 1 里叫 "Hybrid (Podman + CRIU checkpoint)" 的是 1.657 / 9.921 / 18.154 / 14.735 / 26.648 s，最高 26.648 s。单独的 "Podman" 列是 0.835 / 7.935 / 12.914 s。"最高 12 s" 和哪一行都对不上，而且低估了带磁盘改动的恢复成本。
- **改为**：

  > | Hybrid（Podman + CRIU checkpoint） | 1.657 s | 9.921 s | 14.7–26.6 s |

  如需保留单独的 Podman 行：

  > | Podman（只有文件系统） | 0.835 s | — | 7.9–12.9 s |

- **证据**：`columbia-exploration-2510.05556.md`。

### 6. "回退在实践中不可行" 比原文强

- **位置**：`docs/telecom-nlq-and-vm-sandbox.md` §2.3 第一段。
- **问题**：原文是 "challenging" 和 "not good for general-purpose exploration"。
- **改为**：

  > 回退在实践中很有挑战、不适合通用探索，因为很多系统操作不可逆（文件删除、网络 I/O、时间敏感操作）。

- **证据**：同上。

### 7. RELAI-VCL 的结论被写成了定论

- **位置**：`docs/rsi-harness-plan.md` §0 表第 4 行；C4 表下一行"作者结论"。
- **问题**：论文原话是 "tied to this specific protocol and task population, not as a general law"。"只有……才会叠加"是配套博客里的说法。条件被省略：22 个任务（12 + 10）、每题只跑 2 次（1 次试验 = 2.3 个百分点）、没有置信区间；GEPA 只跑了 prompt-only 变体（GEPA-code 被排除）；GEPA 低于基线只差 1 次试验；厂商技术报告。
- **改为**（C4）：

  > 作者结论：在这套协议和这批任务上，只有带回归控制的 RELAI-VCL 三轮都在涨；作者自己说明这是与本协议绑定的证据性结论，不是一般规律。对我们的含义：

- **改为**（§0 第 4 行）：

  > | 4 | "多轮" | 多轮不等于增益可叠加。RELAI 的评测里（22 题、每题 2 次、无置信区间）GEPA 优化一轮后在新任务上比未优化基线低 2.3 个百分点，相当于 1 次试验。多轮是一个持续学习问题，需要回归门禁。 |

- **证据**：`relai-vcl-2607.14004.md`。

### 8. Claw-Eval "漏 44%" 的分母没写

- **位置**：`docs/rsi-harness-plan.md` C2 第一个要点；R1 "难在哪"。
- **问题**：44% 是 27 条里的 12 条，只在 5 个模型上统计；14 个模型上的对应数字是 38.5%，95% 区间 [29.4%, 48.5%]。R1 又重复引用了一次，读者会当成稳定比例。
- **改为**（C2）：

  > - 只看对话轨迹的 LLM 评审会漏掉 27 条安全违规里的 12 条（5 个模型；14 个模型上为 38.5%）；只给评审加审计日志没有帮助，执行确定性检查才抓得到（Claw-Eval，arXiv 2604.06132）。

- **改为**（R1）：

  > - **难在哪**：企业任务没有单元测试。LLM 评审单独用不可靠（Claw-Eval：27 条安全违规漏 12 条），且评审器本身可能被演化过程钻空子。

- **证据**：`claw-eval-2604.06132.md`。

### 9. hacker-fixer "62%→0%" 只在 KernelBench 上成立

- **位置**：`docs/rsi-harness-plan.md` R1 "现在"；`docs/telecom-nlq-and-vm-sandbox.md` §1.6 第二条。
- **问题**：62%→0% 的条件是：KernelBench、对已公开 exploit 的 held-out 语料、完整配置。同一篇里 Terminal Bench 上只到 50%→39%（有记录的 exploit）和 39%→17%（无提示）。"弱 agent 防住强攻击者"的 0% 也只在 KernelBench 上，Terminal Bench 上是 39%→17%。
- **改为**（R1）：

  > - **现在**：hacker-fixer 循环自动加固评分器，KernelBench 上对已公开 exploit 的攻击成功率 62%→0%，但 Terminal Bench 上只到 39%→17%；fork 内评审。

- **改为**（§1.6）：

  > ……hacker-fixer 那篇报告过，循环里用较弱的 agent 在 KernelBench 上也能防住较强的攻击者，但在 Terminal Bench 上只把攻击成功率从 39% 压到 17%，这是个正面信号，但不是保证。

- **证据**：`hacker-fixer-2606.08960.md`。

### 10. BenchShield "准确率 96%" 的口径

- **位置**：`docs/rsi-harness-plan.md` C6 隔离分级那一段末尾。
- **问题**：96% 是**给出裁决的 87.5% 单元**上的准确率（144 个可运行单元，12.5% 弃权），任务是"归因"。不是全部单元上的检测准确率。
- **改为**：

  > ……BenchShield 报告仅凭基础设施侧证据做归因，在给出裁决的单元上准确率 96%（覆盖率 87.5%，其余弃权），而只让 LLM 看轨迹是 36%（2609.11028）。

- **证据**：`benchshield-2609.11028.md`。

### 11. Spider 2.0 的难点归因里有我们的推断

- **位置**：`docs/telecom-nlq-and-vm-sandbox.md` §1.2 第一段。
- **问题**：原文列的难点是：超大 schema 关联、SQL 方言、嵌套查询规划、利用外部文档和理解项目级代码库。"噪声文档、未记录的语义"不是原文的措辞，全文里没有对应表述。
- **改为**：

  > 差距来自超大 schema（lite 子集平均每库 755 列以上）、SQL 方言、嵌套查询规划、要读外部文档和项目代码库。我们的判断是电信问数还有类似的特点，而且多了厂商私有词汇和数据不能出场。

- **证据**：`spider2-2411.07763.md`。

### 12. "真实工单" 在两篇摘要里都找不到

- **位置**：`docs/telecom-nlq-and-vm-sandbox.md` §1.3 表第 4 行。
- **问题**：CTBench 和 FaulT-Bench 的摘要都没有说工单来自真实生产。FaulT-Bench 是合成的 200 个场景，72 条错误前提工单是改写出来的。"仿真网络"只有 FaulT-Bench 明确写了（Kathará）；CTBench 摘要无法核实。两篇都只读了摘要。
- **改为**：

  > | 电信 agent 基准：CTBench（2608.12002）、FaulT-Bench（2608.27021） | 评根因排查类 agent：CTBench 评 RCA 和路径恢复；FaulT-Bench 用 Kathará 仿真和不可靠的用户工单，发现 agent 在"网络正常、工单错误"时倾向于硬凑一个根因 | 电信方向公开基准集中在**根因排查**，做**问数**的公开基准我没有找到 | 两篇都只读了摘要；排查（RCA）和问数是两类任务，但共享数据、口径和拓扑 |

- **证据**：`ctbench-2608.12002.md`、`fault-bench-2608.27021.md`。
- **说明**："没有找到问数基准"是文档作者的检索结论；我做了一次网络检索，也没找到公开基准，只有一篇阿尔托大学的学位论文用 10 道手工题做实验。建议在文档里标上检索时间。

## 三、建议改（补条件、补出处）

### 13. RSI 综述那句没有出处，措辞偏强

- **位置**：`docs/rsi-harness-plan.md` C1 第一段末句。
- **问题**："没有模型能力自身的闭环"是全称否定，原文说的是"当前证据最强的是有界的、组件级的改进，改进机制自身的适应仍然少见"。我按内容判断它指向 arXiv 2609.11873，但文档没写编号，需要作者确认。
- **改为**：

  > ……有综述专门梳理过（arXiv 2609.11873）：关键不是"AI 有没有参与 AI 开发"，而是"围绕系统自身的改进回路有多少是内生于系统的"；现有证据最强的是有界的、组件级改进，改进机制自身的适应仍然少见。

- **证据**：`rsi-survey-2609.11873.md`。

### 14. DGM 的两个条件

- **位置**：`docs/rsi-harness-plan.md` C1 第一段；R6 "难在哪"。
- **问题**：20.0→50.0 是 SWE-bench Verified 的 **200 题子集**；单次运行约 **22,000 美元**。只说"两周"低估了门槛。
- **改为**（C1）：

  > Darwin Gödel Machine 把 SWE-bench Verified（200 题子集）从 20.0% 提到 50.0%，但提出修改的模型是冻结的，一轮 80 次迭代约两周、约 2.2 万美元；……

- **改为**（R6）：

  > - **难在哪**：DGM 一轮两周、约 2.2 万美元。客户预算有限。

- **证据**：`dgm-2505.22954.md`。

### 15. RELAI 开放权重报告的三个条件

- **位置**：`docs/rsi-harness-plan.md` C1 第二个要点。
- **问题**：13.3%→38.7% 是三个模型在 100 题上的平均，**包含 20 个学习任务**；厂商自评；单基准；没有试验次数和区间。MiMo 的总成本反而涨了 36%。
- **改为**：

  > - 平台的价值主张是：**不训练模型，把垂域 agent 的软件层优化到位**。RELAI 的报告（厂商自评）是开放权重模型经 harness 优化后在 AutomationBench finance 100 题上从 13.3% 到 38.7% 通过率、推理成本降 51%（三模型平均，含 20 个学习任务，另 80 个保留任务上从 8%–20% 到 30%–45%），没有报告试验次数。

- **证据**：`relai-blog-openweight.md`。

### 16. MoMHa "优于两阶段" 的幅度

- **位置**：`docs/rsi-harness-plan.md` C3 表"多目标权衡"行。
- **问题**：联合比两阶段只高 2.7 个百分点（0.611 对 0.584），每个样本少 95 个 token。
- **改为**：

  > | 多目标权衡 | 同上 | MoMHa 联合奖励 | 准确率 / 安全 / token 三目标，略优于两阶段（+2.7 个百分点，更省 token；2609.30967） |

- **证据**：`momha-2609.30967.md`。

### 17. §2.4 的 SOCI 和"各自的格式"

- **位置**：`docs/telecom-nlq-and-vm-sandbox.md` §2.4 "按需加载"一条。
- **问题**：三个都要在节点上装 snapshotter，这句对。但"各自的格式"对 SOCI 不成立：SOCI 的卖点正是对标准 OCI 镜像懒加载、不做构建时转换。
- **改为**：

  > - **按需加载**是优化镜像分发的手段，不解决编译。eStargz、Nydus、SOCI 都需要在节点上装 snapshotter；eStargz 和 Nydus 还要求镜像转成各自格式，SOCI 可以直接用于标准 OCI 镜像。……

- **证据**：`stargz-snapshotter-readme.md`、`nydus-readme.md`、`soci-snapshotter-readme.md`。

### 18. §2.6 选型表里的三个弱来源

- **位置**：`docs/telecom-nlq-and-vm-sandbox.md` §2.6 表格。
- **问题**：Firecracker "5 个设备"（NSDI'20 列了四类，当前 README 更多）、Cloud Hypervisor "启动慢几十毫秒"和"嵌套 KVM"，都只有一篇个人博客一个来源；Cloud Hypervisor README 里没有嵌套虚拟化，也没有启动时间。
- **改为**（在表格下方加一行）：

  > 表里 Firecracker 的 125ms 和 <5MiB 来自 NSDI'20 论文；VFIO、热插拔、"同硬件才能恢复"来自两个项目的官方文档；"5 个设备""慢几十毫秒""嵌套 KVM"只见于一篇个人博客（emirb.github.io，2026-03），未注明来源，M0 探测时顺手实测。

- **证据**：`cloud-hypervisor-readme.md`、`microvm-2026-blog.md`。

## 四、核对无误、可以放心引用的

以下引用的数字和条件都能在原文对上，不改：

- GEPA：比 GRPO 平均高 6%、最高 20%，rollout 少至 1/35（仅读摘要；"ICLR 2026 oral"来自 arXiv Comments 栏）。
- AlphaEvolve："1% reduction in Gemini's overall training time"、evaluation cascade、"模型不动、搜索程序"。
- 未挣得的通过：24%→73%、"描述性、未归一"的限定写得很规范。
- Columbia fork 内评审：92% 对 43%，文档写的是"给出裁决"，没有误写成准确率。
- ActiveSaddler：GAIA2 +4.4、Terminal-Bench 2.0 +7.5，"同样的优化器"这个对照条件写对了。
- Harness 内路由 2607.11399：步级、以 harness 状态为条件（仅读摘要）。
- Scale AgentEnv：Environment Card + Agent Card。注意 Scale 的卡描述的是工具接口，我们 C7 的"环境卡"描述的是初始状态，"对齐"只能对齐外壳。
- τ-bench：pass^k 定义、τ-retail ">60%"、"pass^8 <25%"。提醒：电信文档 §1.5 把 pass^k 当"答案是否相同"来用，口径比原文的"每次都成功"更严，要自己定义。
- 演化安全 2609.31186：两个开放问题的名称和内容都对。
- dbt 语义层基准：全部数字和三条保留意见都对，是两份文档里引用条件最完整的一处。
- SEKA-FT：0.942 / 0.256 / 0.126 和三条保留意见都对（补充：另一个数据集 TelecomTS 上是 0.647）。
- EnvBench / Multi-Docker-Eval / EnvAgent：三篇的主题概括对（均仅读摘要；EnvBench 最好 6.69% / 29.47%，Multi-Docker-Eval F2P 最高 37.7%）。
- Nix：官方页面原话"builds may still leak timestamps"。
- Stargz、Nydus：都要在节点上装 snapshotter。
- 2510.05556 的 30.6%→3.4%、CRIU 行、Docker 行、AWS 353 s、Neon "数秒"。
- Firecracker 官方文档："相同软硬件配置才能恢复"、"恢复后网络连接不保证保留"、< 5 MiB（1 vCPU / 128 MiB 配置下 VMM 线程的开销）。

## 五、读取深度提醒

只读了摘要的来源有 7 个：2507.19457、2607.11399、2503.14443、2512.06915、2611.23258、2608.12002、2608.27021。这些卡片的"是否一致"只对到摘要一级，正文里的细节没有核对。

没有访问失败的来源。AgentENV 的文档站是前端渲染的，改用 GitHub raw 文件读取。
