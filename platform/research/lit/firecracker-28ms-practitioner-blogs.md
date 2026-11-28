# Firecracker 恢复"约 28 ms"的实际出处 — 实践者博客

## 来源
- URL：
  - https://dev.to/adwitiya/how-i-built-sandboxes-that-boot-in-28ms-using-firecracker-snapshots-i0k （Adwitiya Trivedi，2026-03-16，全文）
  - https://idlemodels.com/posts/how-firecracker-snapshot-restore-works-for-ai-agent-vms （Dmitri Voloshyn，2026-10-09，更新于 2026-11-16，全文）
- 访问日期：2026-11-28
- 读取深度：全文（两篇）；另通过搜索结果看到 sandboxdeployment.com、stacyos.xyz 等多个站点转载同一组分解数字，未逐一读全文

## 原文报告了什么
- dev.to：作者给自己的项目 ForgeVM 写的实践记录。快照恢复 "~28ms"，分解为"~5ms Firecracker process startup, ~8ms mmap the memory snapshot file, ~10ms restore CPU and device state, ~5ms vsock reconnection and ready signal"。测量环境是"Some benchmarks from my development machine (AMD Ryzen 7, 32GB RAM, NVMe SSD)"。文中按 512 MB 一台估算内存。冷启动约 1.1 s。
- idlemodels.com：复述了同一组分解数字（5 + 8 + 10 + 5 ≈ 28 ms），并发三次恢复为 28 / 29 / 33 ms。没有说明硬件。
- 两篇都不是 AWS 官方材料，也没有给出试验次数和分布。
- 以上均为作者自述，我们没有复现。

## 我们文档里的引用
> Firecracker 快照恢复在 NSDI'20 论文里是约 28ms（通过 mmap 内存文件、按需分页）。

## 是否一致
- 数字本身能在实践者材料里找到，但**出处写错了**：不是 NSDI'20 论文。
- "通过 mmap 内存文件、按需分页"：机制描述正确，但出处是 Firecracker 官方文档，不是这两篇博客，也不是论文。
- 28 ms 是端到端的"进程启动 + 恢复 + vsock 重连 + 就绪信号"，包含 vsock 重连，不含网络配置；和 AgentENV 博客口径的"恢复 49 ms"不能直接比。

## 我们如何解读
这个数可以当量级参考用，不能当测量结果引用。建议改成"实践者报告约 28 ms（个人开发机、约 512 MB 虚机、含 vsock 重连，无独立复现）"。§2.3 的 L2 写的是"0.1–数秒"，和这个量级不冲突。

## 保留意见
- 两篇里数字完全相同的分解，后一篇很可能是沿用前一篇，不是独立测量。
- 28 ms 不包括 rootfs 准备、网络配置和探针验证；加上这些之后的数字（有第三方博客报 p50 约 179 ms 的完整创建流水线）我读到的是搜索摘要，未读全文，不作为依据。
- 我们的场景里虚机内嵌数据库客户端、内存更大，mmap 之外的缺页开销会在首次访问时出现，恢复延迟不能代表"可服务"延迟。
