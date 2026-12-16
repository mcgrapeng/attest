# 命令、开关与安全须知

命令怎么跑、开关什么意思、它会动你的仓库什么，以及反向验证怎么用。

## 安全须知（`readiness.py` 会做什么）

这个工具的定位是"实测"，所以它**会执行目标仓库自己定义的脚本**。这不是副作用，
是它的本职 —— 但你得知道边界在哪：

- **默认就是执行**。不跑测试的交付判定没有意义，所以没有"必须显式开关才跑"这一层
  （brief 里要求过，改了：每次调用多打一个开关，收益不大）。它的安全边界是下面这三件套：
  **脚本白名单 + 执行前的审计行 + `--dry-run` 可预览**。
- **脚本选取分两种规则**（按生态不同，Python 那条更松）：
  - **JS 仓（`package.json`）**：**显式白名单** —— `coverage` / `test:coverage` / `cov` /
    `check:coverage`、`itest` / `test:integration`、`reconcile` / `data:reconcile`、
    `baseline:check` / `eval:baseline:check` 这些名字（精确名或冒号分段前缀）。
    `reconcile:reset`、`coverage:whatever` 这种名字里带关键词的**不会**被自动执行。
  - **Python 仓（Makefile / tox.ini）**：按**目标名里的关键词**认（`cov` / `reconcile` /
    `integration` / `itest`），且必须**成词** —— `coverage`、`test-coverage`、`py-cov`
    认，`recover`、`cover` 不认（子串匹配会把 `recover` 当成覆盖率闸门跑起来）。
    覆盖率闸门额外接受"模块目录或其上层"的 Makefile（所以全仓一个 `make coverage`
    仍然算数），对账与真后端两条车道还要求配方或命令提到本模块。
  - 不放心就用 `--dry-run` 看清楚到底会跑哪些目标。
- **执行前可以先看**：`--dry-run` 只列出将要执行的脚本与确切命令，然后退出。
  正常模式也会在报告头部回显一行「将执行的仓库脚本」，**包含仓库自己的 test 命令**
  （那是工具跑得最多的一层，逐个测试文件跑）。`--json` 时这行走 stderr，stdout 保持纯 JSON。
  印的是**实际执行的 argv**（env 前缀单独列出、尾部通配已去掉）—— 审计行与真正跑的
  是同一条命令。
- **子进程只拿到白名单环境变量**（PATH、HOME、LANG、TZ、TMPDIR、SHELL、CI、
  `LC_*`、`PYTHON*`、POSTGRES_URL 等）。
  你 shell 里的**云厂商密钥**（`AWS_*` / `GCP_*` / `AZURE_*`）与**仓库凭据**
  （`NPM_TOKEN`、`NODE_AUTH_TOKEN`、`PIP_INDEX_URL` 里的密码、
  `UV_INDEX_SECRET_PASSWORD`）都**不会**传下去 ——
  `NPM_*`/`PNPM_*`/`YARN_*`/`PIP_*`/`UV_*` 这些前缀根本不在白名单里，
  `NODE_AUTH_TOKEN` 另外在拒绝名单上。仓库的 test 命令要 npm/pip 配置就用配置文件
  （`.npmrc` / `pip.conf`），别放环境变量。
  **`NODE_*` 不按前缀放行** —— 只放行 `NODE_PATH` / `NODE_ENV` /
  `NODE_NO_WARNINGS` / `NODE_DISABLE_COLORS` / `NODE_EXTRA_CA_CERTS`。
  任何不在这个清单里的 `NODE_*`（包括自造的 `NODE_SECRET_TOKEN`）都**不传下去**。
  **`NODE_OPTIONS` 永不继承** —— 它是**可执行代码的入口**
  （`NODE_OPTIONS=--require <任意路径>` ⇒ 每个 node 子进程都加载那个文件）。
  `NODE_TLS_REJECT_UNAUTHORIZED` 也不放行（它关掉 TLS 证书校验）。
- **PG 连接串不进命令行参数**：解析成 `PGHOST` / `PGPASSWORD` 等环境变量传给 `psql`，
  不出现在进程表里。注意 `POSTGRES_URL` 本身会透传给仓库自己的脚本（仓库的集成车道
  要连库）。真正能用的开关只有两个：把 `POSTGRES_URL` / `DATABASE_URL` 从环境里
  unset 掉、改用 `--database-url` 传（它不读环境变量，所以不会进子进程环境）；
  或者设 `PGHOST` / `PGUSER` / `PGDATABASE`，口令让 `psql` 从 `.pgpass` 读 ——
  只上 `.pgpass` 不够，schema 判定只读 `PG*` 变量，没有它们就判「未实测」。
- **只读为主**：`readiness.py` 不改用户仓库的任何文件 —— 故障车道只把注入补丁拷进一个
  临时目录、跑完即删，补丁与规格从不落进你的仓库。「不写用户仓库」由行为层测试钉住
  （跑完 fixture 仓库的文件集合不变）；静态闸门只证明「除那两个临时目录豁免外没有
  写盘调用」，**证明不了**豁免的目标一定在临时目录，也**证明不了**新增任何未列名的
  写盘调用都会红 —— 别把它读成比它更强的保证。会写盘的是 `req_plan.py` 的六个命令：
  `new` 建计划文件、`upgrade` 与 `assign --apply` 原地改写它、`scaffold` 在
  `--out-dir` 里写测试文件（写入范围被限制在 `--out-dir` 与仓库根之内；钉里带 `..`
  或绝对路径 ⇒ 拒绝并报红，不写盘）、`baseline` 与 `reconcile` 在 `--out`（默认
  `scripts/`）里写对拍脚本（文件已存在时要 `--force` 才覆盖）。
  **工具自己拼的输出路径也不能跑出仓库** —— `new` 的默认路径由 feature 名拼出来
  （位置参数，可以带 `..`）⇒ 带 `..` 的 feature 名会被拒绝并报红，不写盘；
  显式 `--out` 指向仓库外只**提示**不拒绝（那是用户自己的选择）。
- **快照是显式 opt-in 的写盘**：`--snapshot` 会把这次的机器可读结果存成
  `.attest/<模块路径>.json`（好让下次 `--compare` 能比）。**不带这个开关，什么都
  不写** —— 默认路径上 attest 仍然不改你的仓库。快照按**模块路径**分开
  （`src/auth` 与 `src/orders` 各存各的），否则一个模块的快照会冲掉另一个的。
- **钉只能指向仓库内的文件**：越界的钉不读也不写（计划里的路径不能用来探测仓库外的
  文件）。
- **报告里的凭据会被脱敏**：失败用例的报错文本会进报告，而 GitHub Action 默认把
  整份报告贴成 **PR 评论**（会被持久化、被索引、可能公开）⇒ 报告层会把凭据形态
  （key / token / 连接串 / 私钥 / `password=`）换成 `<redacted:kind>`，头部会写明
  脱敏了几处。普通诊断文本（`expected 99 got 1`）**原样保留** ——
  「失败信息可定位」那条判据要靠它。

## 聚合故障车道（`--fault-lane`）

健壮性那三条实测判据（依赖故障可容忍、故障行为有断言、故障后无半成品状态）只在
**显式加了 `--fault-lane`** 时才跑，而且要配合 `--plan`：故障点从计划的「故障策略」节
编译而来，计划是唯一权威源 —— **没有新增任何命令行开关来声明故障规格**。

**它做什么**：拿仓库自己的**聚合**测试命令（`package.json` 的 `scripts.test`、pytest
全量、或 `make test`；拿不到就判未实测并说清），先跑一遍**无注入基线**，再按计划声明
的故障点**逐个**各注入一次（一次只注入一个 —— 多点同时注入的因果无法区分）。成本是
**故障点数 + 1 遍全量测试**，与 `--mutation-check`、`--repeat` 同属昂贵操作，所以默认
不跑：不跑时三条判据一律判「未实测」，且不阻塞交付。

**单次预算是 600 秒**（基线与每个故障点各算一次），没有调高它的开关 —— `npm test` 会
跑超过 600 秒的 monorepo 上，车道会报「基线超时」（**不是**「基线已红」），三条判据随之
判未实测。要跑这类仓库得先拆小聚合命令，或按 `--test-dir` 之类既有开关缩小范围。

**注入方式与证据强度**：进程内拦截 —— Node 用 `NODE_OPTIONS=--require <临时目录>/补丁`
（**追加**在宿主自己的 `NODE_OPTIONS` 后面，不覆盖），Python 把含 `sitecustomize.py` 的
临时目录排在 `PYTHONPATH` 最前面。**基线那一遍也加载补丁**（`ATTEST_FAULT_SPEC=""`、
不给日志路径 —— 补丁没有规格时 early-return，是静默 no-op）：这样「补丁一加载就把宿主
搞崩」会表现为**基线已红**，而不是每个注入跑变红、5.3 把用户指向他们自己的应用。补丁与
规格文件全部生成在临时目录，跑完即删。
**注进去的是假故障，与真实断网/停容器不等价** —— 报告每一行都标注入方式，别把
「容忍了注入的假故障」读成「扛得住真实事故」。超时与中止（Ctrl-C）都会杀掉被测命令的
**整个进程组**，不留孤儿进程占着端口与日志文件。

**两个环境变量**（工具自己传给测试子进程，不需要你设）：

| 变量 | 用途 |
| --- | --- |
| `ATTEST_FAULT_SPEC` | 编译好的故障规格 JSON（`{"faults":[{"id","kind","mode","target","after"}]}`）；补丁按它决定拦哪个目标、怎么拦 |
| `ATTEST_FAULT_LOG` | 观测日志（JSONL）路径；补丁把 `injected` / `asserted` / `unsupported` / `error` 四类事件追加写进去，没有日志即视为没注入成功 |

**判定口径**（三条都是实测；归因**只按基线比对，不看失败文本**）：

| 看到 | 判 |
| --- | --- |
| 基线绿 + 注入后仍绿 | 容忍（通过） |
| 基线绿 + 注入后红 | 阻塞项 —— 系统扛不住这个故障点 |
| 基线（无注入）本身红 | 判**未实测**并注明基线已红（无法归因；「测试全绿」那条已另行阻塞） |
| 基线**超时**（超过单次 600 秒预算） | 判**未实测**并注明基线超时 —— 超时不是红基线，捞回的输出写进 detail |
| 补丁记了 `unsupported`（拦不到这个依赖） | 未实测（工具能力边界）；但只要还有别的故障点被容忍、而它没被注入，整条降成提醒 —— 部分没测到不能报通过 |
| 规格有，却既没 `injected` 也没 `unsupported` / `error` | **阻塞项** —— 工具坏了或测试没走到那个依赖（与「未实测」严格区分） |
| 车道自己没跑起来（计划诊断闸门在基线**之前**，有报红的计划不跑基线） | 判**未实测**，把报红原文写进 detail —— 既不是阻塞，也不是「基线红」 |

`故障行为有断言` 只对计划里声明「需要断言」的故障点生效，被容忍但没断言是提醒、
不阻塞（断言入口：Node `globalThis.__attest_assert_fault('F1')`、Python
`builtins.__attest_assert_fault('F1')`）。`故障后无半成品状态` 只查计划声明的那张表与
残留判定，**按基线自己的增量归一**（故障跑只要不比无注入那一遍多留就通过 —— 测试套件的
正常路径本来就会往表里写行，那些行不是故障留下的），库连接取**测试车道自己的**环境变量
`DATABASE_URL`（不是 `--database-url`，那可能是另一个库），报告会写明查的是哪个库。

**两条静态判据是提醒不是阻塞**：错误路径从未被测试触达、错误处理缺可观测性都是覆盖
缺口而不是契约违反 —— 判 fail 会让几乎所有仓库立刻红灯，所以只报位置与计数，供 agent
驱动补测试。

## 反向验证：证明这套判据抓得住东西

一个只输出绿色的判定工具，用户只能相信它的绿。`--self-check` 让工具**证明自己能失败**：

```bash
python3 "$SKILL_DIR/scripts/readiness.py" <模块路径> --repo <根> --self-check
```

它把仓库复制到临时副本，往副本里注入一个**已知缺陷**，再跑一遍判据，看它是否翻红：

| 注入 | 期望翻红的判据 |
| --- | --- |
| `drop-test` —— 清空一个引用了模块导出的测试文件 | 导出的逻辑都有测试（pass → fail） |
| `inject-sleep` —— 往测试里插一个固定等待 | 测试卫生（pass → warn） |

结论三种：**反向验证通过** / **反向验证未通过**（注入前就不绿，或注了也没翻红）
/ **没有可注入的故障目标**（模块没有测试文件 —— 那是"没法证明"，不是"证明没问题"）。
后两种退出码 1 —— 这是**工具自检**的结果，与模块本身的判定无关。

副本**默认不带 `node_modules`**，所以大部分仓库在副本里跑不动测试：这时翻红的是静态判据，
报告会明说「副本里跑不动测试」。要连实测项一起证明，加 `--self-check-deps`：

```bash
python3 "$SKILL_DIR/scripts/readiness.py" <模块路径> --repo <根> \
  --self-check --self-check-deps
```

它把 `node_modules` / `.venv` **软链**进副本（不复制体积）⇒ 副本里能真跑测试 ⇒
反向验证能覆盖**实测类**判据（测试是否绿、覆盖率），不只是静态判据。

## 常用命令

```bash
# 1. 生成需求测试计划骨架
python3 "$SKILL_DIR/scripts/req_plan.py new <feature> \
  --repo <根> --module <子路径>

# 2. 从计划生成测试工具包骨架（按仓库约定）
python3 "$SKILL_DIR/scripts/req_plan.py scaffold \
  <计划文件> --repo <根> [--out-dir <生成根>]

# 3. 核对计划 vs 代码实况
python3 "$SKILL_DIR/scripts/req_plan.py check <计划文件> --repo <根>

# 3'. 按计划的数据一致性节生成对账脚本骨架（跨存储才有意义）
python3 "$SKILL_DIR/scripts/req_plan.py reconcile <计划文件> --repo <根> \
  [--out scripts/reconcile-<模块>.ts]

# 3''. 生成基线对拍脚本骨架（比「现在」与「当初的快照」）
python3 "$SKILL_DIR/scripts/req_plan.py baseline <计划文件> --repo <根> \
  [--out scripts/baseline-<模块>.ts]
#   填完 <待填> 后在 package.json 里加一条
#   "eval:baseline:check:<模块>": "tsx scripts/baseline-<模块>.ts"
#   ⇒ readiness 才会认出这条车道并真跑它

# 4. 模块交付就绪度判定（一条命令，实测）
python3 "$SKILL_DIR/scripts/readiness.py <模块路径> --repo <根> \
  [--plan <计划文件>] [--include-itest] [--test-tenant <名字或前缀>] \
  [--repeat 2] [--json]

# 5. 先看会执行哪些仓库脚本（不执行）
python3 "$SKILL_DIR/scripts/readiness.py <模块路径> --repo <根> --dry-run
```

`readiness.py` 的常用参数：

| 参数 | 作用 |
| --- | --- |
| `--plan <文件>` | 把需求测试计划一起核（需求覆盖到位那条） |
| `--json` | 机器可读输出（checks + conclusion 段） |
| `--compare [上次.json]` | 与上一次的 `--json` 输出对比，报出哪些判据变好、变差、新暴露、**信号丢了**。不带文件名 ⇒ 读默认位置（`<仓库根>/.attest/<模块路径>.json`，**按模块分开**）；默认位置上还没有快照 ⇒ 那是**第一次**（不算错，继续跑并存下这次的）；显式指定的路径不存在 ⇒ 退出码 2 |
| `--snapshot [文件]` | 把这次的机器可读结果存成快照（下次 `--compare` 用）。**显式要求时才写盘**，默认不改你的仓库。不带文件名 ⇒ 存到默认位置（`.attest/<模块路径>.json`） |
| `--dry-run` | 只列将要执行的仓库脚本，不执行 |
| `--self-check` | 反向验证：往**副本**里注入一个已知缺陷，证明判据会翻红（不改你的仓库） |
| `--include-itest` | 把真后端（itest）车道并进来（要连 PG + 向量库，慢） |
| `--repeat <遍数>` | 把测试车道跑几遍以判「测试结果可复现」（默认 1 = 不重复，判「未实测」；`--repeat 2` 起比两次结论，flaky 判红） |
| `--fault-lane` | 跑聚合故障车道：基线一遍 + 每个故障点各一遍全量测试（很贵，**显式 opt-in**；不跑时三条故障判据判未实测且不阻塞。要配合 `--plan` —— 故障点从计划的「故障策略」节编译，没有新增声明故障规格的开关） |
| `--test-tenant <名/前缀>` | 声明测试租户（可重复）—— 测试租户的漂移是夹具状态，不阻塞 |
| `--test-dir <目录>` | 额外指定测试目录（默认找仓库级 `test/` `tests/` `spec/` 与模块内 colocated） |
| `--min-line-coverage` / `--min-branch-coverage` | 显式指定通用阈值（默认不阻塞，仓库自己的闸门优先） |
| `--drift-pattern` / `--table-header-pattern` | 对账输出的漂移/表头识别方式（对账脚本输出英文时用） |
| `--csv-pair a.csv=b.csv` | 声明 CSV 的对照关系（默认按共同列最多的互为最佳配对） |
| `--tenant-col <列名>` | CSV 里租户列的名字（默认按 `tenant_id`/`tenant` 认） |
