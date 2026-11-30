# 决策日志

格式：日期 · 决策 · 理由 · 代价或风险 · 可推翻条件。

## 2026-11-28

- **D01 新建 `platform/` 工程，而不是在 RSI-Infra 的 zip 包上继续改。**
  理由：RSI-Infra 仓库只有 LFS 指针和两个交付包，没有可演进的 Git 历史；v0.4.0 的演化内核
  （单链、清洗反馈、窄可演化面）需要重写而不是修补。
  代价：现有 `sandbox_platform` 需要通过适配层接入，短期有两份代码。
  推翻条件：如果 RSI-Infra 恢复为活跃的源码仓库，考虑把 `platform/` 并回去。

- **D02 Python 3.12，标准库优先，`unittest`。**
  理由：与 RSI-Infra 的"标准库 bootstrap"一致；现场离线部署依赖越少越好；统计计算规模很小，不需要 numpy。
  代价：bootstrap 重采样在纯 Python 里慢，上万次的 重采样需要控制规模或以后加 numpy。
  推翻条件：统计模块的性能成为实验瓶颈时允许引入 numpy。

- **D03 契约先行：`core/` 先定，其他模块并行开发。**
  理由：多 agent 并行时，接口漂移是最大的集成风险。`Trial`、`Task`、四个 Bundle 是所有模块的共同语言。

- **D04 提案模型只能看 `train` 轨迹，但 train 轨迹给完整的。**
  理由：v0.4.0 把反馈清洗到只剩工具名和退出码，提案模型基本是盲改；GEPA 类方法的核心是读完整轨迹做诊断。
  防泄漏靠 split 隔离和 canary，不靠削弱信号。这是一个待验证的判断（实验 E1）。

- **D05 虚机是快照、恢复、归属的单位，容器是打包单位。**
  理由：客户代码可信，虚机的价值不在防逃逸，而在与客户环境一致、整机快照含内存、内核级依赖。
  代价：多一层运维。需节点验证。

- **D06 恢复分级 L0–L5，任务声明最低需要的级别。**
  理由：问数任务以只读为主，绝大多数 rollout 只需要 L0–L2；把编译和重建放在 rollout 路径之外。

- **D07 本机不做任何真实容器/虚机/模型调用，相关能力一律标"需节点验证"。**
  理由：macOS 上没有 Docker 和 KVM；mock 跑通不等于平台可用。

- **D08 先做合成电信环境，作为平台自己的回归集。**
  理由：客户数据不出场，公开数据里没有找到电信问数基准；平台需要一个不依赖客户数据的回归套件。

- **D09 `test` 划分用一次性封条：封条绑定候选摘要、任务集摘要、模型身份、环境身份，只能用一次。**
  理由：拿测试集在多个候选里挑最好的，就是多重比较泄漏，留出集数字从此没有意义。封条是随机令牌，持有即授权。
  代价：每换一次候选或模型版本都要重新封一次，流程多一步。

- **D10 rollout 只拿得到任务的 gold-free 视图（去掉 gold、tags、meta），评分在 rollout 之外用完整任务做。**
  理由：`meta.expected` 和 `tags` 同样会泄漏答案和失败类别。进沙箱的 `task.json` 连这些键名都不带。

- **D11 三类失败分开记：模型/沙箱传输失败 = `infra_failed`（不计分、不算一次尝试）；rollout 超出墙钟预算 = 正常计分的失败（空输出得 0 分，`meta.timed_out`）；workload 自身的 bug = 直接抛出。**
  理由：把模型服务抖动算成 agent 失败会给评分加噪声；把 agent 死循环算成基础设施故障则让坏候选不被惩罚。

- **D12 模型身份 = 目录里声明的 `(name, fingerprint)`，外加服务端实际返回的 `served` 字符串。**
  理由：fingerprint 是运维声明，平台无法验证它描述的是权重。能做的只有两件事：目录声明了允许的 `served` 集合时，越界即 `EvidenceError`；同一个 rollout 内 `served` 变化即基础设施失败。
  代价：服务端不返回模型名、目录又没声明集合时，静默升级检测不到。这是已知盲区。

- **D13 模型调用重试只针对传输层可重试错误（408/409/425/429/5xx/连接失败），有上限，指数退避。**
  理由：4xx 和畸形响应重试也不会好，只会浪费预算。超预算的最后一次调用先记账再抛 `BudgetError`。

- **D14 数据摘要和确定性检查结果先落在 `Trial.meta`，暂不改 `core` 契约。**
  运行器写 `meta["dataset_digest"]`（按 split 取任务集摘要），`eval.stats.compare` 在它在场时要求一致。
  检查结果写 `meta["checks"]`，另加一个数值分 `check_violations`（失败项数）；`unknown` 既不算失败也不算通过。
  理由：其他模块并行开发期间不动 `core/`；等各模块交付后再评估是否升级为正式字段。
  代价：`dataset_digest` 缺席时 `compare` 无法区分"没记录"和"一致"。平台自己产出的 Trial 总会写它。

- **D15 云上验证分两步：先用免费的 Docker 节点验证 A 类需求，KVM 先探测再决定。**
  见 `research/notes/cloud-test-resources.md`。免费资源上测出的是正确性，不是容量；规模数字不进对客户的承诺。

- **D16 `Trial.tokens` 的键名固定为 `prompt_tokens` / `completion_tokens` / `total_tokens`**，与模型网关、提案器一致。缺值仍是 `None`。
  理由：三个模块此前各写各的（`total`、`total_tokens`、`prompt`），优化器的 token 预算因此永远算成"未测量"。

- **D17 `latency` 和 `cost` 两个分只由运行器产生**：`latency` = rollout 墙钟秒数，`cost` = token 用量 × 声明的单价（没配单价就没有这个分）。scorer 定义这两个名字直接报错。
  理由：两处各派生一次会得到两个不同的数；E2 的第二目标依赖它。

- **D18 `OptimPolicy.gates` 从契约里删除**；`primary_metric`、`train_minibatch`、`lower_is_better` 从 `meta` 提升为带校验的正式字段。
  理由：一个被序列化却不影响行为的字段会让人以为"写了就会执行"；决定晋升的值放在自由格式的 dict 里，拼错键名只会静默用缺省值。门禁集合由硬规则固定，不可配置。

- **D19 `AgentBundle.root` 是文件系统路径，内容只能通过 `core.load_files()` 读取**，它逐文件核对 sha256。
  理由：循环自己读盘时，"文件和 bundle 对不上"只能在启动后发现。

- **D20 同一份 val 上每做一次晋升判定，阈值就收紧一次（Bonferroni 式，`alpha / 已做判定次数`）。**
  理由：E3 的 G4 指出 bootstrap p 值没有多重比较校正，连续多代只在同一个 val 上显著会放大误报。
  代价：偏保守。正规的解法是序贯设计（始终有效的置信序列），没有实现。

- **D21 环境数据条目的客体位置由契约定义，并进入环境身份。** `guest_path` 优先；否则 `mount` + 资产 `path` 的文件名；都没有则不放进客体。`EnvBundle.identity` 的每个数据条目带 `guest`（位置或 `None`）。
  理由：此前同一份数据挂在两个路径是两个不同的环境，但 `Trial.env` 完全一样，对比时会被当成一致。
  注意：这改变了一个旧断言（"资产改名不改变身份"）。改名会改变 agent 打开的路径，所以它本来就该是另一个环境。

- **D22 `writable` 从布尔改为三态：`False` / `"empty"` / `"seeded"`。** `"empty"` 是每次 rollout 一份全新的空可写空间，不恢复任何状态，不抬级别；`"seeded"` 是播种后按存储快照或分支恢复的数据目录，抬到至少 L3，且必须有位置。`true` 归一为 `"empty"`。
  理由：一个布尔盖住了两件事。按旧规则 Docker（只到 L2）上任何可写数据的环境都拿不到沙箱，而"可写临时空间、每次从干净状态开始"并不需要 L3。没有既存的旧记录，所以不存在 `true` 的历史归属问题。

- **D23 四条小的契约修订。** (a) `network` 只接受 `none` / `internal`：`external` 没有任何 provider 能兑现。(b) `TEMPLATE_BEHAVIOURAL_KEYS` 里的键 provider 必须兑现或拒绝，其余键可以忽略；`template.digest` 是构建方的声明，平台不校验（`core.template_digest` 提供算法，由尚未实现的 L4 构建流水线产出）。(c) 探针可带 `workdir` 和 `timeout_s`；provider 兑现不了时门禁失败，不得忽略。(d) `SandboxError` 增加 `reason`（取值见 `SANDBOX_REASONS`），调用方不得按消息文本分类。

- **D24 沙箱化运行器默认过恢复后探针门禁，且不再逐次传 `workdir`。** 默认 `restore` 是 `restore_and_probe`：声明了探针的环境必须全部匹配，没声明探针的环境直接拒绝。注入自己的 `restore` 的调用方接管门禁责任，记录为 `probe_gate: "injected"`。工作目录取 `env.meta.workdir`。
  理由：此前的默认路径直接 `acquire`，`env.probe` 一条都不跑，违反"恢复漂移不得进入 rollout"。测试用的是桩 provider 和桩环境，所以看不出来。v0.4.1 的 execute 和 vsock 协议都没有工作目录参数，逐次 `workdir` 只有 fake 能表达。
  代价：guest 里需要 `sh`、`mkdir`、`dirname`、`printf`、`base64`、`cat`；文件经 argv 传递，受命令行长度限制，大文件的 staging 方式尚无。

- **D25 任务集摘要与顺序无关（`core.tasks_digest`），封条和 `EvalBundle.public_view` 共用。** 重复任务计数。
  理由：同一批任务换个顺序是同一个任务集；依赖顺序的摘要会让调用方在封条上得到费解的不匹配。

- **D26 主指标以 `EvalBundle` 和 `OptimPolicy` 一致为准，不一致即 `ContractError`（`core.check_primary_metric`）。** `lower_is_better` 是完整替换，不与缺省列表合并。

- **D27 `verify_token` 只是预检，永不消费封条；test 评估必须走 `run_final_test`，它在第一次 rollout 之前消费。** 运行器提供 `seal_verifier()` 作为现成的预检回调。
  理由：只靠回调校验，同一个封条可以被重复使用。

- **D28 Bonferroni 校正接受 p 值下限带来的硬上限。** bootstrap p 不低于 `2/(n_resamples+1)`（默认约 0.001），α=0.05 时第 51 次判定起没有候选能晋升。循环不自动放大 `n_resamples`。
  理由：这是保守方向。解法是换新的 val 任务另起一轮，而不是在同一份 val 上无限次判定。

- **D29 两条自由形式的约定转为正式约定。** (a) canary 键名定为 `task.meta["canary"]`（字符串）或 `task.meta["canaries"]`（非空字符串列表），`Task.from_dict` 校验类型；gold-free 视图不带 `meta`，所以 canary 不会进入 rollout。(b) 轨迹事件的最小 schema 写在 `runner.workload.Workload.run` 的 docstring 里：`tool`（或 `name`）必填，`arguments` / `result` / `error` / `timed_out` / `truncated` / `returncode`（或 `exit_code`）可选，其余键透传。运行器只校验"是一个列表"。
  代价：schema 只是文档约定。负载少写字段不会报错，只会让提案模型看到更少的信息。

- **D30 运行器提供两个现成的 `rollout_fn` 适配器**：`suite_rollout`（开放划分，走 `run_suite`）和 `final_test_rollout`（test 划分，走 `run_final_test`，封条 token 在闭包里）。
  理由：循环只认 `rollout_fn(candidate_view, tasks, k, seed)`，没有地方放 token；每个调用方手写闭包，就有机会绕过 `run_final_test`。

- **D31 `compare` 的调用约定（对优化器请求第 6 条的补充裁决）**：连续指标做配对 bootstrap，`delta` 是每任务均值之差（b − a），`k > 1` 时先对每任务的 k 次取均值；与 `eval.stats.compare` 的 docstring 一致，并有 `tests/optimizer/test_compare_integration.py` 用真实的 `compare` 覆盖。`regression_slack` 里的指标由循环自己比均值，用未校正的 α。

- **D32 `SandboxError` 增加第三个构造参数 `detail`（可选字典）**，承载机器可读的事实（摘要、布尔、计数；不放数据、不放密钥），非字典抛 `ContractError`。门禁在探针失败后回收沙箱，结果挂在 `detail["cleanup_verified"]` 上；`reason` 仍是 `probe_failed`，不新造原因。
  理由：回收失败以前只出现在异常消息里，调用方无法据此判断"是否还有沙箱被占着"。运行器把它记进 `trial.meta["cleanup"]` / `pop_cleanup()`。静态检查见 `tests/sandbox/test_reasons.py`。

- **D33 接受沙箱负责人的三项决定**：(a) Docker 的 `image` 或 `architecture` 与 `base_manifest` 同时出现时拒绝，取代"base_manifest 胜出"（胜出等于悄悄忽略 `image`）；(b) Firecracker 读取并校验 `architecture`；(c) 探针 `workdir` 为 `/` 时在申请任何沙箱之前就拒绝，与 core 一致。
- **D34 core 的客体路径校验查的是真正的 NUL 字节**，不是两个字符的文本 `\0`。原实现是转义错误，含 NUL 的路径能通过校验。

- **D35 命令行的退出码与"什么都没评出来"的运行。** 0 = 做了要求做的事；2 = 拒绝或输入非法（没有运行，或没有改变任何东西）；3 = 循环跑完了但**没有任何候选被评判**（所有子代都在评判前失败，典型原因是模型服务不可达）。
  理由：循环对这种运行给的状态是 `passed`（它的定义是"每一代都跑完了"），并把基线记成 winner。这在字面上准确，但很容易被读成"有结果"，在 CI 里就是一次成功。所以 `evolve` 返回 3 并打印原因摘要，`freeze` 拒绝为这种运行封条（否则会把 test 封条花在一次没测过任何东西的运行上）。
  没有改循环的状态词：那是优化器的契约，见 `research/notes/integrator-findings.md`。

- **D36 功效不足的运行默认被拒绝。** val 任务数少于 `eval.stats.required_tasks(min_effect, 0.5)` 时，`evolve` / `smoke` 退出码 2。`--allow-underpowered` 可以越过，但 `underpowered: true` 写进 `run.json` 和报告。`min_effect` 的单位是绝对比例（0.1 = 10 个百分点）。
  默认数据集 val 只有 49 个任务，对应的最小可检测效应约 28 个百分点，所以**默认配置下所有运行都会被拒绝**，这是有意的。功效数字来自模型计算，不是测量。

- **D37 模型客户端在第一次用到时才构建。** `freeze` 和 `report` 需要的是 catalog 里的模型指纹（用来做封条的身份），不与模型服务通信，所以不要求 `RSI_MODEL_ENDPOINT`。`final-test` 需要，缺端点时在花掉封条之前失败。
  理由：原来的写法让"冻结一个 winner"依赖一个当时用不上的环境变量，失败消息还指向错误的原因。

- **D38 包内自带的 `baseline/bundle.json` 的 `root` 写成 `"."`**（相对 bundle 自己的目录），不写绝对路径。原文件里是一台机器的绝对路径，仓库换一个位置就对不上。

- **D39 集成者改了别的模块目录两次，都记录在此。** (a) `model/gateway.py` 补一行 `import os`：`HttpChatClient.from_env` 用到 `os` 但没有导入，而这个函数在测试里没有任何调用者，所以"模型测试通过"从未执行过它。(b) `workloads/telecom_nlq/harness.py` 的 `write_bundle_manifest` 改写 `root="."`（D38）。两次都是在原负责人的会话结束、没有人在改该目录时做的，并各补了一个回归测试。其他模块的问题仍然只写 note（见 `integrator-findings.md`）。

- **D40 CI 与探测的三条约定（2026-11-28，仓库公开后首次 CI 的教训）。**
  (a) action 钉到确切的发布标签（`actions/checkout@v7.0.1`、`astral-sh/setup-uv@v10.4.0`），不用滚动大版本标签：`setup-uv` 没有 `v10` 这个标签，首次 CI 四个任务全部死在"Set up job"。
  (b) 探测输出同时写任务日志和步骤摘要：摘要没有公开 API，第一次全绿的结果读不到。
  (c) "节点有没有 KVM"以**实际打开 `/dev/kvm` 并调 `KVM_GET_API_VERSION`** 为准，不以设备存在为准。实测 x86 托管 runner 设备在、用户打不开、免密 `sudo` 放开后可用。
  `sudo` 只用于验证任务，平台代码不得依赖它；客户现场给的是物理机还是虚机、给不给 `sudo`，仍然要按探测结果走。
  探测没有回答的问题：启动虚机、快照恢复、容器启动。见 `research/notes/cloud-test-resources.md` §0。
  (d) 同日第三次改到别人的目录：`scripts/probe_node.sh` 的状态注释和 `tests/sandbox/test_probe.py` 里钉住旧注释的那条断言（`never run on a Linux node`）。脚本跑过之后这句话成了假话；测试改为断言仍然为真的两条限制（只报告设备存在、没见过存储快照的肯定判定）。

- **D41 新增集成者目录 `rsi_harness/node/`，并加第五种状态"已在节点上验证"（2026-11-30）。**
  (a) `node/` 放的是"要让沙箱 provider 在真实节点上跑起来，节点上必须有的东西"：`platform_config`（RSI-Infra 节点配置）、
  `guest_runner`（客体里跑的那一个程序）、`docker_check`（Docker 的节点检查）。配套的 `recipes/guest/Dockerfile`、
  `scripts/node_docker.sh`、`tests/node/`。没有改 `sandbox/` 负责人的任何文件：provider 只做适配，启动和部署件放这里。
  Firecracker 的部署件以后也放这里。
  (b) `AGENTS.md` 的状态词表从四种加到五种。"已在节点上验证"的含义限定为**那次跑通的范围**，证据栏必须写明节点、负载，
  以及没有验证的东西。原来只有"需节点验证"和"本地测试通过"两档，跑通过真实 Docker 的能力没有诚实的位置可放。
  (c) CI 的 `node check - Docker provider` 是**真检查**，不设 `continue-on-error`（探测任务仍是只记录不拦）。只在 x86 `ubuntu-latest` 上跑：
  客体镜像按宿主架构构建，arm runner 暂时只跑单元测试。
  (d) 实测结果（2026-11-30，run `46336909166`）：8 项检查全过，创建一个容器中位 0.246 s。数字和范围写在
  `research/notes/cloud-test-resources.md` §0.1，`STATUS.md` 三行改为"已在节点上验证"。负载是无模型的 `BlindClient` 夹具，
  所以这**不是**"沙箱内演化跑通了"的证据。
  (e) 推送凭据不写进仓库配置：`http.extraheader` 只在推送命令上用 `-c` 临时传入（之前没有持久化，这次推送第一次失败后改回临时传入）。
