<div align="center">

<img src="https://raw.githubusercontent.com/mcgrapeng/attest/master/skills/attest/assets/banner.svg" alt="attest —— 把一个覆盖率百分比变成一份可审计的证据清单。" width="100%" />

<p>
  <a href="#快速开始"><img src="https://img.shields.io/badge/%E5%BF%AB%E9%80%9F%E5%BC%80%E5%A7%8B-0B0E13?style=for-the-badge&logoColor=white&labelColor=0B0E13&color=2DD4BF" alt="快速开始" /></a>
  <a href="https://github.com/mcgrapeng/attest/issues"><img src="https://img.shields.io/badge/Issues-0B0E13?style=for-the-badge&logoColor=white&labelColor=0B0E13&color=151A22" alt="Issues" /></a>
  <a href="https://skills.sh/b/mcgrapeng/attest"><img src="https://img.shields.io/badge/skills.sh-0B0E13?style=for-the-badge&logoColor=white&labelColor=0B0E13&color=151A22" alt="skills.sh" /></a>
  <a href="./README.md"><img src="https://img.shields.io/badge/English-0B0E13?style=for-the-badge&logoColor=white&labelColor=0B0E13&color=151A22" alt="English" /></a>
</p>

<p>
  <img src="https://img.shields.io/badge/license-MIT-0B0E13?style=flat-square&labelColor=0B0E13" alt="MIT" />
  <img src="https://img.shields.io/badge/python-3.11%2B-326CE5?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/dependencies-none-326CE5?style=flat-square" alt="零第三方依赖" />
  <img src="https://img.shields.io/badge/tests-52%2F52-4ACF7B?style=flat-square" alt="52 / 52 回归套件" />
</p>

[English](./README.md) · **简体中文**

</div>

---

<sub>25 条判据 · 四档证据 · 2 个斜杠命令 · 八项拒绝判定</sub>

覆盖率徽章告诉你**代码跑过了**。
CI 变绿告诉你**套件通过了**。
两者都没告诉你**有没有人会注意到那个 bug**。

> 一个模块做到了 90% 行覆盖。而那条唯一要紧的路 —— 写进第二个存储的那条 ——
> 一个断言都没有。套件是绿的，徽章是绿的，数据已经漂了一个月。这个缺口，
> *绿了但没有证据*，就是 attest 要堵的。

它跑在你自己的机器上，对着你的仓库 —— 没有服务、没有账号、没有遥测。
**你**的测试、**你**的覆盖率闸门、**你**的对账脚本。

<br/>

## 它长什么样

<div align="center">
  <img alt="attest 总览：25 条判据分成 1 项实测通过、6 条静态信号、18 项无信号，旁边是它拒绝判定的八项，下面是一次真实运行的结论行"
       src="https://raw.githubusercontent.com/mcgrapeng/attest/master/skills/attest/assets/hero-overview.svg"
       width="100%">
</div>

<sub>一次真实运行。每条判据要么是你能重跑的证据，要么是一句「它测不了」。</sub>

**四档证据**是整个设计：

<div align="center">
  <img alt="attest 报告的四档证据：已实测、静态信号、未实测、本工具不判定"
       src="https://raw.githubusercontent.com/mcgrapeng/attest/master/skills/attest/assets/evidence-kinds.svg"
       width="100%">
</div>

测不到的判据报**未实测**，并点名缺哪个前提。第三行和那个绿勾之间的差别，
就是这个工具存在的全部理由。

**双向对账** —— 计划与代码互相对，判定点与不变式互相对：

<div align="center">
  <img alt="attest 的双向对账：计划里的判定点列 ⇄ 代码里推导出的判定点，高危判定点 ⇄ 认领它的不变式，不变式 ⇄ 认领它的判定点 —— 每一头都标着是人写还是机器推"
       src="https://raw.githubusercontent.com/mcgrapeng/attest/master/skills/attest/assets/reconcile-2way.svg"
       width="100%">
</div>

## 为什么需要它

覆盖率量的是**执行**。attest 量的是**证据**。这两件事不是一回事，
缺陷就住在中间：

- 被一个「什么都不断言」的测试执行到的行。
- 钉在上个版本改过名的用例上的需求。
- 两个没人比对过的存储。
- 一个会失败的依赖，和一套从没被告知「该怎样」的测试。

所以 attest 用**证据**回答交付问题，分成四档 —— 它拒绝把缺口算成通过。

它也是**只读**的，这是刻意的：故障车道把注入补丁拷进临时目录、跑完即删；
变异车道先把你的代码复制出来再改坏。`readiness.py` 不往你的仓库里写任何东西，
这是产品边界，不是缺功能。

**它从不输出裁决。** 报告末尾固定列出它拒绝判断的八项 —— 需求是否被正确理解、
产品行为、性能、安全、可用性、运维就绪、并发正确性、容量与规模行为 —— 并问每项由谁负责。
交付的决定权留给交付的负责人。名字里刻意避开 *verify*、*certify*、*sign-off*。

## 能力

**证据，不是裁决**

- **四档证据** —— 已实测 / 静态信号 / 未实测 / 本工具不判定。静态信号永远不能单独撑起一个「通过」。
- **「未实测」点名缺哪个前提** —— 缺的依赖、错的模块路径、没给的 `--plan`。它绝不会被四舍五入成通过。
- **门槛归你的仓库** —— attest 驱动**你的**覆盖率闸门，按它的退出码判。通用阈值只是兜底，默认不阻塞。
- **每个数字都能重跑** —— 报告打印它跑过的命令。一条命令，同样的输入，同样的输出。

**检查什么**

- **25 条判据** —— 测试健康、代码形态、跨存储数据、故障容忍、需求覆盖。[完整列表](#它测什么)。
- **双向对账** —— 计划里的判定点与从代码推导出的判定点，两头对；每个高危判定点都要有不变式认领或写明豁免理由。
- **钉要杀得死缺陷** —— 钉「存在」什么也证明不了；attest 在钉的位置改坏源码、跑那个用例。
- **跨存储对账** —— 跑**你**的对账脚本，按租户类型判漂移。生产租户漂移阻塞，测试租户不阻塞。
- **故障车道** —— 往你自己的聚合测试命令里一次注入一个声明过的故障点，与无注入基线比对。
- **反向验证** —— 五个黄金 fixture 各注入一个已知缺陷，检查判据会不会翻红。只输出绿色的工具，得先看它失败过。

**为日常而生**

- **2 个斜杠命令** —— `/attest-check`、`/attest-readiness`。[快速开始](#斜杠命令)。
- **默认档很轻** —— 黄金 fixture 上约 1 秒，attest 自己的 52 套回归上是
  3–7 秒。占时间的**是你仓库的测试车道**，不是 attest 本身（它自己那份
  计划核对是 0.1 秒）。那些「很贵」的开关（`--repeat`、`--mutation-check`）
  多花几秒，不是一杯咖啡的工夫。
- **零第三方依赖** —— Python 3.11+ 就够了。它驱动你的工具链，而不是自己装一套。
- **没有遥测、没有账号、没有服务。** 它跑在你自己的机器上。

## 快速开始

**装进你的 agent：**

```bash
npx skills add mcgrapeng/attest
```

**然后对着任意仓库跑一条命令 —— 四档证据：**

```bash
python3 .agents/skills/attest/scripts/readiness.py src/auth --repo .
```

或者留一份仓库，把斜杠命令也装上：

```bash
git clone https://github.com/mcgrapeng/attest.git && cd attest
python3 install.py
```

安装器把 skill 软链到 `~/.agents/skills/attest` 与各 agent 目录，并把 2 个斜杠命令
链到每个 agent 的命令目录。Python 3.11+ 就够了：工具**没有第三方依赖**，
它驱动你仓库自己的工具链（node、pytest…），而不是自己装一套。

这两条路把 skill 放在不同地方：skills CLI 复制进项目里（`.agents/skills/attest/`），
`install.py` 软链到你家目录（`~/.agents/skills/attest/`）。上面那条命令是家目录那条路；
从 skills CLI 装的，用 `.agents/skills/attest/scripts/readiness.py`。

## 斜杠命令

`install.py` 把 2 个命令链到每个 agent 的命令目录 —— 同一批 2 个文件，4 个目的地。

| 命令 | 做什么 | 耗时 |
| --- | --- | --- |
| `/attest-check <计划>` | 核对计划里每一个钉 —— 文件在不在、用例在不在、维度答没答 | ~0.1 秒 |
| `/attest-readiness <模块>` | 就绪度判定：25 条判据，每条给证据或给「为什么测不了」 | ~1 秒 |

**日常循环就两个命令**：改完计划跑 `/attest-check`，推之前跑 `/attest-readiness`。

```bash
# ~2.5 秒，25 条判据，其中 12 条是实测
python3 ~/.agents/skills/attest/scripts/readiness.py src/auth --repo . \
  --plan <计划文件> --repeat 3 --mutation-check --fault-lane
```

**`--repeat 3` 与 `--mutation-check` 几乎是免费的** —— 多花 1 秒，换回十条每次运行
都判「未实测」的判据。

### 它只核对，不生成

v2.0 起 attest **只有两条命令，没有任何生成器**。计划与测试由 agent 或你写 ——
它读过需求，知道期望值该是什么。只有机器能做的事是：核对钉指向的用例真的存在，
以及判据是实测出来的而不是假设出来的。

这个分工就是生成器被删掉的原因：`new`、`upgrade`、`assign`、`scaffold`、
`reconcile`、`baseline` 全都要写盘，而写盘面正是那两个真安全问题的出处
（路径穿越与代码注入，都在 `scaffold` 那条路上）。**生产代码现在零写盘出口。**

### 在 CI 里

```yaml
name: attest
on: [pull_request]

jobs:
  attest:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: '22'
      - run: npm ci
      - uses: mcgrapeng/attest@v2
        with:
          module: src/auth
```

| 输入 | 默认 | 做什么 |
| --- | --- | --- |
| `module` | — | **必填。** 要检查的模块路径，相对仓库根（`src/auth`） |
| `repo-path` | `.` | 仓库根（当它不是工作区根的时候） |
| `plan` | — | 要对照的需求测试计划 |
| `strict` | `false` | attest 退出 1 时让 job 失败（阻塞项，或关键判据没测到） |
| `comment` | `true` | 把报告发成 PR 评论 |

它把证据清单发到 job summary 与 PR 评论，**默认不拦合并**（`strict: false`）：attest 报
证据，仓库做决定。attest 退出 1（阻塞项或关键判据没测到）时 job 仍然是绿的；
`strict: true` 才让那个退出码把 job 打红。退出码 2 是例外：attest 读不懂这个模块，
那时无论 `strict` 设成什么，action 都会让 job 失败。
跑之前先装好仓库自己的依赖：attest 跑的是仓库自己的 test 命令。

## 它测什么

工具打印 25 条判据的中文名，这里给上英文说法。**实测**＝attest 真的跑了什么；**静态信号**＝
从源码读出来的，而静态信号永远不能单独撑起一个「通过」。

**这 25 条里有 17 条已经有更好的工具了。** 只有三条机制是 attest 自己的：钉必须指向
真实存在的用例、计划里的判定点与代码推导出的判定点双向对账、以及在钉的位置改坏源码
验证那个用例杀不杀得死。其余维度（测试健康、覆盖率、变异测试、表结构 lint、跨存储
对账、需求追踪）报告里会点名**那个做得对的开源工具** —— attest 的版本只是正则加词频
的弱信号，能提醒你，给不了保证。那张「请用这些现成工具」的表，报告里印出来，`--json`
里放在 `recommended_tools`。

最后三条判据是同一个机制的三个侧面：**双向对账** —— 计划与代码互相对，判定点与不变式互相对
认领。每次对账的两头，一头是人写的、一头是机器推的 ⇒ 哪一头漏了，报告会指名道姓地报出来。

| 判据 | 怎么测 |
| --- | --- |
| 测试全绿 | **实测。** 用仓库自己的命令跑模块的测试；只有断言失败才算数 —— setup 报错是环境没就绪，不是代码错了 |
| 测试结果可复现 | **实测。** 同一条车道跑不止一遍，比两次结论：一次绿一次红就是 flaky，不稳的用例会被点名（`--repeat 2`） |
| 失败信息可定位 | **实测。** 查真的发生过的失败：一条不带期望值与实际值的失败会被报出来 —— 否则找缺陷等于去读源码 |
| 核心逻辑测试到位 | **实测。** 驱动仓库自己的覆盖率闸门；`--min-line-coverage` 只给没有闸门的仓库兜底 |
| 测试能发现缺陷 | **实测。** 故意改坏源码：红了说明这套测试抓得住，还是绿的说明它抓不住这一类缺陷（`--mutation-check`） |
| 表结构基本合规 | **实测。** 查 PostgreSQL catalog：主键、唯一约束、租户列、RLS+FORCE、带时区的时间戳。单租户模块、全局配置表、只追加的表在租户列与唯一约束上豁免 |
| 数据流一致（跨存储对账） | **实测。** 跑模块自己的对账脚本，按租户类型判漂移；字段级比对是这条的一部分 |
| 数据准确（基线对拍） | **实测。** 跑仓库自己的基线脚本，解析指标差异 |
| 钉有区分力 | **实测。** 在钉的位置改坏源码、跑钉住的用例：红了说明这个钉杀得死这一类缺陷，还是绿的说明杀不死 |
| 需求覆盖到位 | **静态信号。** 读计划与测试文件：每条不变式的钉都指向一个真实存在的用例 |
| 向量集合属性自洽 | **静态信号。** 同一个集合的维度、度量与分区键在各调用点是否一致 |
| 测试卫生（不留残留、不靠 sleep） | **静态信号。** 固定等待（flaky 的来源）与不清理的写库测试（残留的来源）。真的不写库的测试文件声明一下 —— `/* attest:no-db-writes reason="…" */` —— 理由会出现在报告里 |
| 导出的逻辑都有测试 | **静态信号。** 零引用的导出函数与类会被点名 |
| 不过度抽象 | **静态信号。** 全仓几乎没有调用点的导出符号 |
| 没有重复造轮子 | **静态信号。** 仓库别处的同名实现 |
| 使用主流开源库 | **静态信号。** 模块真实的依赖清单（路径别名与标准库不算） |
| 断言的期望值独立 | **静态信号。** 期望值取自被测对象自身的断言 |
| 计划与机器推导对齐 | **静态信号。** 判定点从源码反推出来，与计划双向比对 |
| 应有判定点覆盖到位 | **静态信号。** 每个高危判定点都有不变式认领或写明豁免理由，且钉真的存在 |
| 不变式有判定点 | **静态信号。** 同一套对账的另一个方向：每条不变式至少有一个判定点认领它 —— 一个都没有的不变式只被单个用例钉着。本质上就没有认领判定点的复合不变式，可以在计划里豁免：`<!-- attest:invariant-exempt I3 reason="…" -->`；豁免要真理由，且会被报出来，绝不静默 |
| 错误路径从未被测试触达 | **静态信号。** 从源码抽出的错误处理块，与行级覆盖率比对：每一行都没被覆盖的块，任何测试都没到过它。报成警告并给出位置；写数据、改状态、判权限的块单独计数 |
| 错误处理缺可观测性 | **静态信号。** 块里没有日志、上报或指标调用的会被点名；其中同时从未被触达的单独计数 |
| 依赖故障可容忍 | **实测。** 往仓库自己的聚合测试命令里一次注入一个故障，与无注入基线比对：基线绿且仍绿＝容忍，基线绿且变红＝阻塞项。归因从不读失败文本 |
| 故障行为有断言 | **实测。** 测试调用了注入故障的断言入口（`globalThis.__attest_assert_fault('F1')` / `builtins.__attest_assert_fault('F1')`）。容忍了但没断言是警告，不是阻塞 |
| 故障后无半成品状态 | **实测。** 计划指明表与残留判定方式（`count` 或 `column:<col>=<values>`）；注入前后的行数来自测试车道自己的数据库连接，报告会说明查的是哪个库 |

## 跟别人比

| | 覆盖率看板 | Linter | AI 测试计划生成器 | 变异测试 | 需求追溯 | **attest** |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| 告诉你代码跑过了 | 有 | — | — | — | — | **有** |
| 告诉你断言会不会红 | — | — | 也许 | 有 | — | **有** |
| 告诉你钉指向的用例真实存在 | — | — | 也许 | — | 有 | **有** |
| 告诉你**未实测**，以及为什么 | — | — | — | — | — | **有** |
| 用**你的**阈值 | — | 部分 | — | — | — | **有** |
| 跨存储数据漂移 | — | — | — | — | — | **有** |
| 往你自己的套件里注入故障 | — | — | — | — | — | **有** |
| 给裁决而不是给证据 | — | 部分 | 给 | — | — | **从不给** |
| 往你的仓库里写东西 | 不 | 不 | 会 | 会 | 会 | **不会** |
| 第三方依赖 | 看工具 | 看工具 | 看工具 | 巨大 | 看工具 | **没有** |

attest 不替代你的覆盖率看板 —— 它读它，并且驱动你自己的闸门。它也不替代你的
linter；linter 做得更好的那部分（代码味道、风格、依赖策略）不是它的活。
它也不是那种报个分数的变异测试工具：「要杀死多少个变异才算够」是项目的门槛，
不是工具能替项目定的。

**它不解决什么。** 钉只能证明「这条行为契约挂在一个真实存在的用例上」，不能证明
「这条行为契约就是需求的正确理解」。需求是否被理解对、产品行为、性能、安全、可用性、
运维就绪、并发正确性、容量与规模行为这八项按设计不判 —— 报告每次都把它们列出来，并问
每项由谁负责。


### 判据是规范，不是脚本

25 条判据以**语言中立规范**的形式发布：
[references/criteria-spec.md](skills/attest/references/criteria-spec.md) 给每一条
标上 ID、证据类别、测量方法、什么情况下必须报「未实测」、以及是否阻塞。
**ID 与证据类别是契约，名字不是。**

这意味着 Rust 团队、Go 团队、Java 团队不必换成 Python 就能核同一批判据 ——
他们实现测量，报告逐行可比。这里的 Python 实现是**参考实现**，不是定义。

## 报告长什么样

下面这张图就是 attest 自己 fixture（`fixtures/ts-colocated`）的真实输出。工具的输出是中文 ——
判据名与结论行就是你终端里看到的东西：

<div align="center">
  <img alt="attest 的真实输出：对 attest 自己 fixture 跑的一次就绪度检查。报告分四段 —— 已实测、静态信号、未实测、本工具不判定 —— 最后一行结论把 18 项说成「无信号」，而不是「通过」。工具打印的是中文，references/criteria.md 给出中英对照。"
       src="https://raw.githubusercontent.com/mcgrapeng/attest/master/skills/attest/assets/hero-animated.svg"
       width="100%">
</div>

```
将执行的仓库脚本：测试车道（逐个测试文件跑 $ node --test <测试文件>）

交付就绪度分析 — src
仓库：<repo root>
源码 1 文件（+0 个测试支撑） / 单测 1 个 / itest 0 个
```

```
结论：0 项阻塞 · 1 项待人工确认 · 18 项无信号 · 1 项实测通过（另有 6 条静态信号） · 故障点 0 · 故障未断言 0
退出码 1 = 有阻塞项，或关键判据（测试是否绿）没测到
```

看最后一行：**18 项无信号**，不是「18 项通过」。没测到的判据报的是「未实测」。
它下面那行是规则，不是这次运行的结论：**有阻塞项，或关键判据没测到 ⇒ 退出码 1**。
这次两者都没有，所以退出码是 `0`。结论行里这几个数字是重叠的：待人工确认的那条同时
也是静态信号之一，所以它们加起来不等于判据条数。去掉那处重叠，就是
1 项实测通过 + 18 项无信号 + 6 条静态信号。第二处重叠出现在计划声明了故障点之后：
「依赖故障可容忍」只有部分故障点被注入时，是一条**实测出来的警告** —— 它计入「待人工确认」，
既不算实测通过、也不算静态信号，所以那种运行下三项拆分加起来是 24 而不是 25。

`--json` 给同一份东西的机器可读版（判据 + 结论计数）。`--dry-run` 只列出**会**跑哪些
仓库脚本，什么都不执行。

**`--compare` 把它变成趋势仪。** 每次跑完存一份快照，之后跟上次比：

```bash
# 跑一次：存快照
python3 ~/.agents/skills/attest/scripts/readiness.py src/auth --repo . \
  --json > last.json

# 之后每次：变了什么？
python3 ~/.agents/skills/attest/scripts/readiness.py src/auth --repo . \
  --compare last.json
```

它把四种变化分开说 —— 混在一起会骗人：

| 变化 | 意思 |
| --- | --- |
| **变好** | 证据变硬了 —— 静态信号变成了实测通过 |
| **变差** | 证据变弱了。要紧的是 `fail → untested`：上次报出来的阻塞项，这次报「未实测」—— 看着像进步，实际是**问题还在、只是你不再看它了** |
| **新暴露** | 上次没测到，这次测到了。代码没变差 —— 是**测量开始工作了** |
| **判据增删** | 判据集合变了，两次跑的不是同一批 |

带上 `--plan`，报告会多出一节**判定点覆盖** —— 从源码反推出来的判定点，跟计划自己
列的那些对账：

```
── 判定点覆盖 ────────────────────────────────
  判定点总数 2 ｜ 已归属 1 ｜ 豁免 0 ｜ 缺口 1
  高危四类缺口：drop 0 ｜ error-path 0 ｜ resource 1 ｜ state 0
  缺口清单（只列高危档）：
    src/a.ts#closeClient#resource  既没有归属不变式，也没有豁免理由
  推导等级 L3（后端 B2，来源 global-npm）
  区分力自证：1/1 条（100%），杀得死 1 条
```

那行缺口就是重点：一个**没有任何不变式认领、也没有豁免说明**的高危判定点。

## 边界在哪

这些边界是刻意的，而且大部分直接印在报告里，而不是埋在某个文档里：

- **它不判的八项**：需求是否被正确理解、产品行为、性能、安全、可用性、运维就绪、
  并发正确性、容量与规模行为。报告每次都把它们列出来。计划会问每项由谁负责，
  交付前置条件那一节会点名没人认领的那些。
- **它不生成计划，也不生成测试。** 计划与测试由 agent 或你写 —— 它读过需求，
  知道期望值该是什么。attest 只做机器才能做的事：核对钉指向的用例真的存在。
- **对账与基线脚本是你自己写的。** 表名与集合名来自计划，比较逻辑是你的活。
  带未填槽位的脚本要拒绝运行，而不是报一句「没有漂移」。
- **判定点那几条判据只在「判定点粒度」的计划 + L3 推导下硬判。** 旧计划上它们降成
  提醒，并说清楚。
- **基于变异的检查只在你要求时跑。** `--mutation-check` 与
  `--discriminating auto|quick|full` 会复制你的代码并故意改坏它 —— 只在你要那份证据时
  才值得这个时间。
- **变异引擎是自研的，这是取舍不是疏忽。** Stryker 与 mutmut 答的是另一个问题：
  *这套套件杀死了多少个变异？* —— 它们给项目插桩并跑整个测试 runner。attest 的第二条
  变异判据问得更窄：*这个钉**本身**杀不杀得死这一类缺陷？* 那需要在钉的位置做一次变异，
  并且**只**让那个被钉的用例当唯一证人。Stryker 与 mutmut 都做不到：它们的 per-test
  覆盖率分析是判断哪个测试能杀哪个变异，不是把运行限制到一个用例。自己留着引擎，
  也保住了「零第三方依赖」与「绝不往你的仓库写东西」这两条承诺 —— 变异体活在副本里。
- **故障车道只在你要求时跑。** `--fault-lane` 跑你仓库自己的聚合测试命令：无注入一遍，
  每个声明的故障点各一遍，代价是故障点数 + 1 遍全量测试；不开这个开关，三条故障判据
  判「未实测」，且不阻塞。
- **故障注入是进程内拦截，所以证据强度中等。** 注进去的是**假故障**：它不等价于真实
  的断网或停掉的容器，报告每一行都标着注入方式。容忍住一次注入的故障，是关于你降级
  路径的证据 —— 它不是系统扛得住真实事故的证明，报告也从不把它总结成「系统健壮」。
- **那两条错误路径判据是提醒，不是阻塞。** 一条从没被任何测试走到的错误路径，
  一个块里没有日志、上报或指标调用的错误处理 —— 它们是覆盖缺口，不是契约违反：
  对它们报红会让几乎每个仓库立刻变红，所以报告只点名位置与计数，把判断留给模块负责人。
- **它读 TS/JS 与 Python。** Rust 与 Go 停在计划那一层。
- **退出码 0 的意思是「没有阻塞项，且关键判据测到了」。** 它不是交付裁决 ——
  这正是这个名字的意思。

## 状态

**在维护中，已发 `v2.1.0`。** 判据与 skill 契约仍可能变 —— 但会带着 changelog 条目变，
不会悄悄变。MIT 许可。

仓库里的每个数字都来自一条你能重跑的命令：**52 / 52** 回归套件、**13 / 13** 黄金 fixture、
**9 / 9** 行为 eval、allowlist 之外 **0** 条安全发现。

### v2.0：工具瘦了，规范胖了

v2.0 删掉了全部生成器 —— `new`、`upgrade`、`assign`、`scaffold`、`reconcile`、
`baseline` —— 以及反向验证开关。attest 现在有**两条命令**，生产代码**零写盘出口**。

理由是「agent 擅长什么」与「只有机器能做什么」的分工：agent 读过需求，知道期望值，
可以写计划与测试；而「计划里那个钉指向的用例是不是真的存在」，没有 agent 能稳定做到。
留着生成器就留着写盘面，而两个真安全问题都出在那里（路径穿越与代码注入，都在
`scaffold`）。

换来的东西是：判据现在以**语言中立规范**的形式发布
（[references/criteria-spec.md](skills/attest/references/criteria-spec.md)），
同样 25 条判据可以被 Rust、Go、Java 实现，报告逐行可比。

已知缺口，全文在 [CHANGELOG.md](CHANGELOG.md)。最要紧的三条：

- **就绪度检查器实现了 TS/JS 与 Python。** Rust 与 Go 停在计划那一层 ——
  对 Rust 或 Go 模块，就绪度检查器退出码 2 并说清楚，而不是去报告一个它看不见的模块。
  判据规范语言中立，正是为了让这件事变成「写一个测量器」而不是「移植整个工具」。
- **pytest 的输出不是 attest 能解析的形状**，所以 Python 的真后端 itest 车道保持「未实测」，
  而不是变成一个裁决。
- **变异引擎有 7 个算子，只碰比较运算符与 `in`。** 这是刻意收窄的；计划是从
  `stryker-mutator` 借成熟算子、但把执行框架留给自己。

attest 还在五个公开仓库上跑过 —— **结论里包括那些让工具显得不好看的**。那份报告随着其他
内部文档一起退出了仓库，还在 git 历史里。

## FAQ

<details>
<summary><b>要装什么才能跑？</b></summary>

Python 3.11+，就这一样。attest 没有第三方依赖：它驱动你仓库自己的工具链（node、pytest…），
而不是自己装一套。目标仓库要装好自己的依赖，因为 attest 跑的是那个仓库的 test 命令。

</details>

<details>
<summary><b>我的 test 脚本是复合的（<code>xo &amp;&amp; c8 node --test … &amp;&amp; tsc</code>），attest 应付得来吗？</b></summary>

应付得来。它会把脚本拆开，跑**真正**调用测试 runner 的那一段，把你的文件接在后面。认不出
哪一段跑测试，它就实说，而不是猜。

</details>

<details>
<summary><b>退出码 1 在我的 CI 里是什么意思？</b></summary>

要么有一条实测判据没达标，要么有一条关键判据压根没测到。GitHub Action 默认不因此让
job 失败（`strict: false`）；`strict: true` 才会。

</details>

<details>
<summary><b>attest 会往我的仓库里写东西吗？</b></summary>

它读你的仓库、跑你的脚本，**不写你的仓库**。v2.0 起生产代码里**零写盘出口** ——
`req_plan.py` 只剩只读的 `check`。

`--mutation-check` 会先把你的代码复制到临时目录再跑，`--fault-lane` 也只把注入补丁
拷进临时目录、跑完即删 —— 两者都不往你的仓库里写。运行时碰文件的一切都在临时目录里。

还有一处，但**只有你要求时才写**：`--snapshot` 会把这次的机器可读结果存成
`.attest/<模块路径>.json`，好让下次跑能跟它比。不带这个开关，什么都不写。

</details>

<details>
<summary><b>它替代我的覆盖率看板吗？</b></summary>

不替代，它读它。attest 驱动你仓库自己的覆盖率闸门，报你 CI 已经产出的那个数字；
仓库没有闸门时，它自己测覆盖率作为兜底。

</details>

<details>
<summary><b>它能替我把计划填了吗？</b></summary>

判定点计划里那三列是判断题，attest 不替你判断 —— 它只核对：归属了计划里没有的不变式、
理由等于没说的豁免、钉到不存在的用例，都会被点名。

v2.0 起没有批量填写的命令了（`assign` 已删）：生成与填写由 agent 做，它读过需求，
知道每条判定点该归到哪条不变式。attest 留着的是**核**的那一半。

</details>

<details>
<summary><b>有人在维护吗？</b></summary>

它有发版、有版本号、改动都公开：
[CHANGELOG.md](CHANGELOG.md)。安全漏洞走 [SECURITY.md](SECURITY.md)。

</details>

## 参与共建

[CONTRIBUTING.md](CONTRIBUTING.md) 里有环境准备、PR 要过的闸门，以及哪里最缺外部帮忙。
安全漏洞请走 [SECURITY.md](SECURITY.md)，不要走 issue tracker；参与的人都遵守
[行为准则](CODE_OF_CONDUCT.md)。

## License

MIT。

## 星标增长

<div align="center">

<a href="https://star-history.com/#mcgrapeng/attest&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=mcgrapeng/attest&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=mcgrapeng/attest&type=Date" />
    <img alt="mcgrapeng/attest 的星标增长" src="https://api.star-history.com/svg?repos=mcgrapeng/attest&type=Date" width="100%" />
  </picture>
</a>

</div>

---

<div align="center">

[MIT License](./LICENSE) © attest contributors

<br/>

[Issues](https://github.com/mcgrapeng/attest/issues) ·
[Releases](https://github.com/mcgrapeng/attest/releases) ·
[English](./README.md)

</div>
