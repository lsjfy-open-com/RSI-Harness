# "Your Container Is Not a Sandbox"：2026 年 microVM 隔离综述 — 个人博客

## 来源
- URL：https://emirb.github.io/blog/microvm-2026/
- 访问日期：2026-11-28
- 读取深度：全文
- 作者：Emir Beganović（Staff SRE at Booking.com，阿姆斯特丹），2026-03-27，25 分钟阅读量。个人博客，不代表 Booking.com；不是同行评审材料。

## 原文报告了什么
- Firecracker：启动约 125 ms、内存开销 < 5 MiB（沿用 NSDI'20 的数）；"A total of five emulated devices"。
- Firecracker 的取舍："No GPU passthrough. No CPU hotplugging. No nested virtualization."
- Cloud Hypervisor："nested KVM (--cpus nested=on added last December 2025), VFIO device passthrough (GPUs!), CPU/memory hotplugging, Windows guest support. The cost is a few dozen ms slower boot time and a slightly larger attack surface"。**"慢几十毫秒"没有给出来源或测量条件。**
- Fly.io："run Firecracker for standard workloads ... But they had to bring in Cloud Hypervisor for GPU Machines that need PCIe passthrough"。
- 关于延迟，博客自己把两件事连在一起写："The Firecracker NSDI'20 paper measured <125ms to boot a Linux kernel and start accepting API calls. With snapshot-restore, you can get to ~28ms." 前半句是论文的数，后半句不是——论文里没有快照恢复的测量。电信文档 §2.3 那句"NSDI'20 论文里是约 28ms"很可能就是从这句话来的。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> | 快照恢复 | 最快，约 28ms 量级；要求同 CPU 型号、同内核 | 同源技术栈，启动慢几十毫秒 |

> | 设备 | 极简，5 个；无 GPU 直通、无嵌套虚拟化 | 有 VFIO 直通、嵌套 KVM、热插拔 |

## 是否一致
- Firecracker "无 GPU 直通、无嵌套虚拟化"、Cloud Hypervisor "VFIO 直通、热插拔"、Fly.io 用 Cloud Hypervisor 跑 GPU 机型：都和博客一致，其中 VFIO 和热插拔另有官方 README 支撑。
- "5 个设备"：来自这篇博客。NSDI'20 论文列的是四类（virtio-net、virtio-block、serial、i8042），当前 README 列的设备更多。这个数随版本变，不宜写死。
- "启动慢几十毫秒"：只有这篇博客一个来源，属于**无法核实**。
- "约 28ms"：博客有这句话，但它把出处归给了 NSDI'20，而论文里没有，见 `firecracker-nsdi20.md`。

## 我们如何解读
§2.6 的三列对比在定性上是对的，适用场景的划分也合理。问题在于表格里混了三种来源强度的东西：论文测的数（125 ms）、官方文档的特性（VFIO、热插拔、同硬件恢复）、博客的未注明来源的说法（慢几十毫秒、嵌套 KVM、5 个设备）。建议表格下面加一行来源说明，或者把弱来源的格子改成"待实测"。

## 保留意见
- 博客是作者几个月调研的总结，事实密度高但基本没有引用到一手出处，适合做线索不适合做依据。
- 文中关于 Firecracker、Cloud Hypervisor 代码行数（约 8.3 万、10.6 万行）是作者用工具数的，口径不明。
- 博客写作时（2026-03）的 Firecracker 设备列表和现在可能又不同。
