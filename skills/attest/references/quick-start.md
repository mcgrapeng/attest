# attest 使用卡片

> 一张卡：什么时候用、怎么用、结果怎么读。
> 详细判据见 [criteria-spec.md](criteria-spec.md)，计划的写法见 [workflow.md](workflow.md)。

## 它是什么

**把你仓库自己已经有的东西跑一遍，然后告诉你哪些交付前提还没被证明。**

它做两件事：

| 做什么 | 谁做不了 |
|---|---|
| **核对** —— 计划里每个「钉」指向的文件和**用例名**是不是真的存在 | 只有机器能查。人看不出来。 |
| **判定** —— 用你仓库自己的测试车道、覆盖率闸、对账脚本，25 条判据逐条给证据 | 只有机器能分「测过了」和「没测到」。 |

它**不生成**测试计划，也**不生成**测试 —— 生成是 agent 的活（它读过需求，知道期望值）。
它也**不判**「能不能交付给客户」：安全、性能、产品行为、运维、并发、规模这 8 项按设计不判，
报告每次都列出来问谁认领。

## 什么时候用

| 场景 | 命令 | 耗时 |
|---|---|---|
| 拿到一份需求测试计划，核对它跟代码对不对得上 | `req_plan.py check` | 0.08 秒 |
| 交付前，问「我到底测到了什么」 | `readiness.py` | 小仓库约 1 秒；大仓库取决于**它自己的测试车道**（实测 3–7 秒；要连 PG + 向量库的 itest 车道另算） |
| 改了代码，问「这次是好是坏」 | `readiness.py --snapshot` + `--compare` | 同上，两次 |

耗时的构成要说清楚：attest 自己那份（读代码、算判据）在 10 秒以内，**大头是它
驱动你仓库的测试与覆盖率闸门**。所以「有没有进度」很重要 —— 2026-12-29 起
逐闸门/逐测试文件的进度打在 stderr（stdout 留给报告正文与 `--json`）。

### 什么时候**不**用

:::important
**你已经有 CI + 覆盖率闸 + 变异测试，团队也不写「需求级测试计划」这玩意儿 ⇒ attest 对你几乎没用。**
:::

它诞生于一个具体场景：**模块有跨存储一致性（PG + 向量库）+ 大量判定点 + 交付前要问
「哪条需求还没测到」**。普通 CRUD + 单元测试覆盖率闸 ⇒ Sonar / Codecov / PIT 更成熟。

## 怎么用

### 1. 核对计划（最快，0.08 秒）

```bash
python3 ~/.agents/skills/attest/scripts/req_plan.py check <计划文件> --repo <仓库根>
```

例：

```bash
python3 ~/.agents/skills/attest/scripts/req_plan.py check \
  docs/agent-memory-delivery-test-plan.md --repo .
```

**它抓什么**：钉指的文件不存在、**用例名不在那个文件里**、维度没答、豁免没写理由。

> agent 写计划最常见的失败是「钉的用例名其实不存在」—— 人看不出来，只有机器能查。

### 2. 交付前体检（readiness）

```bash
python3 ~/.agents/skills/attest/scripts/readiness.py <模块路径> --repo <仓库根>
```

例：

```bash
python3 ~/.agents/skills/attest/scripts/readiness.py service/src/agent-memory --repo .
```

常用开关：

| 开关 | 用途 |
|---|---|
| `--plan <文件>` | 带上需求测试计划，激活「计划相对」类判据（`requirement` / `plan-alignment`） |
| `--json` | 机器可读输出 |
| `--snapshot` | 把这次结果存成快照（**显式要求才写盘**）。不带文件名 ⇒ `<仓库根>/.attest/<模块名>.json`（按模块分开） |
| `--compare` | 与上次快照比，报变好 / 变差 / 新暴露 / 信号丢了。不带文件名 ⇒ 同上的默认位置 |
| `--database-url` | 跨存储判据要连 PG（默认取 `POSTGRES_URL`） |
| `--include-itest` | 把集成测试车道也算进覆盖率 |

**它要什么前置条件**（缺了就判「未实测」，不会假装通过）：

- Python 3.11+，无第三方依赖
- 目标仓库依赖装好（attest 跑那个仓库的 test 命令）
- 跨存储模块要能连上 PG 与派生存储（向量库 / 对象存储）

### 3. 趋势对比

```bash
python3 ~/.agents/skills/attest/scripts/readiness.py src/auth --repo . --snapshot
# ...改代码...
python3 ~/.agents/skills/attest/scripts/readiness.py src/auth --repo . --compare
```

**`fail → untested` 算变差**，不是变好 —— 上次报红的问题这次没测了，看着像进步，
其实是「你不再看它了」。

## 结果怎么读

报告分四档：

| 档 | 含义 | 你该做什么 |
|---|---|---|
| **实测通过** | 真的跑出来了，有证据 | 不用管 |
| **静态信号** | 读源码得出的，**不能单独支撑「通过」** | 看看就好 |
| **未实测** | 缺条件，报告**点名缺什么** | 补条件，或者接受这个缺口 |
| **不判** | 按设计不判（安全 / 性能 / 产品行为…） | 找人来认领 |

**退出码**：

| 码 | 含义 |
|---|---|
| `0` | 没有阻塞项，且关键判据测到了 |
| `1` | 有阻塞项，或关键判据（测试是否绿）没测到 |
| `2` | 识别不出这个模块（Rust / Go 目前会这样） |

### 最值钱的几条判据

其余多是常规体检。这几条是别的地方不会告诉你的：

| 判据 | 回答什么 |
|---|---|
| `error_paths_unexercised` | 错误处理块**被测试走到过没有** |
| `error_handling_unobservable` | 出错**有没有留信号**（日志 / trace / 指标） |
| `plan-alignment` | 计划的「钉」与代码**对不对得上** |
| `decision-coverage` | 判定点**有没有钉**（高危四类强制：错误路径 / 资源 / 状态 / 丢弃） |
| `fault_tolerated` / `no_half_state` | 依赖故障**能不能容忍**、会不会留**半成品状态** |
| `data-flow` / `data-accuracy` | **跨存储**数据有没有漂 |

:::note
所有闸门类工具（Sonar Quality Gate、PIT、Codecov）在「测不到」的地方会给绿灯。
attest 给的是「未实测 + 缺什么条件」，并且点名缺哪一项。
:::

## 它不改你的仓库

- `readiness.py` **只在 `--snapshot` / `--compare` 显式要求时**写 `.attest/last.json`
- `req_plan.py check` **完全只读**
- 生产代码里**零写盘出口**（2026-12-20 收缩后；此前 6 个生成命令都有写盘面，
  `scaffold` 曾出过路径穿越与代码注入两个安全问题）

## 和你已有的东西是什么关系

```
ai-testing-system / testkit  →  这个项目该有哪些车道、阈值多少
                                  ↓
attest readiness              →  这个模块现在测到了什么、缺什么
```

上下游，不冲突。那套是「选工具、搭门禁」，attest 是「跑一次看看证据状态」。

## 一句话记住

:::tip
**attest 不告诉你「你做得好不好」，它告诉你「哪些你以为测过的地方，其实没测」。**
:::
