# RSI-Harness

垂域 agent harness 的演化平台：模型权重固定，演化 agent 的软件层（指令、工具、知识、skill、语义建模、路由），
每一步改进带可复核的证据。

- 规划：[`docs/rsi-harness-plan.md`](docs/rsi-harness-plan.md)
- 垂域（电信运维问数）与虚机沙箱专题：[`docs/telecom-nlq-and-vm-sandbox.md`](docs/telecom-nlq-and-vm-sandbox.md)
- 平台代码：[`platform/`](platform/) · 约定 [`platform/AGENTS.md`](platform/AGENTS.md) · 状态 [`platform/STATUS.md`](platform/STATUS.md) · 决策 [`platform/DECISIONS.md`](platform/DECISIONS.md)
- 前期实践（独立仓库）：[lsjfy-open-com/RSI-Infra](https://github.com/lsjfy-open-com/RSI-Infra)

## 状态（2026-11-28）

全部模块的控制流在本地测试里是通的（562 个测试），CI 在 Linux 的 x86 和 arm 上也通过。端到端冒烟能在**脚本化模型**上走完
"演化 → 冻结 → 花掉封条 → 报告"。

**没有启动过任何容器或虚机，没有连过模型服务，"演化是否有效"没有任何证据。**
冒烟里看到的提升是写进测试夹具的，只用来证明控制流。每个能力的状态以 [`platform/STATUS.md`](platform/STATUS.md) 为准。
CI 的探测任务顺带实测了托管 runner 的条件（[`platform/research/notes/cloud-test-resources.md`](platform/research/notes/cloud-test-resources.md) §0）：
x86 runner 上 KVM 可用（要用免密 `sudo` 放开 `/dev/kvm`），arm runner 没有 KVM，两种都没装 Firecracker 或 QEMU。

## 本地开发

```bash
cd platform
uv venv --python 3.12 .venv
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -t .
```

只依赖标准库，不需要联网、Docker 或模型服务。

## 命令行

```bash
cd platform
export PYTHONPATH=.

# 1. 合成电信运维数据集（默认约 199 个任务；--preset small 一秒内建好，四个划分都非空）
.venv/bin/python -m rsi_harness.cli dataset --out data/generated/telecom-seed0

# 2. 端到端冒烟：脚本化模型，只证明控制流
.venv/bin/python -m rsi_harness.cli smoke --dataset data/generated/telecom-seed0 \
    --run-dir runs/smoke-1 --allow-underpowered

# 3. 真实模型池（需要一个 OpenAI 兼容端点；这条路径从未对真实服务运行过）
export RSI_MODEL_ENDPOINT=http://your-endpoint/v1  RSI_MODEL_KEY=...   # 密钥只放环境变量
.venv/bin/python -m rsi_harness.cli evolve --dataset data/generated/telecom-seed0 \
    --run-dir runs/real-1 --catalog models.json --model your-model --allow-underpowered
.venv/bin/python -m rsi_harness.cli freeze     --run-dir runs/real-1
.venv/bin/python -m rsi_harness.cli final-test --run-dir runs/real-1 --token <runs/real-1/frozen.json 里的 token 字段>
.venv/bin/python -m rsi_harness.cli report     --run-dir runs/real-1
```

`models.json` 的形状：`{"<名字>": {"fingerprint": "<固定版本的身份>", "provider_name": "<服务端模型名>", "served_names": ["<服务端模型名>"], "cost_per_mtok": {"prompt": 0, "completion": 0}}}`。

两件会拦住你的事，都是故意的：

- **`--allow-underpowered`。** 默认数据集的 val 只有 49 个任务，检出 10 个百分点的提升约需要 393 个（模型计算）。
  命令行默认拒绝功效不足的运行，而不是给一个"不显著"的结论。
- **test 划分只能碰一次。** `freeze` 生成一个 token（写在 `<run-dir>/frozen.json` 里，不打印到终端），`final-test` 在第一次 rollout 之前花掉它。同一个运行不能冻结第二次。

退出码：0 成功；2 被拒绝或输入非法；3 循环跑完了但没有任何候选被评判（通常是模型服务不可达），这种运行不能 `freeze`。

## 目录

```
docs/        规划与专题文档
platform/
  rsi_harness/   core 契约 · model 模型池 · eval 评测与统计 · runner 运行器与封条
                 optimizer 演化循环 · curriculum 课程 · sandbox 沙箱 provider
                 workloads 负载（电信问数） · cli · scripted（冒烟夹具）
  tests/         unittest，按模块分目录
  research/      lit 文献卡片 · experiments 实验协议 · notes 接口请求与发现
```

`RSI-Infra/` 是独立克隆的仓库，已在 `.gitignore` 里，不随本仓库提交：
`git clone https://github.com/lsjfy-open-com/RSI-Infra.git`（其中两个交付包是 Git LFS 对象）。
