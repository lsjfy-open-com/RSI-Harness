# E3 · 方差基线：重复试验的方差、最小可检测效应、需要多少 val 任务

状态：**协议已写，实验未跑**（实验候选）。本文里所有数字都是**用代码算出来的模型量
（MDE、所需任务数）或在合成数据上的模拟**，不是测量。没有任何真实 rollout 的经验数字。

- 代码：`rsi_harness/eval/stats.py`（`min_detectable_effect`、`required_tasks`、`repeat_variance`、`compare`）；
  `rsi_harness/eval/metrics.py`（`summarize`、`answer_consistency`、`consistency`、`check_summary`）
- 测试：`tests/eval/test_stats.py`、`tests/eval/test_metrics.py`
- 起因：规划 C8（单次运行不是测量）与专题 1.5（一致性是主指标之一）

## 1. 问题

平台要在固定模型下判断候选 B 是否优于 A。判断力取决于两件事：

1. 同一任务重复跑，通过与否的方差有多大（候选自身的随机性）；
2. 在这个方差下，多少 val 任务、每任务几次试验，才能把策略规定的最小效应
   （`OptimPolicy.min_effect`）与噪声分开。

E3 回答第 1 点，并用代码回答第 2 点。两者合起来给出"晋升是否可信"的前置条件。

## 2. 协议

1. **固定项**：基线候选（未改动的 agent bundle）、模型身份、环境身份、数据摘要。
   任何一项不同，`compare` / 下面的方差估计都没有意义。
2. **设计**：val 划分的每个任务跑 k=3 次，只有种子不同（s、s+1、s+2）。同一沙箱模板，
   同一恢复级别。
3. **记录**：每个 rollout 一条 `Trial`，由 runner 产出：`scores["score"]` ∈ {0,1, None}、
   `infra_failed`、`seed`、`wall_s`、`output`；`tokens` 用 OpenAI 的键名
   （`prompt_tokens` / `completion_tokens` / `total_tokens`，未测量为 None）；
   `meta["dataset_digest"]`（runner 对每个 trial 都写）；配置了检查时还有 `meta["checks"]`。
   E3 要求给任务配上检查，这样第 6 步能报检查结果的汇总。
4. **预检**：有 `infra_failed` 的任务重跑；同一任务两次 infra 失败则从 E3 里剔除并记录。
   `None` 分数（未测量）不参与估计，也不算失败。
5. **估计**（全部在 `stats.repeat_variance` 里，输入 `metrics.trial_table(trials, "score")`）：
   - 每任务通过方差：`mean_task_var` = 各任务 0/1 结果的无偏样本方差的均值。
   - 任务内相关 `icc` ρ̂：单因素方差分析估计量 (MSB − MSW) / (MSB + (k−1)·MSW)。
     它决定重复试验值多少个独立样本：`k_eff = k / (1 + (k−1)·ρ̂)`。
6. **同时报告**（`metrics.summarize(trials, "score", k=3)`），下面几个量各报各的，不互相替代：
   - pass@1、pass@3：至少一次通过（无偏估计量）；
   - pass^3：三次**每次都通过**（τ-bench 的口径）；
   - 一致性 = `answer_consistency`：三次**答案相同**（专题 1.5 我们自己的口径），见 2.1；
   - `consistency`：三次**分数相同**。在 0/1 分数上它只是"全过或全不过"，仅作参照，不叫一致性；
   - silent_error_rate、`checks`（各检查 passed / failed / unknown 的计数）。

   按专题 1.5，pass^k 和一致性都是问数场景的主指标，但它们不是同一个量。
7. **灵敏度**：在 train 划分上重复一遍。两边 ρ̂ 差很多说明 val 划分不代表整体。
8. **记录到本文第 5 节**：n_tasks、基线通过率 p₀、mean_task_var、ρ̂、k_eff。
   "ρ̂≈0，重复无益"也是结果，照写。

### 2.1 pass^k 与一致性不要混用

| 同一任务的三次结果 | pass^3 | 一致性（答案相同） | `consistency`（分数相同） |
|---|---|---|---|
| 三次都对，答案相同 | 1 | 1 | 1 |
| 三次都错，但都是同一个错数（42、42、42） | 0 | 1 | 1 |
| 三次都错，三个不同的错数（40、41、42） | 0 | 0 | **1** |
| 对、错、错 | 0 | 0 | 0 |

第三行是要点：分数级 `consistency` 把"每次错得不一样"也算成一致，所以它不能当一致性报。
第二行是另一个要点：一致性高不代表对。对运维人员来说"每次给同一个数"本身有价值（专题 1.5），
所以 E3 两个都报，谁也不代替谁。

实现：`metrics.answer_consistency`（比较 `output.answer` 的 value / unit / kind，只比声称了答案的任务；
abstain 与给出答案算不同）和 `metrics.pass_power_k`。上表四种情况都有单元测试
（`tests/eval/test_metrics.py::AnswerConsistencyTests`），是构造数据，不是测量。

不在本协议内的：真实数据、模型服务、沙箱。本机（macOS，无 Docker/KVM）跑不了，
所以第 5 节现在为空。

## 3. 计算结果（模型量，不是测量）

用 venv 里的 Python 实际运行 `stats.min_detectable_effect` 得到。命令：

```bash
cd platform && PYTHONPATH=. .venv/bin/python -c "
from rsi_harness.eval.stats import min_detectable_effect as m, required_tasks as r
for p in (0.2, 0.5, 0.8):
    print(p, [round(m(n, p) * 100, 1) for n in (20, 50, 100)])
print([r(e, 0.5) for e in (0.05, 0.10, 0.20)])"
```

### 3.1 最小可检测效应（绝对百分点；双侧 α=0.05，功效 0.8，k=1）

| 基线通过率 | n=20 | n=50 | n=100 |
|---|---|---|---|
| 0.2 | 35.4 | 22.4 | 15.8 |
| 0.5 | 44.3 | 28.0 | 19.8 |
| 0.8 | 35.4 | 22.4 | 15.8 |

读法：20 个 val 任务、基线通过率一半时，只有 **大于 44 个百分点** 的提升才有八成把握被检出。
一个真实的 +10pp 改进在这个规模下基本看不见。这就是"20 个任务上的显著"不可信的定量含义。

### 3.2 达到给定效应所需的 val 任务数（k=1 / k=3 且试验相互独立）

| 基线通过率 | 5pp | 10pp | 20pp |
|---|---|---|---|
| 0.2 | 1005 / 335 | 252 / 84 | 63 / 21 |
| 0.5 | 1570 / 524 | 393 / 131 | 99 / 33 |
| 0.8 | 1005 / 335 | 252 / 84 | 63 / 21 |

### 3.3 重复试验能换来多少（n=50，基线 0.5；ρ 是假设值，待 E3 测）

| 每任务试验数 k | ρ=0 | ρ=0.3 | ρ=0.6 |
|---|---|---|---|
| 1 | 28.0 | 28.0 | 28.0 |
| 2 | 19.8 | 22.6 | 25.1 |
| 3 | 16.2 | 20.5 | 24.0 |
| 5 | 12.5 | 18.6 | 23.1 |

读法：3 次试验的成本是 3 倍 rollout。只有在任务内相关很低时才换来 1.7 倍的效应分辨率；
ρ=0.6 时只换来 1.17 倍，不如把同样的 rollout 预算花在新任务上（3 倍任务 → 1.73 倍）。
MDE 公式本身假设 k 次试验相互独立（等价于 ρ=0 列），所以 ρ̂ 没测出来之前按 k=1 报 MDE。

## 4. `compare` 的功效模拟（合成数据，不是测量）

生成 n 对独立的 0/1 结果，A 通过率 0.5，B 通过率 0.5+Δ，跑 `compare(n_resamples=500)`，
200 次重复里判为显著的比例。种子固定，脚本如下（约 10 秒）：

```python
import random
from rsi_harness.core import Trial
from rsi_harness.eval.stats import compare

MODEL, ENV = {"name": "synthetic"}, {}
rng = random.Random(12345)
for n in (20, 50, 100):
    for delta in (0.0, 0.10, 0.20, 0.40):
        hits = 0
        for rep in range(200):
            a, b = [], []
            for i in range(n):
                for side, rate, out in (("a", 0.5, a), ("b", min(1.0, 0.5 + delta), b)):
                    out.append(Trial("%s%d-%d" % (side, rep, i), "t%03d" % i, "val", side, None, MODEL, ENV, i, [],
                                     {}, {"score": 1.0 if rng.random() < rate else 0.0}, {}, 1.0))
            hits += compare(a, b, "score", n_resamples=500, seed=rep)["significant"]
        print(n, delta, hits / 200)
```

| n | Δ=0（误报率，名义 0.05） | Δ=0.10 | Δ=0.20 | Δ=0.40 |
|---|---|---|---|---|
| 20 | 0.07 | 0.12 | 0.23 | 0.76 |
| 50 | 0.02 | 0.21 | 0.47 | 1.00 |
| 100 | 0.04 | 0.32 | 0.84 | 1.00 |

每格 200 次重复（表中四舍五入到两位），标准误约 0.02–0.03，所以 0.07 与 0.05 的差别不显著；但功效那一侧的结论很稳：
**n=20 时 +20pp 的真实改进只有 23% 被检出。** 这与 3.1 的 MDE 一致，也说明 `paired_bootstrap`
的 p 值在小样本上偏乐观（见其 docstring）。合成数据满足 MDE 的全部假设；真实数据更差。

## 5. 结果（待填，跑完 E3 才有）

| 项 | 值 | 备注 |
|---|---|---|
| 候选 / 模型 / 环境 / 数据摘要 | — | 未跑 |
| n_tasks（val，剔除 infra 后） | — | 未跑 |
| p₀（基线通过率） | — | 未跑 |
| mean_task_var | — | 未跑 |
| ρ̂ / k_eff | — | 未跑 |
| pass@1 / pass@3 | — | 未跑；至少一次通过 |
| pass^3 | — | 未跑；三次每次都通过 |
| 一致性（`answer_consistency`） | — | 未跑；三次答案相同，含"相同地错" |
| `consistency`（分数相同，仅参照） | — | 未跑 |
| checks（各检查 passed / failed / unknown） | — | 未跑 |

## 6. 决策规则：多少 val 任务和试验之后晋升才有意义

记 p₀ = 基线在 val 上的通过率（0–1 的小数，不是百分数），e = 策略的 `min_effect`。
`min_effect`、`compare` 的 `delta`、`min_detectable_effect` 的返回值、`required_tasks` 的 `effect`
用的是**同一个单位：通过率的绝对小数**（0.10 = 10 个百分点）。要报成百分数时乘 100。

- **G1 任务数（设计门，跑之前就定）**：`n_val ≥ required_tasks(e, p₀)`，且 `n_val ≥ 100`。
  不满足则这一轮运行标记为"证据不足"（underpowered）：不做晋升判定，只归档候选。
  100 的下限来自第 4 节：n=20 时误报 0.07、+20pp 的功效 0.23；n=100 时 +20pp 的功效 0.83。
- **G2 试验数**：k=3 照跑，用来报 pass^3 和一致性（`answer_consistency`）；但 MDE 里的 k 只记
  `k_eff = k / (1 + (k−1)·ρ̂)`。ρ̂ 未测（E3 未跑）时 **k_eff 按 1 算**。
  只有当 E3 测得 ρ̂ < 0.1 且任务数无法再增加时，才用重复试验换功效。
- **G3 逐次比较**：晋升需要同时满足 `compare` 未抛错、`paired_complete` 为真、
  `significant` 为真、|delta| ≥ e、回归检查无退化。任一不满足就不晋升，候选进归档。
  `EvidenceError`（任务集不同、环境/模型/数据摘要不同、有 infra 失败）不得绕过。
- **G4 多次使用 val**：同一 val 划分每被用于一次晋升判定，就多一次比较。
  `paired_bootstrap` 不做多重比较校正。连续多代只在同一个 val 上显著，要按回归套件
  （历史失败集 + 旧任务 + 安全检查）复核后才算数；具体校正留待 optimizer 模块实现。
- **G5 test 划分**：只在冻结后碰一次，不参与上面的任何估计。

## 7. 保留

- MDE 的正态近似在 n<30 时不可靠；上面的模拟比公式更可信，但两者都建立在合成数据上。
- ρ̂ 的 ANOVA 估计量在 20 个任务上分不清 0 和 0.3；E3 的 val 任务数本身也要 ≥ 100 才有意义。
- 合成电信环境（D08）上的方差不代表客户数据上的方差。
