# 沙箱层设计说明：恢复分级、Provider 接口、三种 Provider、探测与并发

> **集成者更新（2026-11-30，本文其余部分未改）**：下文 Docker Provider 的"需节点验证"已过时。`sandbox/docker.py` 没有改动，
> 在 GitHub 托管 x86 runner 上对真实 RSI-Infra v0.4.1 `Platform` 和 Docker 29.4.2 跑通过（8 项检查，创建中位 0.246 s）。
> 检查代码在 `rsi_harness/node/docker_check.py`（集成者目录），数字在 `STATUS.md` 和 `cloud-test-resources.md` §0.1。
> Firecracker Provider 仍是"需节点验证"；本文 §6 的结论不变。

> **集成者更新（2026-11-28，本文其余部分未改）**：文中"主机能力探测从未在 Linux 上跑过""`probe_node.sh` 只过了 `sh -n`""节点脚本从未执行过"已过时。两者已在 GitHub 托管 runner 上执行（x86 和 arm 各一次），结果见 `cloud-test-resources.md` §0。新增的已知问题：探测只报告 `/dev/kvm` 在不在，不报告当前用户能否打开（`integrator-findings.md` #6、#7）。

提出者：沙箱模块负责人。日期：2026-11-28（同日按集成者对接口请求的裁决更新）。状态：见下表；本机没有 Docker、KVM，也没有 Linux，
所以除 fake、并发池和探测命令行以外，一切都停在"需节点验证"。

接口请求（`sandbox-interface-request.md`）第 1–9 条已裁决并落实；本文与代码一致。凡是对齐中改变的行为，下文都写明"原来"是什么。

## 0. 先说清楚什么跑过、什么没跑过

| 跑过 | 没跑过 |
|---|---|
| fake provider、分级选择、探针门禁、并发池、主机探测、错误原因词表：`unittest`，本机 macOS arm64 | 任何真实容器。Docker 适配器只对着一个记录调用的桩测过 |
| `runner.SandboxedWorkload` 对 fake 的进程内闭环（`tests/runner/` 里有测试，由 runner 负责人维护；只证明控制流） | |
| `python -m rsi_harness.sandbox.probe` 在本机真实执行过一次（见 §7） | 任何真实 microVM。Firecracker provider 只对着内存里的假 API 测过，测试全程禁止开 socket |
| `sh -n scripts/probe_node.sh` | `scripts/probe_node.sh` 本身从未执行过，连语法检查之外的一次都没有 |
| | 任何耗时。文中的 restore 时间没有一个是测出来的 |

下文凡是"测试通过"，都只指控制流和失败边界。它不是性能证据，也不是隔离证据。

## 1. 状态一览

| 能力 | 位置 | 状态 |
|---|---|---|
| 恢复分级 L0–L5 与选择规则 | `sandbox/levels.py` | 已实现，本地测试通过 |
| Provider 接口、`Sandbox` 句柄、恢复后探针门禁 | `sandbox/provider.py` | 已实现，本地测试通过 |
| 错误原因词表（每个 `SandboxError` 的 `reason`） | `sandbox/reasons.py` | 已实现，本地测试通过（`tests/sandbox/test_reasons.py` 静态检查整个包） |
| 内存假 Provider | `sandbox/fake.py` | 已实现，本地测试通过 |
| Docker Provider（适配 RSI-Infra v0.4.1） | `sandbox/docker.py` | 需节点验证 |
| Firecracker Provider（快照/恢复） | `sandbox/firecracker.py` | 需节点验证 |
| 主机能力探测 | `sandbox/inventory.py` | 需节点验证。单元测试通过，但 KVM、嵌套虚拟化、ZFS/LVM 这些探测只喂过脚本化的 `sh` 输出，从未在 Linux 上跑过；本机真实执行的结果大多为 `null`（§7） |
| 无 Python 的节点探测脚本 | `scripts/probe_node.sh` | 需节点验证（只过了 `sh -n`） |
| 探测命令行（参数、原子写、退出码） | `sandbox/probe.py` | 已实现，本地测试通过。它报告的内容继承上一行的状态 |
| 并发池（沙箱槽位 / 模型槽位） | `sandbox/fleet.py` | 已实现，本地测试通过 |
| L4 构建流水线（构建镜像、冒烟、带证明发布） | — | 未实现（各 provider 的 `prepare` 要么拒绝，要么只做快照模板） |
| 在运行中的沙箱上再做内存快照 / fork | — | 未实现（firecracker 声明 `snapshot=False`、`fork=False`） |
| "恢复两次并比较"的模板证明 | — | 未实现（模板里的 `restore_verified` 恒为 `False`） |

## 2. 恢复分级与选择规则（D06）

`RecoveryLevel` 是 `IntEnum`，L0–L5，`.code` 给出 core 用的字符串（`"L2"`）。每种级别带一句 `description`。
（Python 3.12 上枚举成员的 `__doc__` 就是类的 docstring，所以级别说明另放在 `_DESCRIPTIONS` 里，
并有一个测试检查六种级别说明各不相同。）

`select_level(required, supported)` 是整条规则：在 provider 支持的级别里，取**不低于** `required` 的最低一档。
三种拒绝：

- `required` 是 L4/L5：拒绝。构建期级别不能出现在 rollout 路径上。
- provider 支持表里最低够用的一档是 L4/L5：跳过它而不是选它，然后按"不够高"拒绝。
- 没有够高的：`SandboxError("unsupported recovery level L3 ...")`。

三种拒绝的 `reason` 都是 `unsupported_level`；把一个不是级别的东西（`"L6"`、`True`、`None`）传进来也是。
只有 `"seeded"` 的数据条目会被 core 抬到 L3；`"empty"`（全新可写空间）不抬（接口请求第 2 条）。

`choose_level(env, level)`：显式传入的 `level` 只能**抬高**下限，不能降低。需求取
`max(env.recovery_level, level)`。这里修过一个真实的契约 bug：早先的写法让显式 `level` 直接覆盖环境声明的
最低级别，于是 `acquire(需要_L2_的环境, level="L0")` 会发一个 L0 的恢复出去。现在的测试锁住了这一点。

## 3. Provider 接口与探针门禁

`SandboxProvider` 四个抽象方法：`capabilities`、`acquire(env, level=None, name=None)`、`release`、`exec_in`。
`prepare(env)` 是构建流水线的入口，基类默认抛"not verified"。

`Sandbox` 句柄：`exec(argv, timeout_s=60, workdir=None) -> ExecResult`、`destroy()`、`snapshot()`、`fork()`、`to_dict()`。

- `destroy()` 幂等。第一次的结果被保留并重复上报（带 `already_released`/`already_destroyed`）。
  provider 的 `release` 抛异常时，句柄不算已销毁，沙箱在 provider 那里仍被跟踪，可以重试。
- `cleanup_verified` 统一用 `is True` 判断。provider 没明确说"已核实"，就是 `False`。
- `snapshot()` / `fork()` 先看 `capabilities`，不支持就拒绝，不会落到基类的默认实现上。

**`restore_and_probe(provider, env, ...)` 是拿到沙箱的正规途径。**一次没被检查过的恢复不叫"已知状态"。
流程：acquire → 逐条跑 `env.probe` → 对 stdout 字节做 sha256，与 `stdout_sha256` 比较，并且要求
`returncode == 0`、没有超时、没有截断。每条探针可以用自己的 `timeout_s` 覆盖门禁的默认超时，可以带 `workdir`
（只在设置了时才传给 `exec`）。任何一条不过：

1. 先销毁沙箱（所以漂移的沙箱不会留给 rollout，也不会泄漏）；
2. 再抛 `SandboxError("post-restore probe failed: ...", "probe_failed")`，消息末尾带 `cleanup_verified=true|false`。

provider 拒绝逐次 `workdir` 时：那次 `exec` 抛 `unsupported`，门禁把它当作探针失败
（`probe_failed`），沙箱照样销毁。`workdir` 永远不会被悄悄丢掉，所以探针不会跑在它声明的目录以外的地方。

错误消息里只放摘要，不放 stdout 本身：stdout 可能是数据。`ProbeResult.checks` 的每一项记录 `argv`、期望与实际的摘要、
`passed`、`returncode`、`timed_out`、`truncated`、`timeout_s`、`workdir`。

几条边界：

- 环境没有声明任何探针：默认拒绝（"declares no probe"）。什么都没查不等于"通过"。`require_probe=False` 可以放开，由调用者负责。
- 探针缺 `stdout_sha256`，或 `workdir` / `timeout_s` 不可用（相对路径、`/`、含 `..`、非正数或非有限的超时）：
  在 acquire **之前**就拒绝（`probe_failed`），不会先建一个沙箱。
- acquire 本身失败：原样抛出，不伪装成探针失败。
- 门禁内部出 bug：沙箱照样被回收，原异常挂在 `__cause__` 上。
- `KeyboardInterrupt` / `SystemExit`：回收后保持原类型重新抛出，不改写成 `SandboxError`。
- 回收时 provider 抛了非 `SandboxError`（比如 supervisor 的 `OSError`）：消息里带 `cleanup raised OSError: ...; cleanup_verified=false`，探针失败本身不被盖住。

`ProbeResult` 带 `sandbox` 字段：**通过门禁的沙箱交给调用者，由调用者销毁。**这是修过的一个泄漏：
早先的 `ProbeResult` 里没有沙箱，门禁通过后那个沙箱既没人能用，也没人能销毁。

`gated_restore(provider, **gate_options)` 返回一个 `(env, level) -> Sandbox` 的可调用对象，
给"注入 `restore(env, level)`"的调用点用。`runner.SandboxedWorkload` 现在自己调用 `restore_and_probe`，不再需要它；
它留给其他同形状的调用点。

**错误原因（`reason`）。**整个包里每一处 `SandboxError` 都带一个 `reason`，取值限于 `core.SANDBOX_REASONS`。
调用方按 `reason` 分支，不按消息文本。名字在 `sandbox/reasons.py` 里各绑定一次；`tests/sandbox/test_reasons.py` 用 `ast` 扫描
整个包，任何一处漏设或拼错都会让测试失败（转发 `reason` 的辅助函数在调用处检查）。

| 情形 | `reason` |
|---|---|
| 级别不支持：高于 provider 的上限、L4/L5、不是级别；provider 一个级别都不支持 | `unsupported_level` |
| 探针不过：摘要或退出状态不符、超时、截断；探针命令跑不了；provider 拒绝探针的 `workdir`；环境没有探针；探针字段不可用 | `probe_failed` |
| `destroy` / `terminate` 调用失败，回收未能核实（沙箱仍被跟踪） | `cleanup_unverified` |
| provider 明确不支持：没有的操作（`snapshot`、`fork`、没有构建流水线）；兑现不了的行为性 `template` 键；`seeded` 数据（Docker）；网络、`resources`、`meta`、卷目标表达不了；逐次 `workdir`（Docker 的非默认目录、Firecracker 一律）；没有 supervisor / 传输 | `unsupported` |
| 没拿到东西：`acquire` 被拒或失败、平台 `create` 失败、模板没 prepare、宿主身份读不出来或与快照不符、guest 没就绪、快照文件缺失、名字已被占用、等并发槽位超时（`SlotTimeout`） | `acquire_failed` |
| 活着的沙箱跑不了命令：平台 `execute` / `inspect` 失败 | `guest_failed` |
| 接口被破坏：参数不合法、返回类型不对、句柄用错状态（已销毁、不在线）、provider 对象缺方法、连接对象不是 HTTP 连接 | `protocol` |

`exec_timeout` 在这个包里**没有任何 raise 点**，这是有意的：`Sandbox.exec` 把 guest 超时作为 `ExecResult.timed_out` 返回，
由调用方决定含义（runner 对 guest runner 超时抛 `exec_timeout`）。探针超时是 `probe_failed`。

`None` 的约定：`ExecResult.duration_s`、`Sandbox.restore_s`、`Capabilities.arch`、`ProbeResult.restore_s`
都可能是 `None`，意思是"没测"。没有任何一条路径把它变成 `0` 或 `False`。

## 4. 假 Provider

`FakeProvider` 在进程内模拟一个 guest：一个"绝对路径 → 文本"的字典，从带 `mount` 的 `env.data` 条目播种。
不带子进程、不开 socket、不起容器。认得的命令只有 `echo`、`cat`、`true`、`false`、`fail`、`write`、`sleep`。

- `sleep` 立刻返回，把给它的秒数当作时长上报；超过 `timeout_s` 就报超时。它不真的等。
- `restore_s` 是按级别配置的数字。**这些都是配置值，不是测量值。**
- 数据条目按 core 的规则播种（`guest_location`：`guest_path` 优先，否则 `mount` 加 basename）。三种模式：
  `False` 播种且只读，写入被拒；`"empty"` 不播种、可写（`writable: true` 归一为它）；`"seeded"` 播种且可写，
  core 把这种环境抬到 L3，所以需要 `allow_l3=True`。
- `template` 完全不建模。行为性的键（`core.TEMPLATE_BEHAVIOURAL_KEYS`）一个都兑现不了，所以带任何一个都拒绝（`unsupported`）；
  `kind`、`digest` 这类描述性的键忽略。
- `cleanup_verified` 来自一次真实的检查：登记表里确实不再有这个沙箱。
- 默认支持 L0–L2。`allow_l3=True` 才给 L3 和 `fork`。`fork` 出来的副本有自己的文件字典，互不影响。
- 可注入的失败：`restore_drift`（恢复后某个文件内容不对）、`drift_on_acquires`（只在第 N 次）、
  `fail_exec_names`、`max_output_bytes`、`acquire_error`、`fail_release`、`handlers`。
- `handlers={命令: fn}` 可以再教它一种命令，同样不起子进程。这是给其他模块做进程内闭环用的：
  `runner/sandboxed.py` 用 `sh -c <脚本>` 往沙箱里放文件，而 fake 原本一律拒绝 `sh`。注入 handler 之后，
  `SandboxedWorkload` 的协议可以在进程内跑通（`tests/runner/` 里有测试）。这只证明控制流，不证明真实镜像里有这些程序。

`execs` 记录每次执行，包含传给它的 `workdir`（没传就是 `None`），测试用它断言探针的 `workdir` 只在设置时才传。
`env.data` 的条目落在 guest 的哪里由 `core.guest_location` 定义（接口请求第 1 条），fake 没有自己的一份规则。

## 5. Docker Provider（需节点验证）

一个薄适配层。`Platform` 对象由调用方构造好传进来；本模块不 import `sandbox_platform`，
只用对象上的 `create` / `execute` / `destroy` / `inspect` 四个方法（签名对照过 v0.4.1 的 `runtime.py`）。

它**不是**什么：

- 没有内存快照。每次 acquire 都是一个新 workspace 加一个新容器，所以只有 L1/L2。
- 不是虚机，D05 在这里不成立：guest 内核就是宿主内核，架构是 Docker daemon 的架构。
- `prepare` 是 L4 构建流水线的入口，抛"not verified"。那条流水线还不存在。

`EnvBundle` 到 v0.4.1 spec 的映射（规则对照过 `sandbox_platform/assets.py` 的 `compose`）：

| EnvBundle | v0.4.1 spec |
|---|---|
| `template.image` | 生成一个 base 清单 `base.json`（相对 spec 文件，v0.4.1 按 spec 所在目录解析） |
| `template.base_manifest` | 节点上已发布的 base 清单路径。与 `image` 或 `architecture` **同时**出现时拒绝，见下 |
| `template.architecture` | 生成的 base 清单的 `architecture`（`native` / `amd64` / `arm64`） |
| `template.toolkits` / `workspace` | 原样透传；声明为空（`None`、`""`、`[]`、`{}`）时不附带 |
| `template.machine_config` | **拒绝**：容器没有 machine config 可设 |
| `resources.cpu_cores`、`memory_bytes` | 必填；`pids`、`disk_reservation_bytes` 可选；其他键拒绝 |
| `network` | `none` 或 `internal`。`external` 在 core 就是 `ContractError`；适配器对绕过校验的 bundle 再拒绝一次 |
| `meta.workdir`、`meta.user` | component 的 `workdir` / `user`；其他 `meta` 键**拒绝**，不悄悄忽略 |
| `"empty"` 的可写 `data` 条目（`writable: true`） | 自有具名卷 `{name, target: mount}`，建出来是**空的**，每个 rollout 一份，L1/L2 即可 |
| `"seeded"` 的 `data` 条目 | **拒绝**：恢复数据目录需要存储快照，这个适配器没有（级别规则也会先拒绝，因为 core 抬到 L3） |
| 只读 `data` 条目 | **表达不了**，见下 |

原则：环境声明了的东西，要么原样兑现，要么拒绝。不会被悄悄换成默认值。这条原则是在测试里被逼出来的：
早先 `cpu_cores` 这类字段类型不对时会被跳过而用默认值。

**`template` 的行为性键**（`core.TEMPLATE_BEHAVIOURAL_KEYS`，接口请求第 4 条）同样按这条原则处理，原来"不认识的键悄悄忽略"
的例外已经去掉：适配器兑现 `image`、`base_manifest`、`toolkits`、`workspace`、`architecture` 五个，拒绝 `machine_config`。
描述性的键忽略；`template["digest"]` 是构建方的声明，这里不检查。

原来规定"`base_manifest` 优先于 `image`"，现在改为两者同时出现时拒绝（`unsupported`）：`base_manifest` 是一个本适配器读不到的
节点路径，无法确认那份清单还是不是声明的 `image`；"优先"实际上是悄悄跳过了 `image`。`architecture` 与 `base_manifest` 同理。
这一处行为变化已提请集成者复核。

逐次 `exec(workdir=...)`：v0.4.1 的 `execute` 没有工作目录参数。只有当传入的值恰好等于 `env.meta.workdir`
设的目录时才放行（此时是空操作）；其他一律拒绝，包括没设 `meta.workdir` 时传 `/`，`reason` 是 `unsupported`。
所以带 `workdir` 的探针只有恰好等于 `env.meta.workdir` 时才通过门禁，其他值是 `probe_failed`。
runner 现在不再逐次传 `workdir`（工作目录就是 `env.meta.workdir`），这不再是承载 runner 的障碍。

v0.4.1 表达不了、适配器只能拒绝的地方：

1. **只读数据**。v0.4.1 只有拷贝进 `/workspace` 和具名卷两种方式，没有只读宿主 bind mount。
   默认拒绝。`allow_readonly_data_unmounted=True` 可以放行，此时这些条目被原样记到 spec 旁边的
   `data-ro.json` 里（core 归一后的形式，带 `"writable": false`），要求构建流水线把它们烤进镜像。烤没烤进去，由恢复后的探针来抓。

原来这里的第 2 条是"可写数据到不了 `acquire`"：core 把任何可写数据抬到 L3，而适配器只到 L2。
按裁决把 `"empty"` 和 `"seeded"` 分开之后，`"empty"` 在 L1/L2 上能走到 `acquire`，这条缺口不存在了；
`"seeded"` 由适配器明确拒绝，而不是因为级别而碰巧到不了。

spec 文件：给了 `spec_dir` 就写到 `spec_dir/<name>./` 下，销毁后**保留**作为证据
（v0.4.1 的清单会引用 `spec_path` 和 base 的来源信息）。没给 `spec_dir` 就写进匿名临时目录，销毁时删除。

`restore_s` 取自平台返回的 `timings_s.total`；平台没报就是 `None`。
`cleanup_verified` 只在平台自己的 `cleanup.verified is True` 时为真。

平台调用失败时的 `reason` 按方法分：`create` 失败是 `acquire_failed`，`execute` / `inspect` 失败是 `guest_failed`，
`destroy` 失败是 `cleanup_unverified`（沙箱仍被跟踪，可以重试）。

## 6. Firecracker Provider（需节点验证）

构建和恢复是两条流水线（设计文档 §2.4），所以 `prepare` 和 `acquire` 分开，`acquire` 拒绝没 prepare 过的环境。

接口流程（按 Firecracker 官方快照文档，即 `research/lit/firecracker-snapshot-docs.md` 所引的同一份，
访问日期 2026-11-28；**只读过，没有对真实 Firecracker 调用过**）：

```
prepare: PUT /boot-source, /drives/rootfs, /machine-config, [PUT /vsock], [PUT /network-interfaces/eth0],
         PUT /actions/start, 等 in-guest agent 应答, PATCH /vm {"state": "Paused"},
         PUT /snapshot/create {"snapshot_type": "Full", "snapshot_path", "mem_file_path"}
acquire: PUT /snapshot/load {"snapshot_path", "mem_backend": {...}, "resume_vm": false, "drive_overrides": [...]},
         PUT /actions/resume
```

**与任务简报不一致、按官方文档改掉的一处**：恢复不是用 `PATCH /vm-config` 带上快照路径。
`/vm-config` 只设 vCPU 数、内存大小和 SMT。恢复是 `PUT /snapshot/load`，内存在 `mem_backend` 里给。
旧版本的 `GET /snapshot/create?...` 写法保留在 `legacy_get_snapshot=True` 后面。

三个设计要点：

- **"Running"不等于 guest 起来了。**`/actions/start` 之后 VMM 立刻就是 Running。只有 in-guest agent 应答了，
  才知道 guest 启动完成；在此之前打快照，恢复时 guest 可能崩。所以 `prepare` 需要 `ExecTransport`，
  agent 在超时内不应答就拒绝，并且不留下任何快照。
- **内存文件可以共享，rootfs 不能。**恢复时内存文件是 `MAP_PRIVATE` 映射，写走 copy-on-write，
  所以所有恢复出来的虚机可以共用模板的内存文件（要把它当作不可变）。但 rootfs 会被 guest 写入，
  共用一个 backing 文件会让两次 rollout 互相漏状态，静默地破坏 L0/L1。所以 `acquire` 要求一个
  `VMSupervisor.rootfs_for(name, template)` 提供每个沙箱自己的副本（reflink、LVM thin 之类），没有就拒绝。
- **恢复前的宿主核对。**模板记录了打快照时的 `arch`、`kernel`、`cpu_model`。恢复时任一项读不出来，或与当前宿主不同，
  一律拒绝，并且不会发出任何 load。官方文档留的"相同硬件、更新的主机内核"例外**没有采用**：
  文档自己说这种配置不保证、不建议生产使用。Firecracker 版本号与模板不同也拒绝。

宿主身份用 `inventory.host_identity()` 读。这里修过一个让关键测试变空的错误：provider 在构造时记住 `runner`，
早先的测试在 prepare 之后改 `self.runner`，其实什么都没改到，"宿主不同就拒绝"的测试从来没有真的触发过。
现在的测试改的是 `provider.runner`，并且在同一测试里确认"宿主相同仍然可以恢复"。

`exec` 走 `ExecTransport`。`VsockExecTransport` 对一个配置好的命令做 `subprocess.run`（不起 shell），
要求快照之前 guest 里已经有 agent 在 vsock 上监听：快照时打开的 vsock 连接会被恢复关掉，只有监听 socket 能留下，
所以要在 resume 之后再连。**这个 agent 不在本仓库里**，它是部署相关的东西。

明确没做的：每台虚机的 rootfs 创建、进程监管、克隆的网络、恢复后 guest 时钟重新对齐、
"恢复两次并比较"的模板证明（`restore_verified` 恒为 `False`）。前两项由 `VMSupervisor` 交给部署方。

`template` 的行为性键（接口请求第 4 条）：兑现 `machine_config`（模板虚机的 vCPU 数、内存、SMT，资源的声明优先于它）
和 `architecture`（`native` 放行；`amd64`/`arm64` 必须等于宿主架构；宿主架构读不出来时拒绝任何具体的值）。
`image`、`base_manifest`、`toolkits`、`workspace` 拒绝：guest 来自构造时给的 `rootfs_path`，不来自模板。
`machine_config` 存在但不是对象时也拒绝（原来被悄悄忽略）。`prepare` 和 `acquire` 都检查，在启动任何东西之前。

`env.data` **不放置**：这个 provider 没有任何地方挂载数据条目，guest 里有什么都在 rootfs 镜像里。
`"empty"` 的条目不需要额外的东西（每个沙箱本来就有自己的 rootfs 副本）；`"seeded"` 由级别规则拒绝。

逐次 `exec(workdir=...)`：vsock 传输没有工作目录，设置了就拒绝（`unsupported`；只有 `/` 当作没设，门禁本来也不许探针用 `/`），
所以带 `workdir` 的探针在这个 provider 上一定过不了门禁。在 guest agent 协议加上工作目录之前，Firecracker 环境的探针不能带 `workdir`。

部署限制：这个 provider 必须跑在节点本机上。它用本地 `os.path` 检查快照文件和 API socket，
只有宿主身份探测走可注入的 `runner`，而那个注入是给测试用的。每次 `acquire` 都重新读一遍宿主身份
（三条短命令），免得长寿命进程把快照恢复到换过的宿主上；这部分开销不在 `restore_s` 里，也没有测过。

## 7. 主机探测

`probe_host()` 返回一个可 JSON 序列化的字典，`host_identity()` 返回快照绑定的三项事实加它们的摘要。

诚实规则：探测不出来的值是 `None`，它的点分键列在 `unknown` 里。`None` 永远不会变成 `False` 或 `0`。
`False` 的含义是"探测跑完了，得到一个确定的否定结果"。

| 项 | `False` 当且仅当 | `None` 的例子 |
|---|---|---|
| `docker` / `firecracker` | `command -v` 明确说没有；或者有这个程序但命令失败 | 连 `sh` 都问不了 |
| `kvm.present` | `/dev` 存在而 `/dev/kvm` 明确不存在 | 权限不足 |
| `kvm.nested` | 没有 KVM；或者模块参数是 `N`/`0` | arm64 宿主没有这个参数 |
| `filesystem_snapshot.reflink` | `cp` 跑了，并且因为文件系统原因拒绝克隆 | 建不出临时目录；`sh`/`cp` 自己跑不起来；这个 `cp` 没有 `--reflink`；报错看不懂 |
| `filesystem_snapshot.zfs` / `lvm_thin` | 没有这个工具；或者工具跑成功但确实没有 | 工具存在但报错（如权限） |

`reflink` 这一项修过两个真 bug。早先 (a) `sh` 自己起不来（rc 127）被报成 `False`；
(b) 脚本里写的是 `cp ... 2>&1`，cp 的报错进了 stdout，代码却去看 stderr，于是"不认识这个选项"的分支永远走不到，
所有非零退出都成了 `False`。现在是：cp 的 stdout 重定向到 stderr；rc 0 为真；
rc 125/126/127 为 `None`；不认识选项为 `None`；只有明确的文件系统拒绝才是 `False`；其余看不懂的一律 `None`。

**本机真实执行 `python -m rsi_harness.sandbox.probe` 的结果（macOS arm64，2026-11-28）**，
列出来是为了说明"未知就是未知"：

- `arch: aarch64`，`kernel: 22.6.0`，`os: Darwin`，`cpu_cores: 8`
- `docker: false`，`firecracker: false`，`zfs: false`，`lvm_thin: false`：这些程序确实不在
- `kvm.present: null`，`kvm.nested: null`，`memory_available_bytes: null`，`btrfs: null`，`reflink: null`：这台机器答不了
- `identity.cpu_model: null`：没有 `/proc/cpuinfo`，所以这台机器上 `require_host_identity` 会拒绝，这是对的

这台机器上得到的结果**不能**外推到 Linux 节点。

`scripts/probe_node.sh` 是给没有 Python 的节点用的 POSIX sh 脚本，输出同一组键、同一条"未知为 null"的规则。
**它只过了 `sh -n`，从未执行过。**

## 8. 并发池

两个独立的计数信号量：沙箱槽位和模型槽位。理由在设计文档 §2.6：问数类 agent 的一次 rollout，
大部分墙钟时间花在等模型和等查询上，不在沙箱上。所以并发上限通常来自模型池，而不是沙箱数。
如果只按沙箱数限流，rollout 会排在模型前面，而这段排队时间算在 agent 自己的超时里。

- 等待是可观察的状态：`stats()` 里有 `waiting_sandboxes`、`waiting_model_slots`，以及 active、peak。
- 等待有超时，到时抛 `SlotTimeout`，它同时是 `SandboxError` 和 `TimeoutError`，`reason` 是 `acquire_failed`
  （等的是槽位，不是 guest 命令，所以不是 `exec_timeout`）。超时的等待者不持有任何东西。
- 0 表示不限。非法的限额和超时（负数、布尔值、`inf`）在**调用时**就被拒绝，不是等到进入 with 块。
- `run_with_fleet(fn, items, max_workers, ...)`：线程池，每个调用按需持有沙箱槽位和/或模型槽位，结果按输入顺序返回。
  任何一项抛异常时，其余项**仍然都会执行**，全部结束后抛出输入顺序上的第一个异常。
  这里刻意没用 `Executor.map`：它会在迭代器走到失败处时取消"恰好还没开始"的项，取消哪些取决于时序，
  这样一条契约没法准确写出来，更没法确定性地测试。

这只是模型并发的下界（每个持有者同一时刻最多占一个槽位），不管 token 速率。`Fleet` 住在单个进程里，不跨节点。

## 9. 设计文档 §2.8 的待测清单

下面每一项现在的值都是 `None`。写清了怎么测，但一项都没测。

| 要测的量 | 怎么测 | 现状 |
|---|---|---|
| 模板恢复时间（Firecracker） | 节点上 `acquire` 的 `restore_s`，同一模板至少 30 次，报中位数和 p95 | 未测 |
| 容器启动时间（Docker） | 平台返回的 `timings_s.total`，同样至少 30 次 | 未测 |
| 每台虚机的内存开销 | 恢复 N 台后看宿主 RSS 增量；官方的 `<= 5 MiB` 有条件（1 vCPU / 128 MiB，不含负载），未复现 | 未测 |
| 沙箱密度上限 | 逐级加并发直到恢复时间或探针失败率明显变差 | 未测 |
| 恢复后探针的耗时 | 门禁里每条探针的墙钟时间 | 未测 |
| reflink / LVM thin / ZFS 的实际克隆开销 | `inventory` 只回答"有没有"；开销要单独在节点上测 | 未测 |
| 恢复漂移率 | 同一模板恢复 M 次，统计探针不过的比例 | 未测 |
| 探针本身能否抓住真实漂移 | 故意改模板里的一个文件，确认门禁拒绝 | fake 上验证了控制流；真实模板上未测 |

"约 28 ms 恢复"是别人博客里的数字（见 `research/lit/firecracker-28ms-practitioner-blogs.md`），未复现，与本平台无关。

## 10. 已知缺口

- L4 构建流水线不存在：没有东西负责构建镜像、冒烟测试、带证明地发布。`prepare` 因此都只是占位或只做快照模板。
- 运行中的沙箱上做内存快照和 fork：未实现。
- Docker 上只读数据挂不了（§5）；`"seeded"` 数据和 `template.machine_config` 被明确拒绝。
- Firecracker 上 `env.data` 不放置，带 `workdir` 的探针过不了门禁（§6）。
- ~~探针失败后的回收结果不是机器可读的~~ 已解决（2026-11-28）：`restore_and_probe` 仍抛 `reason="probe_failed"`，回收结果挂在 `SandboxError.detail["cleanup_verified"]` 上；运行器把它记进 `trial.meta["cleanup"]`。消息里的那句话还在，但已不是唯一出处。
- **与 `runner/sandboxed.py` 的接缝**（接口请求第 8–10 条，前两条已由 runner 落实）：
  1. runner 的默认 `restore` 现在是 `restore_and_probe`，默认路径跑恢复后探针。
  2. runner 不再逐次传 `workdir`，工作目录是 `env.meta.workdir`。
  3. runner 用 `sh -c <脚本>` 放文件，需要 guest 里有 `sh`、`mkdir`、`dirname`、`printf`、`base64`、`cat`。这一条没有变：
     fake 上要注册一个 `sh` 处理函数，只证明控制流；大文件的 staging 方式不存在。
     runner 的 `finally` 直接调 `provider.release` 而不是 `sandbox.destroy()`，见接口请求"新的请求"C。
- Firecracker 的 `VMSupervisor` 和 in-guest agent 都要部署方提供。
- 没有跨节点的调度：`Fleet` 是单进程的，provider 假定自己跑在节点上。
- 节点脚本从未执行过。
