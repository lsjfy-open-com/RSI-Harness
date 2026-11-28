# Cloud Hypervisor — GitHub README

## 来源
- URL：https://github.com/cloud-hypervisor/cloud-hypervisor （README 读自 raw.githubusercontent.com 的 main 分支；另看了仓库首页渲染出的 README "Status" 一节）
- 访问日期：2026-11-28
- 读取深度：全文（README）
- 背景：Intel / Microsoft 主导的项目，和 Firecracker 共享 rust-vmm 生态的很多 crate。

## 原文报告了什么
- 特性列表：运行在 KVM 或 Microsoft Hypervisor (MSHV) 上；\"CPU, memory, PCI hotplug\"；\"hotplug of CPUs, passthrough devices (VFIO), virtio-{net,block,pmem,fs,vsock} and memory resizing\"。
- 支持固件启动，可以跑 Windows 和 Linux 客体。
- 稳定性承诺：从 v54 起，往前两个大版本的快照 / 恢复和热迁移保证可用（不含实验特性）；**"reliable usage in a heterogeneous fleet need the use of a matching CPU profile, which are available since v55"**。
- 不保证跨版本的部分：vfio-user、vDPA 设备；快照 / 恢复和迁移中的 CPU profiles、postcopy。
- README 没有给启动时间或恢复时间。
- 以上为项目自述，我们未复现（没有安装和测试）。

## 我们文档里的引用
> | 快照恢复 | 最快，约 28ms 量级；要求同 CPU 型号、同内核 | 同源技术栈，启动慢几十毫秒 |

> | 设备 | 极简，5 个；无 GPU 直通、无嵌套虚拟化 | 有 VFIO 直通、嵌套 KVM、热插拔 |

## 是否一致
- "同源技术栈"：一致（都是 rust-vmm crate 的消费者）。
- "启动慢几十毫秒"：**README 无法核实**。这个说法来自一篇第三方博客（见 `microvm-2026-blog.md`），博客没有给出来源。
- "有 VFIO 直通、热插拔"：一致。
- "嵌套 KVM"：**README 无法核实**。README 的特性列表里没有嵌套虚拟化；同样只有那篇博客说了 "--cpus nested=on added last December 2025"。我尝试取仓库的 `docs/nested-virt.md`，返回 404。

## 我们如何解读
选型表里 Cloud Hypervisor 一列，VFIO 和热插拔有官方文档支撑，可以保留；"慢几十毫秒"和"嵌套 KVM"两个说法只有博客一个来源。§2.6 末尾已经写了"这是待验证的判断"，但表格里的格子读起来像事实。建议给这两格标来源，或在 M0 探测时顺手实测。README 里有一条对选型更实用的信息：异构机型集群要用匹配的 CPU profile 才能可靠地做快照 / 恢复，这和 Firecracker 的"同硬件"限制是同一类问题。

## 保留意见
- "慢几十毫秒"即使属实，也是在博客作者未说明的配置下；启动时间和客体内核、是否走固件启动关系很大。
- Cloud Hypervisor 的定位是通用云负载 VMM，攻击面比 Firecracker 大，文档表格没有体现这一点。
- 没有读到任何官方给出的恢复延迟数字。
