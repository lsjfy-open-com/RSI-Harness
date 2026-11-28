# SOCI Snapshotter — GitHub README

## 来源
- URL：https://github.com/awslabs/soci-snapshotter （README 读自 raw.githubusercontent.com 的 main 分支）
- 访问日期：2026-11-28
- 读取深度：全文（README）

## 原文报告了什么
- 定位：\"SOCI Snapshotter is a containerd snapshotter plugin. It enables standard OCI images to be lazily loaded without requiring a build-time conversion step.\"
- 设计动机：已有的按需加载方案都要在构建时把镜像转成新格式，这对不愿改 CI/CD 流水线、不想维护两份镜像的开发者是负担，还会让针对原镜像的签名失效。
- README 后面的说明：SOCI Index Manifest v2 **引入了**构建时转换步骤（文档把它作为对 v1 缺点的改进）。
- 安装：作为一个 systemd 单元安装。
- 以上为项目自述（AWS 自家的开源项目），我们未复现（没有安装和测试）。

## 我们文档里的引用
> eStargz、Nydus、SOCI 都需要在节点上装 snapshotter，并有各自的格式和运行时前提。

## 是否一致
- "需要在节点上装 snapshotter"：一致（三个都要）。
- "并有各自的格式"：对 eStargz 和 Nydus 成立，对 **SOCI 的 v1 路径不成立**。SOCI 的卖点恰恰是不转换镜像、直接对标准 OCI 镜像懒加载，只额外生成一个索引。v2 索引才引入构建时转换。

## 我们如何解读
把三者并列成"各有格式"对 SOCI 不够准确。对我们的含义其实值得多写一句：如果客户不想在镜像构建流水线里加转换步骤，SOCI 是三者里改动最小的一个。这句话本身是 §2.4 的一条次要说明，改成"都要在节点上装 snapshotter；eStargz 和 Nydus 还要求镜像转成各自格式，SOCI 可直接用于标准 OCI 镜像"即可。

## 保留意见
- 只读了 README，没有读 v2 索引的设计文档。
- "不转换"的代价是首次启动时要现场建索引或查询索引，延迟特征和另两者不同，README 首页没有给可比数字。
