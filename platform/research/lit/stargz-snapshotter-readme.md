# Stargz Snapshotter（eStargz）— GitHub README

## 来源
- URL：https://github.com/containerd/stargz-snapshotter （README 读自 raw.githubusercontent.com 的 main 分支）
- 访问日期：2026-11-28
- 读取深度：全文（README；未读 docs/INSTALL.md）

## 原文报告了什么
- 定位：\"an implementation of snapshotter which aims to solve this problem by *lazy pulling*\"——容器不必等镜像拉完就能启动，需要的块按需拉取。
- 格式：eStargz 格式基于 CRFS 的 stargz 镜像格式，附加运行时优化和内容校验。它兼容 OCI / Docker 镜像规范，可以推到标准 registry；在**不认识 eStargz 的运行时（包括 Docker）里仍然能跑**，只是没有按需加载。
- 基准对比里的 "legacy" 配置是 containerd 默认的 overlayfs snapshotter：containerd 要先拉完整镜像。
- 以上为项目自述，我们未复现（没有安装和测试）。

## 我们文档里的引用
> eStargz、Nydus、SOCI 都需要在节点上装 snapshotter，并有各自的格式和运行时前提。

## 是否一致
- eStargz 部分：一致。按需加载要节点上跑 stargz-snapshotter，并且镜像是 eStargz 格式。
- 条件补充：eStargz 格式镜像在不装 snapshotter 的运行时里也能当普通镜像用，这是它相对 Nydus 的一个便利。

## 我们如何解读
这句话是对的，而且它要表达的结论（按需加载不解决编译问题，且要动节点的 containerd 配置）比字面更重要。在电信客户现场，改节点配置需要走变更流程，这通常是比性能更硬的障碍，建议在正文里点一句。

## 保留意见
- 只读了 README，没有核对对内核、FUSE、containerd 版本的具体要求。
- 文档说的"虚机根镜像对应 OverlayBD / EROFS"这句我没有核实，不在本卡范围。
