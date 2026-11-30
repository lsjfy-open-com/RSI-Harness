# 集成者发现的跨模块问题

记录日期：2026-11-28。这里列的是**没有修**的问题：它们在别的模块的目录里，或者需要负责人判断。
修掉的见 `DECISIONS.md` 的 D39。状态板见 `STATUS.md`。

| # | 模块 | 问题 | 影响 | 状态 |
|---|---|---|---|---|
| 1 | optimizer | 子代失败时 `_fail` 只保留 `reason` 和异常的**类型名**，丢掉异常消息 | 模型不可达时，子代记录是 `evidence_error` / `EvidenceError`，真实原因（`model service unreachable: URLError`）不在报告里。命令行现在用 gateway 的调用计数补一句说明（D35），但报告本身仍然不知道原因 | 未修。可能是有意的（异常消息可能带任务数据），需要负责人判断：要么写入截断后的消息，要么给出更细的 `reason` 词表 |
| 2 | optimizer | 没有任何子代被评判的运行，状态仍是 `passed` | 字面上符合定义，但容易被读成"有结果"。命令行层面已用退出码 3 和 `freeze` 拒绝来兜底（D35） | 未修。是否增加一个状态词（如 `nothing_evaluated`）由负责人定 |
| 3 | sandbox | Firecracker 的 `prepare` 在部分失败路径上不归还模板虚机（`/actions/start` 之后失败、等待 Running 超时、pause/snapshot 失败、快照文件缺失） | 模板虚机可能一直占着主机资源。这段代码标"需节点验证"，从未运行过 | 未修。沙箱负责人已在 `sandbox-interface-request.md` 里写了修复思路，认为属于行为改动，没有在本轮做 |
| 4 | model | gateway 的 `usage()` 只计完成的调用数和重试次数，没有"最终失败的调用数" | 只能从"0 次完成、48 次重试"间接推出服务不可用 | 未修，优先级低 |
| 5 | workloads | 沙箱负责人在一次全量运行里看到 `test_questions.TestBuildTasks.test_template_properties` 偶发失败一次 | 之后单独跑 40 次、全量跑 12 次都没有复现。最可能是读到了正在编辑的文件 | 观察，未复现。若再出现，查有无依赖哈希顺序或进程内缓存的地方 |
| 6 | sandbox | `inventory.probe_host` 的 `kvm.present` 只看 `/dev/kvm` 在不在，没有"当前用户能不能打开"这一项 | 实测（2026-11-28，GitHub x86 runner）：`present = true`，但 runner 用户不在 `kvm` 组，打开设备是 `Permission denied`。按探测结果去申请 KVM 沙箱会失败，而报告说有 | 未修。建议加 `kvm.usable`（实际打开并调 `KVM_GET_API_VERSION`），取值 yes / no / `None`（没测） |
| 7 | sandbox | 快照身份摘要含 `cpu_model`，取的是 `/proc/cpuinfo` 里第一条 `model name` | 实测：同一 runner 标签的任务先后报 EPYC 9V45、9V74（11-28），EPYC 7763 和 **Intel Xeon 6975P-C**（11-30，`cloud-test-resources.md` §0）。也就是说托管 runner 之间身份摘要不同，**连厂商都会变**，快照不能跨任务复用；Intel 和 AMD 之间更不能。这是对的事实，不是 bug；但如果客户现场的宿主机也是混合机型，模板的适用范围要按机型分开 | 未修，需要设计判断：模板登记时是否按 `cpu_model` 分桶。节点验证时 Firecracker 的快照和恢复必须在同一个任务里做 |
| 8 | sandbox（RSI-Infra 侧） | v0.4.1 包里 `sandbox_platform.__version__` 是 `0.3.0` | 2026-11-30 节点检查的报告字段 `rsi_infra_package` 报 `0.3.0`，而 zip 文件名是 `..._v0.4.1_Compat_Upgrade.zip`（`incoming-v0.4.1/`）。版本字符串不能说明跑的是哪一版。处理：`node_docker.sh` 按 zip 的 sha256 钉住，报告同时记录 zip 来源；不改 RSI-Infra 的交付包（D01：新建 `platform/`，不在 zip 包上继续改） |

## 没有覆盖到的路径（测试通过 ≠ 跑过）

- `HttpChatClient.from_env` 在补回归测试之前没有任何调用者（D39）。同类风险：其他"需节点验证"的入口函数，可能也只被生产代码调用、没有被测试直接调用。
- `cli evolve` 只跑过"端点不可达"这一条路径，从没对真实模型服务运行过。
- 主机探测（`probe`、`probe_node.sh`）报告了 x86 runner 上 `kvm.present = true`、`nested = true`，这是对的；但同一个任务里 runner 用户打不开 `/dev/kvm`（不在 `kvm` 组），要免密 `sudo` 放开才行。两个探测都不表达"可用"。
- 托管 x86 runner 两次任务报的 CPU 机型不同（EPYC 9V45 和 9V74），而快照身份摘要含 `cpu_model`。跨任务复用快照在这里不成立，没有实测过恢复会不会被拒。
