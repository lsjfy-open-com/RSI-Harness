# Firecracker 官方文档：快照机制、恢复限制与指标口径

## 来源
- URL：
  - https://github.com/firecracker-microvm/firecracker/blob/main/docs/snapshotting/snapshot-support.md
  - https://github.com/firecracker-microvm/firecracker/blob/main/SPECIFICATION.md （文件在仓库根目录，不是 docs/ 下）
  - https://github.com/firecracker-microvm/firecracker/blob/main/README.md
- 访问日期：2026-11-28
- 读取深度：全文（三个文件均读自 raw.githubusercontent.com 的 main 分支；SPECIFICATION.md 和 snapshot-support.md 按关键词定位读了相关段落）

## 原文报告了什么
- 恢复机制：\"instead of loading at resume time the full contents from file to memory, Firecracker creates a MAP_PRIVATE mapping of the memory file, resulting in runtime on-demand loading of memory pages. Any subsequent memory writes go to a copy-on-write anonymous memory mapping. This has the advantage of very fast snapshot loading times\"。**没有给毫秒数。**
- 恢复环境限制：\"Snapshots must be resumed on an software and hardware configuration which is identical to what they were generated on.\" 例外是有限情况：相同硬件、更新的主机内核，\"we do not provide any guarantees on this setup (and do not recommend doing this in production)\"，并给了一张兼容表（如 m5n / m6i / m6a 金属实例上 5.10 → 6.1）。
- 网络连接：\"Guest network connectivity is not guaranteed to be preserved after resume.\" 从别的进程恢复的快照会有网络和 vsock 丢包；快照时打开的 vsock 连接会被关闭。
- SPECIFICATION.md 的指标口径：VMM 线程内存开销 `<= 5 MiB`（条件是 1 vCPU、128 MiB 内存；负载和配置都会让开销超过 5 MiB，且不含 MMDS）；`<= 125 ms` 是从收到 InstanceStart 到客体内 `/sbin/init` 启动，测量时关闭 serial、用最小内核和 rootfs。
- README：Firecracker "has a minimalist design. It excludes unnecessary devices and guest-facing functionality"。README 当前列出的设备包括块设备、网络、vsock、entropy、pmem、balloon、串口等。
- 以上均为项目自述，我们没有复现。

## 我们文档里的引用
> Firecracker 官方要求快照只能在相同 CPU 型号和内核版本的主机上恢复。

> **快照里不要带打开的连接**。快照恢复后，原来的 TCP 连接序号和令牌在数据库那头是失效的。agent 要在恢复之后才连库，或者由虚机外的代理持有连接。

> | 设备 | 极简，5 个；无 GPU 直通、无嵌套虚拟化 |

> microVM 自身开销很小（<5MiB）

## 是否一致
- "相同 CPU 型号和内核版本"：一致，条件被省略。官方留了一个"相同硬件、更新主机内核"的例外，但明确说不保证、不建议生产使用。对我们的影响是：集群里机型不一时，每个机型要各自维护一套快照。
- "快照里不要带打开的连接"：一致，且有官方文档支撑（连接状态不保证保留）。"序号和令牌失效"的原因是我们自己的解释，文档没写。
- "5 个设备"：**无法从官方文档核实**。这个数来自 2026 年的一篇博客（见 `microvm-2026-blog.md`）；NSDI'20 论文列了四类，当前 README 列的更多。
- "< 5 MiB"：一致，条件被省略（1 vCPU / 128 MiB 配置下 VMM 线程的开销，不是整台虚机的开销）。文档后面那句"每台几百 MB 起"已经把这点说清了。

## 我们如何解读
这是 §2.3、§2.6 里几条工程约束的真正出处，内容都成立。要改的是引用对象：把"NSDI'20 论文"换成"官方文档"，并补上"同机型分快照池"这个运维含义。

## 保留意见
- 文档读的是 main 分支，具体版本的行为以发布版为准。
- "恢复很快"在官方文档里只是定性描述；cgroups v1 下恢复延迟会明显变高，官方建议用 v2。
- 增量快照（diff snapshot）在文档里标为 developer preview。
