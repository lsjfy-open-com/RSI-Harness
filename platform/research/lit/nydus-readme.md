# Nydus — GitHub README

## 来源
- URL：https://github.com/dragonflyoss/nydus （README 读自 raw.githubusercontent.com 的 master 分支）
- 访问日期：2026-11-28
- 读取深度：全文（README）

## 原文报告了什么
- 定位：Dragonfly 项目下的镜像加速服务，按需加载。README 的基准声称 Nydus 镜像在 containerd 上的冷启动显著快于 OCI 镜像，镜像越大差距越大。
- 运行时前提（README 生态表）：nerdctl "requires nydus snapshotter"；Docker / Moby 要"with containerd and nydus-snapshotter"；Kubernetes 走 CRI。配套组件有 nydusd（用户态守护进程，处理 fscache / FUSE 消息）、nydus-overlayfs（containerd 的 mount helper）。
- 文件系统：内核内的 EROFS 或 FUSE，配合 overlayfs 提供 POSIX 兼容。支持 runc、Kata 等运行时。
- 格式：Nydus 自有格式；兼容 OCI 镜像；对 eStargz 镜像提供原生支持。
- 以上为项目自述，我们未复现（没有安装和测试）。

## 我们文档里的引用
> eStargz、Nydus、SOCI 都需要在节点上装 snapshotter，并有各自的格式和运行时前提。

## 是否一致
Nydus 部分：一致，而且是三者里依赖最重的：snapshotter + 用户态守护进程 + 自有镜像格式。

## 我们如何解读
同 `stargz-snapshotter-readme.md`：这句话成立。Nydus 的表里明确写了"需要 nydus snapshotter"，可以直接引用。

## 保留意见
- 只读了 README。
- Nydus 的内核 fscache 路径对主机内核版本有要求，README 没有在首页写明，我没有查。
