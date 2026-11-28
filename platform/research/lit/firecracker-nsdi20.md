# Firecracker：轻量虚机监控器 — NSDI'20 论文

## 来源
- URL：https://www.usenix.org/conference/nsdi20/presentation/agache （论文 PDF：https://files.usenix.org/s3fs-public/cdn/nsdi20-paper-agache.pdf ；本次读取的是 2026-11-28 之前缓存到本地的同名 PDF，两个 URL 在本次访问时都返回 200）
- 访问日期：2026-11-28
- 读取深度：全文（PDF；重点读摘要、§3 设计、§4 设备、性能相关的段落）
- 题名：Firecracker: Lightweight Virtualization for Serverless Applications。作者 Alexandru Agache 等（AWS）。

## 原文报告了什么
- 摘要：\"memory overhead of less than 5MB per container, boots to application code in less than 125ms, and allows creation of up to 150 MicroVMs per second per host\"。
- 设备：网络和块设备用 virtio；另有 serial 和 i8042（PS/2 键盘控制器，部分实现）。论文里列的设备就这四类。
- 关于快照：我对全文做了关键词检索，**\"snapshot\" 和 \"mmap\" 在论文里出现 0 次**。论文没有任何快照恢复时间的测量，也没有描述按需分页的恢复机制。
- 以上均为作者自述（AWS 自报），我们没有复现。

## 我们文档里的引用
> Firecracker 快照恢复在 NSDI'20 论文里是约 28ms（通过 mmap 内存文件、按需分页）。

> | 快照恢复 | 最快，约 28ms 量级；要求同 CPU 型号、同内核 |

## 是否一致
- **数字有出入，且出处错误**。NSDI'20 论文里没有 28 ms，也没有 mmap 按需分页。论文的数是**启动**到应用代码 < 125 ms（注意是"启动"，不是"快照恢复"），内存开销 < 5 MB。
- 28 ms 这个数来自实践者博客，机制描述来自 Firecracker 官方文档，见 `firecracker-28ms-practitioner-blogs.md` 和 `firecracker-snapshot-docs.md`。
- "要求同 CPU 型号、同内核"：这条来自官方文档而不是论文，措辞大体对，但有例外，见 `firecracker-snapshot-docs.md`。

## 我们如何解读
把 28 ms 挂在 NSDI'20 上会让读者以为这是同行评审过的测量。实际它是个人开发机上的端到端数，而且每个部分都是"大约"。§2.6 选型表的结论（Firecracker 最快）不受影响，但数字应写成"论文报告启动 < 125 ms；官方文档称恢复用 mmap 按需加载、'very fast' 但不给数；实践者报告约 28 ms（开发机、小规格虚机，无独立复现）"。

## 保留意见
- < 125 ms 和 < 5 MB 的测量条件在 SPECIFICATION.md 里有明确限定（1 vCPU、128 MiB、关掉 serial、最小内核和 rootfs），不是任意配置都成立。
- 150 MicroVMs/s 是创建速率，不是恢复速率。
- 论文发表于 2020 年，当前实现的设备列表已经不同（见 Firecracker README 的 vsock、balloon、entropy 等）。
