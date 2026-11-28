# 接口请求：sandbox 模块对 `core/` 的需求，以及与 `runner/sandboxed.py` 的三处接缝

提出者：sandbox 模块负责人。日期：2026-11-28。
状态：**第 1–10 条已裁决并落实；三个行为变化已被集成者接受（第 11–13 条）；请求 A 已批准并在 sandbox 一侧落实，
请求 B、C 已由集成者修掉**（2026-11-28 第二次更新）。sandbox 一侧没有未决事项。
每条开头的"裁决 / 落实 / 状态"是更新时加的；其后的"现状"保留提出时的描述，作为当时为什么要提的记录，
其中的行号和"当前绕法"指的是提出时的代码。

分工：`core/` 与 `runner/` 的改动由集成者完成；sandbox 一侧的改动只落在 `rsi_harness/sandbox/` 和 `tests/sandbox/`。
文中的测试结论都只指控制流和失败边界，不是性能或隔离证据。

## 逐条裁决与状态

| # | 议题 | 裁决 | 状态 | 证据 |
|---|---|---|---|---|
| 1 | 数据条目在 guest 里的位置 | 由 `core.guest_location(entry)` 定义；sandbox 不许有第二份实现 | 已落实 | `sandbox/provider.py:guest_path` 只做委托；`tests/sandbox/test_provider.py:GuestLocationTests` |
| 2 | `writable` 一律抬到 L3 | `writable` 取 `False` / `"empty"` / `"seeded"`；`true` 归一为 `"empty"`；只有 `"seeded"` 抬到 L3 | 已落实 | `test_empty_writable_data_reaches_acquire_at_l1_and_l2`、`test_seeded_data_is_refused_…`、fake 的同名测试 |
| 3 | 环境身份不含挂载位置 | `EnvBundle.identity` 的每个数据条目带 `guest` 和 `writable` | 已落实（core 侧） | `test_the_fake_seeds_where_the_contract_says_and_the_identity_records_it` |
| 4 | `template` 的键没有定义 | `core.TEMPLATE_BEHAVIOURAL_KEYS` 六个键必须兑现或拒绝；`digest` 是声明，不强制 | 已落实 | `TemplateKeyRuleTests`、Docker 与 Firecracker 各自的 template 测试 |
| 5 | `network: "external"` | 只允许 `none` / `internal`；`external` 在 core 就是 `ContractError` | 已落实 | `test_an_external_network_is_a_contract_error_and_is_refused_again_by_the_adapter` |
| 6 | 探针没有工作目录和单条超时 | 探针可带 `workdir` 和 `timeout_s`；provider 拒绝 `workdir` 时门禁失败，不许悄悄丢掉 | 已落实 | `test_a_probe_s_own_timeout_s_…`、`test_a_probe_workdir_is_passed_to_exec_only_when_the_probe_sets_one`、两个真实 provider 的同名测试 |
| 7 | `SandboxError` 没有机器可读的原因 | 每个 raise 点都设 `reason`，取值限于 `core.SANDBOX_REASONS`；不许按消息文本分类 | 已落实 | `sandbox/reasons.py`；`tests/sandbox/test_reasons.py` 对整个包做静态检查 |
| 8 | 【接缝】默认路径不跑探针 | runner 默认走 `restore_and_probe` | 已落实（runner 侧） | `tests/runner/test_runner.py::…test_default_restore_runs_the_probe_and_drift_never_reaches_the_rollout` |
| 9 | 【接缝】逐次 `exec` 的 `workdir` | runner 不再逐次传 `workdir`；工作目录就是 `env.meta.workdir` | 已落实（runner 侧） | `runner/sandboxed.py` docstring 与构造时的 `ContractError` |
| 10 | 【接缝】staging 用 `sh -c` | runner 在 docstring 里写明 guest 依赖；大文件 staging 仍无方案 | 依赖已写明，机制未变 | `runner/sandboxed.py` docstring 的 Limits |
| 11 | 【行为变化】Docker：`image` 或 `architecture` 与 `base_manifest` 同时出现 | 拒绝，不解析 | 集成者已接受，无需改动 | `test_image_or_architecture_together_with_base_manifest_is_refused_not_resolved` |
| 12 | 【行为变化】Firecracker 读 `architecture` | `native` 放行；`amd64`/`arm64` 必须等于宿主架构 | 集成者已接受，无需改动 | `test_architecture_is_native_or_must_equal_the_host_s` |
| 13 | 【行为变化】探针 `workdir` 为 `/` | 门禁拒绝（见第 6 条） | 集成者已接受，无需改动 | `test_an_unusable_probe_workdir_or_timeout_is_refused_before_anything_is_acquired` |
| 14 | 【请求 A】回收结果机器可读 | `SandboxError(message, reason, detail=None)`；失败后销毁沙箱的每个 raise 点带 `detail={"cleanup_verified": bool}` | 已批准，sandbox 一侧已落实 | `tests/sandbox/test_reasons.py::CleanupDetailTests`；§7、§A |
| 15 | 【请求 B】`_guest_path_or_none` 放过真正的 NUL 字节 | core 已改为拒绝真正的 NUL 字节 | 集成者已修，sandbox 一侧无需改动 | `tests/core/test_core.py`（集成者补的测试） |
| 16 | 【请求 C】runner 的 `finally` 绕过 `Sandbox.destroy()` | runner 改为经句柄销毁，销毁抛错不再盖掉 rollout 自己的异常 | 集成者已修，sandbox 一侧无需改动 | `tests/runner/test_runner.py::…test_release_goes_through_the_handle`、`…test_a_raising_release_does_not_mask_the_rollout_outcome` |

状态用词按 `AGENTS.md` 的四种："已落实"只表示契约与代码一致、有单元测试，不改变 §状态一览 里各 provider 的状态
（Docker、Firecracker 仍是"需节点验证"）。第 14–16 条的测试结论同样只指控制流和失败边界。

## 1. `env.data` 条目在 guest 里的位置没有定义

**裁决**：位置由 `core.bundles.guest_location(entry)` 定义。`guest_path` 优先；否则 `mount` 加资产 `path` 的**basename**；
两者都没有则不落进 guest（`None`）。sandbox 不许有第二份实现。

**落实**：`sandbox.provider.guest_path(entry)` 现在只是一行委托。它保留下来是因为 `fake.py` 和 `sandbox/__init__.py` 一直在用这个名字。
fake 按它播种；Docker 与 Firecracker 不按它放置数据（见设计说明 §5、§6）。

**与原绕法的差别**：原绕法用 `posixpath.join(mount, path)`，`{"path": "store/2026/data.db", "mount": "/data"}`
得到 `/data/store/2026/data.db`；按契约的规则是 `/data/data.db`。以契约为准。

**提出时的现状**：`_ref` 只要求 `{"path", "sha256"}`，没有任何字段说明文件挂在 guest 的哪里，`path` 还有"宿主资产路径"
和"guest 内文件名"两读。后果是每个 provider 各猜一套，探针按各自猜的位置写，互相之间的漂移发现不了。

## 2. `writable` 一律抬到 L3，可写数据的环境在 Docker 上完全不可达

**裁决**：`writable` 取三个值。`False` 只读；`"empty"` 每个 rollout 一份全新的可写空间，不恢复任何状态，**不**抬级别；
`"seeded"` 先播种再恢复数据状态，抬到至少 L3，且必须有位置。旧写法 `true` 归一为 `"empty"`。

**落实（sandbox 一侧）**：
- fake：`False` 播种且只读；`"empty"` 不播种、可写；`"seeded"` 播种且可写，需要 `allow_l3=True`（级别由 core 抬，provider 只按级别规则拒绝）。
- Docker：`"empty"` 映射为一个**空的**自有具名卷，L1/L2 就能走到 `acquire`。`"seeded"` 明确拒绝（`unsupported`）：
  恢复数据目录需要存储快照，这个适配器没有。原来"具名卷映射只能通过纯函数 `build_spec` 走到"的缺口已经不存在。
- Firecracker：不放置任何 `env.data`。`"empty"` 不需要额外的东西（每个沙箱本来就有自己的 rootfs 副本）；`"seeded"` 由级别规则拒绝（只有 L2）。

**提出时的现状**：`EnvBundle.from_dict` 对任何 `writable` 条目执行 `_at_least(level, "L3")`，把"全新可写空间"（更接近 L1）
和"恢复一份数据状态"（L3）用同一个布尔值盖住了，于是 Docker 对每个可写数据环境都拒绝。

## 3. 环境身份不含数据的挂载位置

**裁决**：`EnvBundle.identity` 的 `data` 条目为 `{"sha256", "writable", "guest"}`，`writable` 是归一后的模式。

**落实**：sandbox 没有需要改的地方；测试断言了这个形状。`Docker` 的 `data-ro.json` 现在记录的也是归一后的条目
（带 `"writable": false`），构建流水线需要知道模式。

**提出时的现状**：`identity` 的 `data` 只有 `{"sha256", "writable"}`。同一份数据挂在两个位置是两个环境，但 `Trial.env` 相同，
与 `AGENTS.md` 的"环境身份一致"冲突。

## 4. `template` 的键没有定义

**裁决**：`core.TEMPLATE_BEHAVIOURAL_KEYS = (image, base_manifest, toolkits, workspace, architecture, machine_config)`。
这六个键 provider **要么兑现，要么拒绝**，不许跳过。其他键是描述性的，可以忽略。`template["digest"]` 是构建方的声明，没有任何东西强制它。

**落实**：`sandbox.provider.require_honoured_template(env, honoured, provider)` 是共用的检查，每个 provider 声明自己兑现哪些键。
在 `prepare` 和 `acquire` 里都检查，任何东西启动之前就拒绝，`reason` 为 `unsupported`。

| Provider | 兑现 | 拒绝 |
|---|---|---|
| fake | 无（不建模模板） | 全部六个 |
| Docker | `image`、`base_manifest`、`toolkits`、`workspace`、`architecture` | `machine_config`（容器没有 machine config 可设） |
| Firecracker | `machine_config`、`architecture` | `image`、`base_manifest`、`toolkits`、`workspace`（guest 来自构造时给的 `rootfs_path`） |

顺带修掉的两处"悄悄跳过"，都属于同一条原则：
- Firecracker 对"存在但不是对象"的 `template.machine_config` 原来直接忽略，现在拒绝。
- Firecracker 原来不读 `architecture`。现在读：`native` 放行；`amd64`/`arm64` 必须等于宿主架构
  （microVM 只能跑在宿主架构上）；宿主架构读不出来时拒绝任何具体的值。集成者已接受（第 12 条）。

**集成者已接受（第 11 条），不需要改回**：Docker 原来规定"`base_manifest` 优先于 `image`"。现在 **`image` 或 `architecture` 与
`base_manifest` 同时出现时拒绝**。理由：`base_manifest` 是一个本适配器读不到的节点路径，无法确认那份清单还是不是声明的
`image`；同时声明两者，实际跑的是清单说的镜像，`image` 被悄悄跳过，正是这条裁决禁止的事。原来的测试
`test_a_published_base_manifest_path_wins_over_image` 已改为 `test_image_or_architecture_together_with_base_manifest_is_refused_not_resolved`。

**提出时的现状**：core 只要求 `template` 里有 `digest`，两个真实 provider 都悄悄忽略自己不认识的键。

## 5. `network: "external"` core 接受，但没有 provider 能兑现

**裁决**：`network` 只允许 `none` / `internal`。`external` 在 `EnvBundle.from_dict` 就是 `ContractError`。

**落实**：Docker 适配器对"绕过 `from_dict` 构造的 bundle"再拒绝一次（`unsupported`），因为适配器的原则是不悄悄放下任何声明。
fake 不建模网络。Firecracker 的网卡仍然取决于是否配置了 tap 设备，这一点没有变。

## 6. 探针没有工作目录，也没有单条超时

**裁决**：探针可带可选的 `workdir` 和 `timeout_s`。`timeout_s` 覆盖门禁的默认超时；`workdir` 只在探针设置了时才传给 `exec`。
provider 拒绝 `workdir` 时，门禁**失败**（`probe_failed`），绝不悄悄忽略。

**落实**：`restore_and_probe` 逐条处理这两个字段，并把它们记进 `ProbeResult.checks`。不可用的值（相对路径、`/`、含 `..`、
非正数或非有限的超时）在 acquire **之前**拒绝，`reason` 为 `probe_failed`。门禁自己的 `probe_timeout_s` 参数不合法则是 `protocol`
（那是调用方的错，不是探针失败）。其中"`/` 不算 guest 路径、予以拒绝"这一处行为变化集成者已接受（第 13 条），无需改动。

对两个真实 provider 的含义：
- Docker：探针的 `workdir` 只有恰好等于 `env.meta.workdir` 时通过（空操作），其他值门禁失败。
- Firecracker：vsock 传输没有 `workdir`，任何设置了 `workdir` 的探针都会让门禁失败。在 guest agent 协议加上工作目录之前，
  Firecracker 环境的探针不能带 `workdir`。

## 7. `SandboxError` 没有机器可读的原因

**裁决**：`SandboxError(message, reason)`，`reason` 取自 `core.SANDBOX_REASONS`。sandbox 包里**每一个** raise 点都必须设 `reason`；
调用方按 `reason` 分支，不按消息文本。

**落实**：
- `sandbox/reasons.py` 把 core 的元组里的名字各绑定一次（core 只发布元组），raise 点只能引用名字，拼错会直接 `NameError`。
- `tests/sandbox/test_reasons.py` 用 `ast` 扫描整个包：每一处 `SandboxError(...)` 或其子类的构造，第二个参数必须解析为
  `SANDBOX_REASONS` 里的字符串；子类裸抛时取它的默认 `reason`；转发 `reason` 的辅助函数（Docker 的 `_call`）在**调用处**检查。
  这个扫描做过变异验证：去掉一个 raise 点的 reason、给 `_call` 传一个不在词表里的 reason，测试都会失败。
- `SlotTimeout` 的默认 `reason` 是 `acquire_failed`：它是等槽位，不是 guest 命令超时，所以不是 `exec_timeout`。它仍是 `TimeoutError`。
- **`exec_timeout` 在 sandbox 包里没有任何 raise 点**，这是有意的：`Sandbox.exec` 把 guest 超时作为 `ExecResult.timed_out` 返回，
  由调用方决定含义；runner 对 guest runner 超时抛 `exec_timeout`。探针超时是 `probe_failed`。

完整的 raise 点 → reason 映射见 `sandbox/reasons.py` 的模块 docstring 和设计说明 §3。

**原先的局限已消除（请求 A，第 14 条）**：`core.SandboxError` 现在是 `SandboxError(message, reason=None, detail=None)`。
sandbox 包里凡是**因为别的失败而销毁沙箱**、且这次销毁本身可能失败的地方，抛出的 `SandboxError` 都带
`detail={"cleanup_verified": bool}`，`True` 只在 provider 确认回收时成立。`reason` 仍然是失败的原因，不新增 reason；
探针失败且回收未能核实就是 `reason == "probe_failed"`、`detail["cleanup_verified"] is False`。

三种情形要分清，调用方按 `detail` 是否存在来分：

| 情形 | `detail` | 例 |
|---|---|---|
| 从未持有沙箱 | 没有（`None`） | env 被拒绝、`acquire` 失败、探针在 acquire 之前被拒 |
| 持有过，已销毁并确认 | `{"cleanup_verified": True}` | 漂移的恢复，回收成功 |
| 持有过，销毁未确认 | `{"cleanup_verified": False}` | 漂移的恢复，`release` 返回未确认或抛异常 |

落实的位置（静态检查见下）：

| 位置 | 触发 | 回收 | `detail` |
|---|---|---|---|
| `provider.restore_and_probe` | 探针失败、门禁内部出错 | `_cleanup_after_failure` → `Sandbox.destroy()` | `cleanup_verified`，true 或 false |
| `firecracker.acquire` | `snapshot/load` 或 `resume` 失败 | `_discard`（交给 supervisor） | `acquire_failed` + `cleanup_verified` |
| `firecracker.prepare` | guest agent 一直没有就绪 | `_discard` | `acquire_failed` + `cleanup_verified` |
| `docker.release` | `destroy` 抛异常 | 抛 `cleanup_unverified` | `cleanup_verified: False` |
| `firecracker.release` | `terminate` 抛异常 | 抛 `cleanup_unverified` | `cleanup_verified: False` |
| `provider.Sandbox.destroy` | `release` 返回的不是 dict | 抛 `protocol` | `cleanup_verified: False` |

`tests/sandbox/test_reasons.py::CleanupDetailTests` 用 `ast` 扫描整个包，检查四件事：
(1) 调用 `destroy` / `release` / `terminate` 的函数只能是句柄的 `destroy`、provider 的 `release`，或登记在案的回收辅助函数
（`provider._cleanup_after_failure`、`firecracker._discard`）；(2) 每个辅助函数的调用点数量与登记的一致；
(3) 每次调用的结果都必须进入错误的 `detail` 或经 `attach_cleanup` 挂到错误上，否则判为 "lost"；只有两处明示豁免：
`restore_and_probe` 的中断路径（见下）和 `prepare` 成功末尾的交还（之后没有错误可挂）；
(4) 每个 reason 为 `cleanup_unverified` 的 raise 点，`detail` 里必须是字面量 `cleanup_verified: false`。
这些检查自带变异测试：在内存里改掉源码（去掉 detail、丢掉回收结果、删掉回收调用、去掉 `cleanup_unverified` 的 detail），
对应检查必须失败。

**仍然存在的局限（已登记，不是请求）**：
- `restore_and_probe` 的中断路径（`KeyboardInterrupt` / `SystemExit`）：沙箱照常回收，但异常类型不是我们的，无法挂 `detail`，
  这次回收的结果调用方拿不到。检查里以 `RERAISED` 明示豁免，测试 `test_an_interrupt_keeps_its_type_but_still_releases` 固定这个行为。
- Docker 在 `create` 失败后删掉的 spec 目录是宿主上的临时文件，不是沙箱：`create` 抛异常时什么都没拿到，所以那个错误不带 `detail`。
- Firecracker 的 `prepare` 在模板 VM 启动之后、guest agent 检查之前失败（例如 `/actions/start` 之后的请求失败、等待 Running 超时），
  以及打快照失败、快照文件缺失时，**没有**交还模板 VM，也就没有回收结果可挂。这是既有行为，本次没有改（见文末"观察"）。

## 8. 【接缝，runner】`SandboxedWorkload` 的默认路径不跑恢复后探针

**裁决与落实（runner 侧，集成者完成）**：默认的 `restore` 现在是 `restore_and_probe`。调用方注入自己的 `restore` 时，
由调用方负责，并记为 `probe_gate: "injected"`。

**sandbox 一侧**：`gated_restore(provider, **gate_options)` 仍然提供，给其他同形状的注入点用。
从 sandbox 一侧修掉的测试：`test_default_restore_runs_the_probe_and_drift_never_reaches_the_rollout` 断言 `reason == "probe_failed"`，
在门禁设 `reason` 之前它拿到的是 `None`。

**提出时的实测（一次性脚本，不是测试）**：把环境唯一的数据文件在恢复后换成别的内容，runner 的默认 `restore` 照常跑完，
guest 里读到的是被改过的文件；换成 `gated_restore` 则拒绝且没有残留沙箱。

## 9. 【接缝，runner】每次 `exec` 传的 `workdir`，两个真实 provider 都表达不了

**裁决与落实（runner 侧）**：采用了原请求的 (a)。runner 不再逐次传 `workdir`；工作目录就是 `env.meta.workdir`，
显式传入的 `workspace` 与之不同时是 `ContractError`。guest 里的 runner 需要别的目录时自己 `cd`。

**sandbox 一侧不变**：Docker 只在 `workdir` 等于 `meta.workdir` 时放行，Firecracker 一律拒绝。这条接缝不再是两个真实 provider
承载 runner 的障碍。

## 10. 【接缝，runner】staging 用 `sh -c <脚本>`，对 guest 镜像有隐含要求

**状态**：机制没有变。runner 的 docstring 现在写明 guest 需要 `sh`、`mkdir`、`dirname`、`printf`、`base64`、`cat`，
文件以 base64 走位置参数，受 guest 命令行长度限制；大文件的 staging 方式仍不存在。

**sandbox 一侧**：`FakeProvider(handlers={"sh": fn})` 可以给 fake 注册一种命令，不起子进程。这只证明控制流，不证明真实镜像里有这些程序。

## 请求与观察（本次落实时发现）

### A. 探针失败后的回收结果需要机器可读 —— **已批准并落实**

**裁决（集成者）**：`core.SandboxError` 增加第三个构造参数 `detail`（可选 dict，只放摘要、布尔、计数这类机器可读的事实，
不放数据和密钥；非 dict 抛 `ContractError`）。凡是失败后销毁沙箱、且销毁可能失败的 raise 点，都要带
`detail={"cleanup_verified": <bool>}`；探针失败的情形保持 `reason="probe_failed"`，不新增 reason。

**落实（sandbox 一侧，2026-11-28）**：见第 7 条的表和 `tests/sandbox/test_reasons.py::CleanupDetailTests`。
主要位置是 `restore_and_probe`；同一规则也落到了 Firecracker 的两处交还和两个 provider 的 `release` 上。
`tests/runner/test_runner.py::…test_failed_restore_leaves_a_record_and_nothing_held`（runner 把 `exc.detail["cleanup_verified"]`
抄进记录）随之通过。下面的"提出时的现状"保留作为记录。

**提出时的现状**：探针失败、且随后 `destroy` 未能核实时，调用方只能从 `reason == "probe_failed"` 知道前者；后者（沙箱可能仍被持有、仍被跟踪）
只在消息文本里（`cleanup_verified=false`）。按第 7 条"不按消息文本分类"的原则，这是一个缺口。
曾建议二选一：允许 `SandboxError` 带一个结构化的 `detail`；或者认可"探针失败优先，回收结果另查 provider"并写进契约。

### B. `core.bundles._guest_path_or_none` 拒绝的是字面量 `\0`，不是 NUL 字节 —— **集成者已修**

**裁决与落实（集成者）**：core 现在拒绝真正的 NUL 字节，`tests/core/test_core.py` 里有对应的用例
（`guest_path` 为 `"/data/\x00.db"` 时 `ContractError`）。sandbox 一侧不需要改动。

**提出时的实测（2026-11-28，本机）**：`_guest_path_or_none("/a\x00b", "x")` 原样返回，而 `"/a\\0b"`（反斜杠加零两个字符）被拒绝。
源码里写的是 `"\\0" in value`。结果是一个含真正 NUL 字节的 `mount` / `guest_path` / 探针 `workdir` 能通过契约校验。
sandbox 的探针门禁自己检查的是 `"\x00"`，所以门禁这一层不受影响；但 `guest_location` 本身会放过它。

### C. runner 的 `finally` 直接调 `provider.release(sandbox)`，绕过了 `Sandbox.destroy()` —— **集成者已修**

**裁决与落实（集成者）**：runner 的 `finally` 现在经句柄销毁（句柄有 `destroy()` 时调用它），销毁抛异常时不再盖掉 rollout 自己的异常，
并把 `cleanup_error` 和 `sandbox_may_be_held: True` 记进记录。sandbox 一侧不需要改动。

**提出时的现状**：`runner/sandboxed.py` 的 `run()` 在 `finally` 里调用 `self._provider.release(sandbox)`，而不是 `sandbox.destroy()`。
后果（读代码得到，未单独实测）：句柄的 `destroyed` 标志和 `cleanup_verified` 不会被更新；
`release` 抛异常时会盖掉 `try` 里原来的异常。

### 观察（不是请求，供判断）

- Firecracker 的 `prepare` 只在"guest agent 一直没有就绪"这一处交还模板 VM。模板 VM 启动之后的其他失败路径
  （`/actions/start` 之后的请求失败、等待 Running 超时、暂停或打快照失败、快照文件缺失）不交还，模板 VM 可能留在节点上。
  本次只按要求给**已有的**回收挂 `detail`，没有给这些路径新增回收，因为那是对"需节点验证"代码的行为改动，不在这次范围内。
  如果要补，做法是把 `prepare` 的启动与快照两段包进一个 `except BaseException`，调用 `_discard` 并 `attach_cleanup`，
  `tests/sandbox/test_reasons.py` 里的登记表（`CLEANUP_CALLS`、`STAMPED`）会随之要求更新。

## 附：不算请求的两点观察（保留）

- `core.bundles.PROVIDERS` 里有 `qemu`，没有任何实现，`STATUS.md` 里也没有对应的行。
- `Sandbox.destroy()` 返回的 `cleanup_verified` 总是布尔值（provider 没明确说"已核实"就是 `False`）。这是有意的：
  这个字段是"是否核实过"的声明，不是测量值，所以不适用"缺值为 `None`"。
