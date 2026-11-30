# RSI-Harness platform

垂域 agent harness 的演化平台。模型权重固定，演化的是 agent 的软件层：
指令、工具与控制流、知识、skill、语义建模、路由。

- 规划：[`../docs/rsi-harness-plan.md`](../docs/rsi-harness-plan.md)
- 垂域与虚机沙箱专题：[`../docs/telecom-nlq-and-vm-sandbox.md`](../docs/telecom-nlq-and-vm-sandbox.md)
- 约定：[`AGENTS.md`](AGENTS.md) · 状态：[`STATUS.md`](STATUS.md) · 决策：[`DECISIONS.md`](DECISIONS.md)
- 命令行用法：[`../README.md`](../README.md#命令行)

## 开发

```bash
# 首次：用 uv 建一个独立的 Python 3.12（不要用系统的 3.9）
uv venv --python 3.12 .venv
# 测试（全部；只跑一个模块时必须带 -t .，否则包内导入会失败）
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -t .
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests/optimizer -t .
# 端到端冒烟（脚本化模型，只证明控制流）
PYTHONPATH=. .venv/bin/python -m rsi_harness.cli dataset --out data/generated/telecom-seed0
PYTHONPATH=. .venv/bin/python -m rsi_harness.cli smoke --dataset data/generated/telecom-seed0 \
    --run-dir runs/smoke-1 --allow-underpowered
```

只依赖标准库。测试不联网，不需要 Docker 或模型服务。

## 目录

```
rsi_harness/
  core/         契约与记录类型（集成者维护）
  eval/         指标、配对统计、结果级确定性检查
  optimizer/    变异、谱系归档、反思式提案、代际循环与门禁
  curriculum/   失败模式课程
  sandbox/      Provider 接口、恢复分级、fake / docker / firecracker、能力探测、并发池
  model/        模型池网关与 OpenAI 兼容 HTTP 客户端
  runner/       rollout、套件运行、测试集封条、沙箱内运行
  workloads/    telecom_nlq（合成环境）；bird 未实现
  node/         节点侧部署件（集成者）：RSI-Infra 节点配置、客体 runner、Docker 节点检查
  cli.py        dataset / smoke / evolve / freeze / final-test / report
  scripted.py   冒烟用的脚本化模型与提案（测试夹具，不是模型）
tests/          unittest，按模块分目录
research/       lit 文献卡片、experiments 实验协议、notes 接口请求与发现
examples/       电信问数的样例（只有 train 任务，不含数据库）
recipes/guest/  节点检查用的客体镜像配方
scripts/        无 Python 的节点探测脚本；node_docker.sh（Docker provider 的节点检查）
```

## 当前状态

见 [`STATUS.md`](STATUS.md)。一句话（2026-11-30）：全部模块的控制流在本地测试里是通的（594 个测试，CI 在 Linux x86 / arm 上也通过），
端到端冒烟在脚本化模型上走完了"演化 → 冻结 → 花掉封条 → 报告"；Docker provider 在 x86 托管 runner 上对真实 Docker 跑通过一次
（无模型的夹具负载，创建一个容器中位约 0.25 s，CI 每次推送都跑）；没有启动过任何虚机，没有连过模型服务，
"演化是否有效"没有任何证据。
