# 云上测试资源：现状、分工与待验证项

日期：2026-11-28。起因：本机是 macOS arm64，无 Docker、无 KVM，资源有限，跑不了多容器。
§2 的条目来自厂商文档和搜索结果，**除 GitHub Actions（已在用，见 §0）外一个都没有实际开通过**，标"未验证"。

## 0. 实测：GitHub 托管 runner（2026-11-28，公开仓库 `lsjfy-open-com/RSI-Harness` 的 CI）

来源：`.github/workflows/ci.yml` 的 `node probe` 任务，同一提交在两种 runner 上各跑一次。
值来自任务日志，不是文档。

| 事实 | `ubuntu-latest`（x86） | `ubuntu-24.04-arm` |
|---|---|---|
| 内核 / 系统 | 7.0.0-1020-azure / Ubuntu 26.04.1 LTS | 7.0.0-1020-azure / Ubuntu 24.04.5 LTS |
| CPU / 核数 / 内存 | AMD EPYC（两次任务分别报 9V45 和 9V74，**机型随任务变**）/ 4 / 约 15.7 GB 可用 | ARM（`0x41`，`0xd49`）/ 4 / 约 15.5 GB 可用 |
| 2026-11-30 补充的 CPU 机型（`/proc/cpuinfo` 的 `model name`） | 三次任务分别是 **AMD EPYC 7763**（01:47 的两次）和 **Intel Xeon 6975P-C**（01:55）。**不只是型号，厂商也会变**。Intel 那次：`vmx`、`kvm_intel` 的 `nested` 为 Y、`sudo` 之后 `KVM_GET_API_VERSION` = 12 | 不适用 |
| Docker | 有（客户端 29.4.2）。**2026-11-30 启动过容器**：见 §0.1 | 有（客户端 28.0.4）。**没有启动过任何容器** |
| `/dev/kvm` | 存在，`root:kvm` 0660；`kvm_amd` 的 `nested` 参数为 1 | 不存在；无 `vmx`/`svm` 标志 |
| runner 用户能否打开 `/dev/kvm` | **不能**（不在 `kvm` 组，`Permission denied`） | 不适用 |
| 免密 `sudo` | 有 | 有 |
| `sudo chmod a+rw /dev/kvm` 之后 | **能打开，`KVM_GET_API_VERSION` = 12** | 不适用 |
| QEMU / Firecracker | 都没装 | 都没装 |
| 存储快照 | reflink、ZFS、btrfs 都没有；LVM thin 未知 | 同左 |
| overlay 内核模块 | 有 | 有 |

解读：

- **x86 runner 具备跑 KVM 虚机的硬件和内核条件**，但默认权限不够，要在任务里用 `sudo` 放开设备。这是非官方支持的做法，GitHub 可以随时改。
- **这只证明设备能打开。** 没有装 Firecracker，没有启动过虚机，没有做快照恢复。§2.8 的实测问题一个都还没答。
- **arm runner 不能跑 KVM 虚机**，只能做 Docker 和单元测试。
- **x86 runner 的 CPU 机型在不同任务之间会变**（9V45 和 9V74）。快照身份摘要里含 `cpu_model`，所以在一个任务里做的快照，不能指望在另一个任务里恢复；Firecracker 的快照和恢复要在同一个任务内完成。
- 单元测试在两种 runner 上都通过（2026-11-30：两种都是 594 个，`Ran 594 tests` 在两个 unit 任务的日志里）。这是代码第一次在 Linux 上执行。

### 0.1 实测：Docker provider 在 x86 托管 runner 上（2026-11-30）

来源：同一仓库 CI 的 `node check - Docker provider (ubuntu-latest)` 任务，run `46336909166`，job `141579233722`。
负载是 `rsi_harness/node/docker_check.py`，对真实的 RSI-Infra v0.4.1 `Platform`（zip 按 sha256 钉住）和 runner 自带的 Docker 守护进程运行。
客体镜像 `python:3.12-slim-bookworm` + `rsi_harness` + 一份小型合成数据库（`recipes/guest/Dockerfile`）。
**负载里的模型是 `BlindClient` 夹具：固定三步，没有模型。** 下面的数字说明的是"从一个小镜像拿到一个容器要多久"，不是恢复时间，也不是演化收益。

| 项目 | 实测值 |
|---|---|
| 整个检查（构建镜像之后，含 30 次循环 + 8 并发 + 一次 rollout） | 约 34 s（01:47:12 → 01:47:45），root 运行 |
| 构建客体镜像（含构建时自检） | 约 5 s |
| 创建一个沙箱（`timings_s.total`，30 次顺序循环） | 中位 **0.246 s**，p90 0.258，最小 0.235，最大 0.276 |
| 其中容器阶段（中位） | 0.133 s；compose 0.041，images 0.042，ready 0.022 |
| 一次 exec（`sh -c "echo ok"`，30 次） | 中位 0.041 s，最大 0.061 |
| 销毁一个沙箱（exec 之后到确认回收） | 约 0.50 s（生命周期那一次） |
| 8 个沙箱同时创建并销毁 | 总墙钟 2.04 s；单个创建中位 0.69 s，最大 1.02（有争用时约为顺序的 3 倍） |
| 一次沙箱内 rollout（夹具，3 次模型调用 + 3 次工具调用） | 墙钟 1.99 s，恢复 0.24 s；输出和轨迹与宿主进程内结果相同 |
| 超时的 exec（`sleep 60`，限时 2 s） | 2.01 s 后返回 `timed_out`，returncode −9（容器被平台杀掉），回收确认 |
| 超过 1 MiB 的输出 | 返回 `truncated`，stdout 恰好 1 048 576 字节，returncode −9，回收确认 |
| 检查结束后守护进程上的残留 | 无（`docker ps -a`、`docker volume ls`、工作区目录都为空） |

这次验证回答了 §2.8 里的哪一条：**在托管 x86 runner 上，Docker 这条路能跑通，一个容器约 0.25 s**。
没有回答的：虚机、快照恢复、真实模型、arm 上的 Docker、更大镜像的创建时间。

**第二个样本**（同一提交序列 8 分钟后再跑一次，run `46337683700`，8 项同样全过）：创建中位 0.298 s（p90 0.318，最大 0.339），
8 并发墙钟 2.87 s（单个创建中位 0.95，最大 1.49），rollout 墙钟 2.45 s。比第一次慢 20–40%。两次的 runner CPU 不同
（EPYC 7763 对 Intel Xeon 6975P-C，见上表），但**只有两个样本，不能把差异归到 CPU 上**。可以说的只有：同一个检查在同一种
runner 标签上，创建时间在 0.25–0.30 s 之间，并发时单个创建约 0.7–0.95 s。两次构建出的客体镜像 id 也不同，因为代码
（`rsi_harness/` 的 `STATE` 字符串）变了；基础镜像此后按 digest 钉住（`recipes/guest/Dockerfile`）。

**第三次（run `46338321519`）没有跑到检查就失败了**：拉基础镜像时 ECR Public 返回 `toomanyrequests: Data limit exceeded`。
这是匿名拉取的按 IP 限量，托管 runner 的出口 IP 是共享的，前两次成功只是运气。处理：镜像仍按 digest 钉住，脚本按顺序试
ECR 镜像站和 Docker Hub（同一个 digest、同样的字节），各重试一次。教训：**托管 runner 上任何按 tag 或 digest 的匿名拉取都可能被限流，
CI 的红不一定是代码的问题，要先看日志。** 修复后的第四次（run `46339091597`）8 项全过：ECR 第一次就拉到了，创建中位 0.241 s（p90 0.264，最大 0.273），
8 并发 1.96 s，runner 是 EPYC 7763。到此三个成功样本：EPYC 两次 0.246 / 0.241 s，Intel 一次 0.298 s。方向上 Intel 那次慢，
但三个样本仍然不足以归因，只能记下。

顺带发现两件事：

- 包名是 v0.4.1 的 `RSI_Sandbox_Platform_v0.4.1_Compat_Upgrade.zip`，但里面 `sandbox_platform.__version__` 是 `0.3.0`。版本号不能当作"跑的是哪一版"的依据，要用 zip 的 sha256。记在 `integrator-findings.md` #8。
- 平台在输出**截断**时也会把容器杀掉（和超时一样标 `execution_failed`），不只是丢掉多出来的字节。也就是说一个话多的 agent 一轮就废掉一个沙箱。这是 RSI-Infra 的行为，不是我们的；在 `docker_check.py` 里已按此处理（截断检查用自己的沙箱）。

## 1. 我们需要三类资源，免费资源对它们的支持差别很大

| 需要什么 | 用来验证什么 | 硬性条件 |
|---|---|---|
| A. 能跑 Docker 的 Linux 节点 | Docker Provider 对接 RSI-Infra、并发池、恢复分级 L0–L2、存储实验 P1–P3、完整演化循环 | root、Docker；ARM64 更好（昇腾服务器是 ARM64） |
| B. 有 KVM 的节点（物理机或开了嵌套虚拟化的虚机） | Firecracker 快照恢复、整机快照、L2/L3、§2.8 的 1、2、6 项 | `/dev/kvm`，且宿主 CPU 型号和内核版本稳定 |
| C. 模型服务 | 提案模型、rollout 里的 agent | OpenAI 兼容端点，版本可固定 |

免费资源对 A 很充足，对 B 没有确定可用的，对 C 有一些免费额度但版本固定是问题。

## 2. 候选资源

| 资源 | 免费额度 | Docker | KVM / 嵌套虚拟化 | 架构 | 来源与保留意见 |
|---|---|---|---|---|---|
| GitHub Actions 托管 runner | 公开仓库免费；私有仓库每月 2000 分钟（免费档） | 自带（未启动过容器） | x86：`/dev/kvm` 在，嵌套已开，默认无权限，免密 `sudo` 放开后可用（**实测，见 §0**）；arm：无 KVM（**实测**）。启动虚机**未验证** | x86_64 和 arm64 | 实测：见 §0。文档：docs.github.com `about-github-hosted-runners`，说嵌套虚拟化不正式支持。单次 job 有时限时（6 小时），不适合长跑 |
| Oracle Cloud 永久免费 | Ampere A1：每月 3000 OCPU·小时 / 18000 GB·小时（即 4 核 24GB 整月），另有两台 x86 微型机 | 可装 | **Ampere 不支持嵌套虚拟化**；x86 机型官方博客称支持，免费的两台微型机是否支持**未验证** | ARM64 + x86 | docs.oracle.com `freetier_topic-Always_Free_Resources`；blogs.oracle.com `kvm-nested-virtualization-in-oci`。需要信用卡；A1 容量经常抢不到；闲置实例可能被回收 |
| 腾讯云免费试用 | 个人 2 核 2G；企业 Lighthouse 4 核 8G；CVM 蜂驰型 BF1 4 核 8G 试用 7 天 | 可装 | 未见公开说明支持，**未验证** | x86 | 腾讯云开发者社区文章（2657302、2784264）。时间短，适合一次性验证 |
| 阿里云 / 华为云免费试用 | 额度制，最长 3 个月，高配只有 15 天 | 可装 | 未见公开说明支持，**未验证** | x86 | 同上来源。注意华为云有 ARM 机型，但免费试用给不给**未验证** |

没有列入的：AWS、Azure 的免费档不提供嵌套虚拟化（需要裸金属或较大型号），我凭记忆判断，**没有重新核实**。

## 3. 建议的分工

1. **自动化回归 → GitHub Actions**。每次提交跑全量单元测试，加一个带 Docker 的 job 跑 Docker Provider 和多容器并发。
   这是最省事的一项，但前提是仓库可以公开，或者接受私有仓库每月 2000 分钟。
2. **常驻节点 → Oracle Cloud 永久免费的 ARM 实例**。用它做三件事：Docker 相关的全部"需节点验证"项；
   ARM64 源码编译（昇腾环境的真实痛点）；时间较长的演化循环。
3. **KVM 先探测再决定**。我们的 `scripts/probe_node.sh` 就是为这件事准备的：拿到任何节点，先跑它，看 `/dev/kvm`、嵌套虚拟化、存储快照能力。
   - ~~GitHub runner 上探测一次。有就用来跑 Firecracker 的功能测试；没有就走下一条。~~ **已探测（§0）**：x86 runner 用 `sudo` 放开设备后 KVM 可用。下一步是在 x86 任务里装
     Firecracker、起一台虚机、做一次快照恢复。注意 `probe` 和 `probe_node.sh` 只回答"设备在不在"，不回答"这个用户能不能打开"，后者要单独测。
   - Oracle 的 x86 微型机上探测一次。
   - 两处都没有的话，Firecracker 这条线在免费资源上验证不了。可选的退路：
     (a) QEMU 软件模拟（不需要 KVM，很慢）只验证 QEMU Provider 的功能正确性；
     (b) 按小时租一台支持嵌套虚拟化的实例做一次性测量，花费很小但不是免费，需要你决定。

## 4. 规模上的诚实预期

免费资源上能验证的是**正确性**（恢复后探针、并发不串扰、回收干净、账本一致），不是**性能和容量**。
公开仓库的 GitHub runner 是 4 vCPU / 16 GB 一档，Oracle 免费实例是 4 核 24 GB：能同时跑的大概是几十个轻量容器，
或几十个空载 microVM。在这个规模上测出来的"并发 N 上限"不能写进对客户的承诺。

## 5. 模型服务

平台只要求一个 OpenAI 兼容端点和目录里声明的 fingerprint。免费额度的服务通常不保证版本固定，
这正是 D12 里说的盲区：服务端静默换版本，我们只能靠 `served` 字符串发现。
在 ARM 实例上本地跑一个小模型（CPU 推理）可以固定版本，但速度慢，只够做冒烟。

## 6. 需要你决定的事

1. ~~仓库能不能公开？~~ 已决定：公开（`lsjfy-open-com/RSI-Harness`），GitHub Actions 对它免费。
2. 有没有 Oracle Cloud 账号？没有的话需要注册（要信用卡）。
3. Firecracker 在免费资源上验证不了时，是否接受花少量费用按小时租一台支持嵌套虚拟化的实例？
4. 模型端点用什么：现有的内部模型池，还是免费额度的外部服务？

## 7. 现在就能做、不依赖云的事

- 把 CI workflow 和云上节点的一键部署脚本写好，等资源到位直接用。
- 所有"需节点验证"的代码保持可以在无节点的情况下被单元测试覆盖协议层，这样上了节点只需要验证行为，不需要重新调试接口。
