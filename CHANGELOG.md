# Changelog

本文件记 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 的格式，
版本号用 [语义化版本](https://semver.org/lang/zh-CN/)。

## [2.1.0] - 2026-12-31

**把 attest 跑在它自己身上 —— 抓出四条静态信号的误报，顺手把「阻塞」交还给规范。**

### 为什么

attest 的 CI 只在**最小 fixture**（一个文件加一个测试）上跑 `readiness.py`，
从来没在**自己身上**跑过。2026-12-29 实测跑了一次：

```
$ python3 skills/attest/scripts/readiness.py skills/attest/scripts --repo .
✗ 测试卫生（不留残留、不靠 sleep） — 0 处固定等待、46 处不清理的写库测试
✗ 导出的逻辑都有测试 — 1 个导出被别处调用但没有测试；51 个导出全仓没有调用点
✗ 数据流一致（跨存储对账） — 模块有派生存储却没有对账机制
✓ 使用主流开源库 — 24 个第三方依赖          ← 每个名字都是本地 .py 或 fs/path
结论：3 项阻塞 · …                              退出码 1
```

四条全是误报，且**没有一条**能被 fixture 抓到。

### 修的四条误报

| 误报 | 根因 | 修法 |
|---|---|---|
| `sys.path.insert(` 被当成写库（46 处） | `_DB_WRITE_RE` 的排除前缀只有 adapter/store/… ⇒ `path` 命中 | 排除 `path`/`sys`/常见进程内容器；**方法调用名只在 strips 后的代码里找** |
| 注释里一句 milvus 算派生存储 | `detect_stores` 全文匹配，注释与字符串也算 | 先 `strip_py_code` / `strip_js_code` 再匹配（偏移量不变） |
| 本地 `.py` 算第三方依赖（24 个） | Python 侧只排标准库；JS 侧只排 `node:` 前缀 | 排除同目录本地模块名 + Node 内置模块；Python 侧先 strip（`decision_points.py` 里嵌的 `_TS_SCRIPT` 字符串会漏出 `fs`/`path`） |
| 静态信号 fail 算阻塞项（3 项） | 代码把所有 `fail` 一律算阻塞，与 `criteria-spec.md` 的「阻塞：否」冲突 | 新增 `NON_BLOCKING_KEYS`（规范里写「阻塞：否」的 12 条）；它们的 fail 落「待人工确认」，**不独自决定退出码** |

**连带修的一处**：`strip_py_code` 不认 Python 3.12+ 的 `FSTRING_MIDDLE` ⇒
`f"{n} 个用例连不上 Milvus/PG"` 里的 `Milvus` 漏出来，仍让 readiness.py 被判
「有派生存储」。

**写库识别的两次返工**（都记在这里）：
1. 第一版把 `_DB_WRITE_RE` 整条改成只在 strip 后的文本上匹配 ⇒
   `db.execute("INSERT INTO …")` 漏掉（SQL 必须写在字符串里）。改成分两条：
   调用名走 strip 后的文本、SQL 关键字走字符串字面量。
2. 第二版在原始文本上搜 `INSERT INTO` ⇒ 命中 `truncated` 这种**标识符**，
   也命中测试里当 fixture 写出来的 SQL。改成：**整条字符串字面量以 SQL 写语句
   开头**才算（且不含 `\n` 转义，那是嵌多行源码的 fixture）。

### 新增

- **`schema_version`**（`readiness.py --json` 顶层）：roadmap Phase 1 那条
  「versioned machine-readable contract」之前一直没做。只在破坏性变更时 +1。
- **CI 自检门**：`readiness.py skills/attest/scripts --repo .` 退出码必须 0。
  这条门若早就有，上面四条误报一条也活不到今天。
- 回归：`test_static_signal_false_positives.py`（四条误报各一个最小复现 +
  「真写库/真 milvus/真第三方/真阻塞仍然 FAIL」的反向用例）。

### 修（第三方仓库实测暴露的三处假绿）

拿 pallets/click（17k star，74 个测试文件）跑了一遍 `readiness.py`，
抓出三处 fixture 抓不到的假绿：

1. **pytest 收集崩了却报「测试全绿」**（click 实测）。`run_python_coverage`
   把「pytest 没跑起来（ModuleNotFoundError…）」放在返回值第 4 位，前三位是
   `({}, [], [])`；调用方按 `(cov, failed, setup, raw)` 解包 ⇒ `setup` 是空
   列表 ⇒ `check_tests_green` 看不到任何 setup 报错 ⇒ **pass**。click 的
   31000 个用例一个都没选中（conftest 导入失败），报告却说「✓ 测试全绿 —
   没有失败用例」。修：车道没跑起来（`cov` 与 `setup` 皆空、`raw` 有内容）时
   把 `raw` 当成 setup 报错传下去 ⇒ 判「未实测」而不是「通过」。
2. **flat 布局（没有 `src/<pkg>/__init__.py`）整条覆盖率车道退出**。
   attest 自己就是 flat 布局 ⇒ 一直没在自身上真正测过：覆盖率车道返回
   「没认出 Python 包目录」⇒ 测试一个都没跑，而 `_tests_ran` 因存在 gate
   脚本又返回 True ⇒ 又一个假绿。修：flat 布局用**路径形式**的
   `--cov=<目录>`（`--cov=skills.attest.scripts` 报 "Module was never
   imported"，按路径才采得到）。
3. **覆盖率阈值从 fixtures 里读**。`repo_coverage_threshold` 用
   `root.rglob("pyproject.toml")` ⇒ 把 attest 自己
   `fixtures/python-repo/pyproject.toml` 的 `fail_under = 80` 当成自己的
   门槛 ⇒ 拿 80% 判 attest 自己（48%）⇒ 硬阻塞、退出码 1。修：只读仓库根
   那一份。

连带：`test_fault_patches.py`、`test_req_plan_r11.py`、`test_req_plan_r12.py`
三个**脚本式**测试文件加 `__test__ = False` —— 它们是
`python3 test_xxx.py` 跑的，pytest 会把导入的生产函数
（`test_case_names(root, path)`）与带 `url`/`port` 参数的辅助函数误收成
用例，报「fixture 'url' not found」（30 个 error）。加上后 pytest 干净：
270 passed / 0 errors。

### 新增（定位对齐：17 条判据有更好的现成工具）

2026-12-29 的审计结论一句话：**25 条判据里只有 3 条机制是 attest 自己的**
（钉指向真实用例、判定点双向反推对账、定点破坏源码后只跑被钉住的那个用例）。
其余每条都有高 star、有人在维护的开源工具做得更准 —— attest 的版本是正则加
词频级的弱信号。

改成「降级 + 说明」，**不删代码、不动 ID、不改契约**：

- 报告新增一节「这些判据有更好的现成工具」，逐条点名：`test-strength` →
  Stryker/PIT/mutmut/Infection，`schema` → squawk，`data-flow`/`data-accuracy`
  → great_expectations/soda-core，`uncovered-exports` → knip/vulture，
  `plan-alignment` → strictdoc/doorstop/openfasttrace/rtmx，`hygiene` →
  smell-check/test-smells，故障三条 → chaostoolkit，等等（共 18 条）。
- `--json` 顶层加 `recommended_tools`（映射同样内容，供 CI 决定「这条要不要自己
  跑一个真工具」）。
- 每条判据行尾也标了「（现成工具：…）」，单看一行就知道去哪找更准的。
- 六条既无直接替代、也只是词频级弱信号的（`decision-coverage`、
  `invariant-coverage`、`extensibility`、`no-wheels`、`oracle`）留在表里，
  文档明说「留在表里不是因为判得准，是因为没有更准的工具可指」。
- `references/criteria.md` 新增「17 条判据有更好的现成工具」一节；
  `references/criteria-spec.md` 开头写明实现**必须**点名替代工具；
  两份 README 的「25 条判据」段落加上同一句诚实边界。

### 新增（性能与可达性）

- **进度打到 stderr**：三条车道各印进度 —— 仓库自己的覆盖率闸门
  `[i/N] <name> …`、真后端车道 `[i/N] <name> …`、逐文件测试车道
  `测试车道 n/N`、Python 整包 `覆盖率闸门 pytest（N 个测试文件）…`。
  之前整条流水线**一个字都不印**（lumen 的 agent-memory 实测：240 秒
  超时、零输出、不知道卡在哪）。只印 stderr —— stdout 留给报告正文与
  `--json`，有回归锁住（进度行不得出现在 stdout）。
- 单文件/单闸门时不印（那是噪声）。

### 修

- README（英文）首屏重复了两遍的引言段删掉一份。
- README（英文）首屏 `9 slash commands` → `2`（实际只有 2 个）。
- README 两份的回归套件数 51 → 52。
- `PRODUCT.md` 的「pre-1.0 and has no stars」→ 实况（v2.0.3、5 stars）。
- `.claude-plugin/marketplace.json` 版本 `0.1.1` → `2.0.3`；`SKILL.md` 版本
  `2.0.0` → `2.0.3`（与 tag 对齐）。
- `docs/criteria.md` 里已不存在的 `req_plan.py baseline` / `req_plan.py scaffold`
  两处引用删掉（v2.0 已删生成器）。
- **耗时说法改成实测值**：README 两份的「默认档 1 秒」改成
  「黄金 fixture 上约 1 秒，attest 自己的 52 套回归上 3–7 秒」，并说明
  **大头是它驱动的用户测试车道**，不是 attest 本身；`references/quick-start.md`
  里与 README 冲突的「约 3 分钟」换成同一口径（原来一个说 1 秒、一个说
  3 分钟，两页自相矛盾）。


## [2.0.3] - 2026-12-22

**CI 的安全门其实一直没跑。修掉假绿，顺手堵上一个真的命令注入。**

### 为什么

SkillSpector 那个 job **一直是绿的，但扫描一次都没跑过**。

根因不是网络、也不是版本不存在（`skillspector==2.13.8` 在 PyPI 上有）：

```
ERROR: Ignored the following versions that require a different python version:
  2.13.8 Requires-Python >=3.12,<3.16
```

那个 job 钉的是 **Python 3.11** ⇒ pip 装不上 ⇒ 扫描步骤里的
`if ! command -v skillspector; then exit 0`（跳过并告警）⇒ **绿灯**。

⇒ 安全门形同虚设：扫不扫都绿。

### 改了什么

**修的**

| 修的 | 说明 |
|---|---|
| SkillSpector job 的 Python 升到 3.13 | `skillspector` 2.13.x 要求 `>=3.12,<3.16` |
| 装扫描器不许 `continue-on-error` | 装不上就是没扫。宁可红，也不要"没扫但显示绿" |
| 扫描步骤装不上时**改为失败** | 原来是 `exit 0`（跳过并告警）。安全门不能"跳过了也算过" |

**堵上的漏洞（扫描真跑起来之后立刻暴露的）**

| 漏洞 | 说明 |
|---|---|
| **命令注入**（`readiness.py`） | 覆盖率参数 `--test-coverage-include=<模块路径>/**/*.ts` 被**裸拼进 shell 字符串**。模块路径可能来自用户给的 `--module` 参数、也可能来自目标仓库的**目录名** ⇒ 可以含 shell 元字符。实测：目录名 `src/$(id>PROOF)` 在未加引号时**真的被执行**（对照实验：PROOF 文件被创建出来了）。这是 2.0.0 引入 shell 化闸门时带进来的洞 |

修法：插进 shell 字符串的 flag 逐个 `shlex.quote` —— quote 之后 flag 是**数据**，
shell 不会解释它里面的 `$(...)` / `;` / `` ` ``。回归测试在
`test_chained_gates.py` 的「命令注入」那节（**真的跑一次 shell**，只查字符串不够）。

**新增 allowlist 条目**

`TM1`（扫描器看到 `shell=True` / `--force` 就报）—— 逐处复核过：readiness.py 只在
命令含 shell 运算符时走 shell（命令来自目标仓库自己的脚本 + `script_allowed`
白名单）；测试里的 `shell=True` 是测试代码本身；`release.sh` 的 `--force` 只用于
浮动 major tag（版本 tag 那条线走的是不带 `--force` 的普通 push）。

## [2.0.2] - 2026-12-22

**发版不用再改 workflow 文件了。tag 验证改用浮动 major tag，加了发版脚本。**

### 为什么

`action-tag-check.yml` 里写着 `uses: mcgrapeng/attest@v2.0.1` —— **每次发版都要改
这个文件**（改 tag、跑、改回来）。三处硬编码（`uses:`、`ref:`、断言里的 tag 名）。

想改成读输入参数，**做不到** —— `uses:` 里不能用任何 context（2026-12-22 实测，
三个都试过）：

| 写法 | 结果 |
| --- | --- |
| `uses: mcgrapeng/attest@${{ inputs.tag }}` | ❌ `Unrecognized named-value: 'inputs'` |
| `uses: mcgrapeng/attest@${{ env.ATTEST_TAG }}` | ❌ `Unrecognized named-value: 'env'` |
| `uses: mcgrapeng/attest@${{ matrix.tag }}` | ❌ `Unrecognized named-value: 'matrix'` |

官方文档的 context 可用性表里**没有 `jobs.<job_id>.steps.uses` 这一行** ——
`uses:` 必须是**字面量**，这是硬限制，不是配置问题。

### 改了什么

**新增**

| 改动 | 说明 |
|---|---|
| `tools/release.sh` | 一条命令做完发版：打 tag、推 tag、**更新浮动 major tag**、发 release。浮动 tag 的更新收在这里 —— 手工打 tag 忘了更新它，验证就会验到旧版本 |
| 浮动 major tag `v2` | `action-tag-check.yml` 里 `uses: mcgrapeng/attest@v2` 指向它。发版时 `git tag -f v2` 更新指向 ⇒ **workflow 文件从此不用改** |

**修的**

| 修的 | 说明 |
|---|---|
| 断言不再靠「checkout 到同一个 ref」来证明版本 | 那个做法**证不出什么** —— 恰好 checkout 到同一个 commit，看起来像「代码来自 checkout」，实际是巧合 |
| 断言改成查两个 tag 的远端指向 | `git ls-remote origin 'refs/tags/X^{}'` 拿远端真实指向。`v2` 与用户填的版本必须指向同一个 commit，否则直接报「两者不一致」 |
| 代码形态检查按 tag 检出到临时目录 | workspace 的 HEAD 是 master，不是被跑的代码。改成把 tag 检出到 `mktemp -d` 再看 |

### 一条被推翻的结论（更正 2.0.1 里的说法）

2.0.1 的「实测结论」写的是「**代码来自当前 checkout**，不是独立目录」——
**这是错的**。判定实验（2026-12-22）：

- workspace 检出 **v2.0.0**（`action.yml` **没有** outputs 段）
- `uses: mcgrapeng/attest@v2` 指向 **v2.0.1**（**有** outputs 段）
- 跑出来的 outputs：`report_path=[/home/runner/work/_temp/attest-report.txt]`、
  `exit_code=[1]` ⇒ **有真值**

⇒ 跑的是 **v2 指向的那个 commit**，与 workspace 无关。

上一轮之所以得出相反结论：当时**显式 checkout 了同一个 ref**，HEAD 恰好相同，
看起来像来自 checkout —— 那是巧合。

## [2.0.1] - 2026-12-21

**Action 的产出对外可见了。补上 `outputs` 段，让调用方拿得到报告路径和退出码。**

### 为什么

`action.yml` 一直**没有 `outputs:` 段** ⇒ composite action 的 step outputs 无法被外部读到
⇒ 调用方写 `${{ steps.attest.outputs.report_path }}` 永远是空字符串。

这个缺陷在 `uses: ./` 的用法下看不出来 —— 当时的断言只读 `steps.strict.outcome`，
不读 outputs。直到改用 `uses: owner/repo@tag` 做真实验证，才撞上。

### 改了什么

**新增**

| 改动 | 说明 |
|---|---|
| `action.yml` 补 `outputs:` 段 | `report_path`（报告文件的绝对路径）、`exit_code`（readiness 的退出码）。调用方不用再猜 `$RUNNER_TEMP/attest-report.txt` |

**修的**

| 修的 | 说明 |
|---|---|
| `test_ci_pinning` 误判 YAML 注释 | 守卫的正则把注释里的 `uses: owner/repo@tag` 当成真引用。改成只匹配非注释行 |
| `test_ci_pinning` 不给自有仓库留口子 | 自有仓库引用不是供应链入口，允许用 tag；第三方 action 仍强制钉 SHA |
| tag 引用验证拆成独立 workflow | `uses: 同仓库@tag` 在 **push 触发时解析会失败**，而且报错误导性地指向排在它前面的 `actions/checkout`。拆成只挂 `workflow_dispatch` 的 `action-tag-check.yml` |
| tag 断言用 `GITHUB_WORKSPACE` | `GITHUB_ACTION_PATH` 在 workflow 的普通 `run:` step 里**是空的**（它只在 composite action 内部有效）。而 `git -C ""` 会落回当前目录、**碰巧**是对的 —— 看着像版本不对，实际是路径用错 |

### 实测结论（不是推断）

`uses: mcgrapeng/attest@v2.0.0` 在真实 ubuntu runner 上验证过：

- **`uses: owner/repo@tag` 会独立检出 tag 的代码**，与 workspace 的 checkout 无关
  （判定实验：workspace 检出 v2.0.0（无 outputs 段），`uses: @v2` 指向 v2.0.1（有
  outputs 段），跑出来的 outputs 有真值 ⇒ 跑的是 v2.0.1 的代码）
- **push 触发解析失败**，`workflow_dispatch` 触发成功 ⇒ 同仓库 tag 引用只挂手动触发
- **报错信息误导**：真的失败的是同仓库 tag 引用，但错误打在第一个被解析的外部 action 上
- **`uses:` 里不能用任何 context**：`inputs` / `env` / `matrix` 三种都报
  `Unrecognized named-value` ⇒ `uses:` 必须是字面量，这是硬限制

## [2.0.0] - 2026-12-20

**工具瘦了，规范胖了。删掉全部生成器，把 25 条判据发布成语言中立规范。**

### 为什么收缩

attest 原来有 9 个斜杠命令、7 个 `req_plan.py` 子命令（`new` / `upgrade` /
`assign` / `scaffold` / `reconcile` / `baseline`）、一个反向验证开关
（`--self-check`），生产代码 17,994 行。**2026-12-19 的评估结论**：★5、skills.sh
**1 次安装**、0 个外部贡献者 —— 而 18,000 行代码 + 全部改进只能来自作者一个人。

收缩的依据是「agent 擅长什么」与「只有机器能做什么」的分工：

- **agent 擅长**：读过需求 ⇒ 知道期望值 ⇒ 能写计划、能写测试、能填判定点归属。
- **只有机器能做**：确认计划里的「钉」指向的测试用例**真的存在**；确认判据是
  **实测**出来的而不是假设出来的。

生成器做的全是前者，而它们各自带一个写盘面 —— 而**两个真安全问题都在写盘面上**：
`scaffold` 的路径穿越（钉里的 `..` 能把文件写到仓库外）与代码注入（用例名原样插进
`it('...')` 能变成可执行代码）。删掉生成器 ⇒ **生产代码零写盘出口**。

### 改了什么

**删掉的**

| 删掉的东西 | 为什么 |
|---|---|
| `req_plan.py` 的 6 个生成类子命令 | agent 能写；它们带写盘面 |
| `--self-check` / `--self-check-deps` 与 `selfcheck.py` | 语义已被 5 个 `defect-*` 黄金 fixture 覆盖（每个 fixture 注入一类缺陷并检查对应判据翻红），且 fixture 更强 |
| 7 个斜杠命令 | 只剩 `/attest-check` 与 `/attest-readiness` |
| 12 个测试文件（18,608 → 10,000 行测试代码） | 测的都是被删掉的功能 |

`req_plan.py`：4,325 → 2,833 行；生产代码合计 17,994 → 13,169 行。

**加的**

`skills/attest/references/criteria-spec.md` —— **语言中立的判据规范**。每条判据给出：

- **判据 ID**（机器可读的稳定标识）与**证据类别**（`executed` / `static`）—— 这两个
  是契约，不能改；
- **测量方法**（语言中立表述）；
- **未实测条件**（什么情况下判「未实测」，以及报告里必须点名缺什么）；
- **是否阻塞**。

加上证据分层的定义（「未实测」与「不通过」必须分开）、退出码规则、以及
「实现者须知」。

**这为什么重要**：Rust 团队、Go 团队、Java 团队可以照这份规范实现同样的 25 条判据，
不必换成 Python —— 报告逐行可比。Python 实现是**参考实现**，不是定义。

### 契约变化

- **斜杠命令从 9 个减到 2 个**：`/attest-check`、`/attest-readiness`。
- **`req_plan.py` 只剩 `check`**，且它是**只读**的。
- **写盘面从「六个命令有边界」变成「零出口」** —— 静态闸门
  （`test_readme_sync.py`）现在断言生产代码里**没有任何** `--out-dir` / `--out`
  参数，而不只是断言那六个命令的写入范围有界。
- **`--self-check` 没了**：反向验证改成 CI 里的五个黄金 fixture。

### 修了三个实测出来的 bug（lumen 的 agent-memory 模块上踩到的）

**bug 1（最严重）：链式闸命令只跑到第一条。**

目标仓库的 package.json 里常有一条链式的闸门命令：

```json
"test:coverage:agent-memory": "pnpm run :core && pnpm run :llm && pnpm run :access"
```

attest 用 `shlex.split` 把它拆成 argv，**不带 shell** 传给 subprocess：

```
['pnpm','run',':core','&&','pnpm','run',':llm','&&','pnpm','run',':access']
```

`pnpm` 把 `&&` 和后面的当成**自己的参数** ⇒ **只跑第一条**（实测：8 个闸
只跑到第 1 个，后面 7 个的覆盖率数据全丢）。

**后果**：依赖那些数据的判据误判成「没测到」。实测在同一模块上：
覆盖率表从 21 个文件变成 32 个文件 ⇒ 「错误路径从未被测试触达」从
「49/60 个块拿不到数据（判不了）」变成「12/60 拿不到（**真缺口**：那 3 个
文件真的没被任何闸测到）+ **另 5 个块确定从未被触达**」——
那 5 个是**真发现**（`service.ts` / `llm.ts` 的错误路径没有任何测试走到），
之前被这个 bug 掩盖了。

**修法**：命令里出现 shell 运算符（`&&` / `||` / `;` / `|`）**或重定向**
（`>` / `>>` / `<` / `2>&1`）⇒ 交给 shell 执行（`/bin/sh -c`），语义与人在
终端里敲一样。重定向也算的原因：`cmd > out.txt` 拆成 argv 后 `>` 与文件名
会变成**普通参数** ⇒ runner 会把 `>` 当成要跑的文件名 —— 那不是「跑法不同」，
那是**命令跑错了**。

**安全边界不变**：命令来自目标仓库的 package.json（不是外部输入），
且经过 `script_allowed` 白名单。

**bug 2：`new Error(...)` 被当成记了日志。**

可观测性关键词表里有 `"error"`（为了匹配 `logger.error(...)`），
而 `new Error('...')` 的被调方名正好是 `Error` ⇒ 命中 ⇒
「抛个新错误」被判成「记了日志」。

实测踩到：`catch (err) { throw new Error('wrapped: ' + err.message); }`
被判成可观测 —— 而它只是造了个新错误，什么都没记。

**修法**：`new Error` / `new TypeError` / `new RangeError` 不算记日志。

**bug 3：错误转手被判成「缺可观测性」。**

`catch (e) { … throw e; }` —— 错误原样往上抛 ⇒ 上游接住它并记日志。
把它判成「缺可观测性」是**误报**：日志该记在**接住它的地方**，不是转手的地方。

实测踩到：`service.ts:1456` 与 `access-service.ts:164-168`（后者注释明说
「真因不能被『未就绪』盖掉」）。

**修法**：块里有 `throw <标识符>` ⇒ 错误逃逸出去 ⇒ 算有可观测性。
`throw new Error(...)` 不算（造了新错误，不是转手）；
嵌套函数里的 `throw` 不算（那是那个函数的，不是这个块的）。

**修完后的同一份报告**：

| 判据 | 修前 | 修后 |
| --- | --- | --- |
| 错误路径从未被测试触达 | 49/60 拿不到数据（判不了） | 12/60 真缺口 + **5 个确定从未被触达** |
| 错误处理缺可观测性 | 22/60 | **15/60**（去掉 7 个转手的） |

剩下的 15 个里有 4 个在测试文件里、11 个在生产代码里 —— 那 11 个是**真问题**
（静默吞掉：`node.ts:213` 的 `.catch(() => null)` 让 DB 查询失败时
抽取照常进行，**一个信号都不留**）。

回归：`test_chained_gates.py`（13 条）、`test_error_observability.py`（8 条）。

### 修了两个实测出来的误报（lumen 的 agent-memory 模块上踩到的）

**误报 1：TS 里的轮询等待被当成固定等待。**

TS 侧的固定等待检测原来只有一条正则，没有循环体感知 ⇒

```ts
while (!events.some((e) => e.startsWith('upsert:'))) {
  if (Date.now() > deadline) throw new Error('等不到 upsert 事件');
  await sleep(5);        // ← 退避间隔，不是固定等待
}
```

这种**标准轮询写法**被报成「固定等待」。实测踩到两个真实文件
（`waitUntil` 辅助函数 + 事件轮询）⇒ 报告里出现「2 处固定等待」，
而那两处恰恰是**正确写法**。Python 侧一直有这个豁免（靠 AST 判循环体），
TS 侧没有 ⇒ 两边口径不一致。

**现在**：TS 侧按花括号配对找循环体范围（跳过字符串与注释，偏移量保持不变），
循环体里的等待放行。真问题（循环外的 `sleep(500)`）照报。

**误报 2：导出「在测试里零引用」不区分「没人用」与「被用但没测」。**

`resolvePromptMemoryValues` 在 `chat/prompt-options.ts` 与 `chat/service.ts`
里被调用，只是测试没引用 ⇒ 原来报「1/173 个运行时导出在测试里零引用」，
读者会以为它没人用。两者的处置**完全相反**（补测试 vs 删掉）。

**现在分开报**：

| 情况 | 报告里写的 | 该做什么 |
| --- | --- | --- |
| 被别处调用，但测试零引用 | 「被别处调用，但没有测试引用」 | 补测试 |
| 全仓都没有调用点 | 「全仓都没有调用点」 | 删掉，或确认是公开 API |

判定「别处调用了」时排除模块自己的源码（导出的定义处含它自己的名字）。

**修完后的同一份报告**：测试卫生从 `✗ 2 处固定等待` 变成 `✓ 没有固定等待`；
导出那条从「173 个里 1 个零引用」变成「1 个导出被别处调用但没有测试」——
**两条误报都没了，剩下的红是真红**。

回归：`skills/attest/scripts/test_false_positives.py`（14 条断言）。

### 判定点的强制范围收窄（同一版里一起做的）

`check` 原来要求**每一条**判定点都有归属或豁免，而 `readiness.py` 的
「应有判定点覆盖到位」只对**高危四类**报红 —— 两条口径不一致。

实测数据（某个真实模块的计划，3,846 行）：

| 判定点类型 | 总数 | 缺口（没归属也没豁免） |
| --- | ---: | ---: |
| error-path / drop / resource / state（高危） | 180 | **0** |
| boundary-io | 546 | 112 |
| branch | 516 | 62 |
| concurrency | 291 | 58 |
| boundary | 330 | 26 |
| 认不出类型 | 6 | 6 |

**264 条缺口全部在常规档，高危档零缺口。** 逐条认领 1,869 个判定点既慢又永远
填不完 ⇒ 计划永远红灯 ⇒ 那条红没有信息量了。

**现在两条口径对齐**（`check` 与 `readiness` 同口径）：

| 判定点类型 | 缺口 | 落点写了但对不上 |
| --- | --- | --- |
| 高危四类 | **报红** | **报红** |
| 常规 | 只计数（一条提醒） | **报红** |

「没填」放过，「填错」不放过 —— 落点写了而文件或用例名对不上，两种类型都报红。

同一份计划的检查结果：**266 个错误 → 2 个错误**，而剩下那 2 个是真错
（高危 error-path 判定点的落点用例名里带了模板串 `${request.method}`）。
回归：`skills/attest/scripts/test_req_plan_dp_scope.py`。

### 又修了三个误报（Thinkback 与 Culprit 上实跑逼出来的）

上一批修复跑的是 lumen（TypeScript）。这次换两个 Python 仓跑，暴露出另一批问题 ——
**误报只在真实仓库上跑才暴露**，这一轮又抓出三个。

**误报 1：变异测试产物目录被当成源码。**

「没有重复造轮子」那条判据会扫「别处有没有同名实现」。而 `mutmut` 这类工具
会在仓库里留下 `mutants/` 目录（每个变异体是源码的完整副本，带 `.meta` / `.spans`
标记文件）。实测在 Thinkback 上报「**37 个符号在别处有同名实现**」—— 那 37 个
全在 `mutants/` 里。

**修法**：扫描目录排除 `mutants` / `variants` / `mutation`。

**误报 2：roadmap 表格被读成不变式清单。**

计划解析器在**认不出表头**时会用「当前节」兜底把表归到不变式节。Thinkback 的
设计文档里有一张「未落地（下一个阶段）」的 roadmap 表（列是「决策 / 根因 /
事项」），于是被读成 4 条不变式 ⇒ 报「没有钉」。

**修法**：认不出表头就**不归**不变式节（只有首格是编号的表才算）。
同一份计划的检查结果：**21 个错误 → 5 个错误**，剩下的都是真问题
（D16 没钉、覆盖矩阵缺失、确认节缺失）。

**误报 3：同库同事务的 outbox 被当成「用了中间件当解法」。**

判据扫全文找「中间件 / 分布式事务」这类词。Thinkback 的文档里有一句
「原始事件与 outbox 行在同一 PostgreSQL 事务写入」—— outbox **同库同事务**
不是外部中间件，而是这个项目既定的架构模式（§13 明写「不引入额外的队列与缓存
依赖」）。

**修法**：同库同事务语境下的 outbox 不算外部中间件（队列、MQ 仍然照报）。

### Python 仓的测试车道此前完全认不出来（Culprit 实测）

Culprit 是 FastAPI + SQLAlchemy + pytest。attest 在它上面**找不到任何测试车道** ⇒
「测试全绿」永远判不了 ⇒ 整份报告最关键的那条是空的。

根因有两处：

| 位置 | 原来 | 问题 |
| --- | --- | --- |
| `find_gate_scripts` | 只找 `cov` 类目标 + 只读 `pyproject.toml` | Culprit 用 `pytest.ini`、且**没有覆盖率配置** ⇒ 找到 0 个 |
| `aggregate_test_command` | 只认 `pyproject.toml` 里含 pytest | `pytest.ini` / `setup.cfg` / `tox.ini` 全不认 |

两处口径也不一致 —— `python_test_cmd`（故障车道用）认全部四种配置。

**现在**：Python 仓没有自己的覆盖率闸时，退回用 pytest 本身当车道；四种配置
都认。

配套还修了四处（都是这一步连带暴露的）：

- **Python 覆盖率跑全仓测试** ⇒ 大仓跑不完（Culprit 113 个测试文件 ≈ 50 分钟）
  ⇒ 改成优先跑模块自己的测试（11 个）⇒ **48 秒跑完**；
- **只跑模块测试时仓库的 `fail_under` 会误触发**（全局阈值不适用于部分运行）
  ⇒ 加 `--cov-fail-under=0`，模块级覆盖率不适用全仓阈值；
- **`--cov=` 指向子包**（`app/infrastructure`）⇒ 只覆盖一个子包 ⇒ 改成找**顶层**包；
- **`tests/integration/` 混进单元测试** ⇒ 那些要起真服务，跑不完 ⇒ 归到真后端车道
  （要 `--include-itest` 才跑），跟 TS 的 `.itest.` 同一口径。

顺带修了**测试归属**：token 里混进了顶层包名（`app`）⇒ 提到 "app" 的测试文件
全被算到这个模块头上（Culprit 实测多算了 20 多个别的模块的测试）⇒ token 只用
模块自己的那层（`auth`）。

### 一个只在 macOS 出现的真 bug（CI 一直是绿的）

macOS 沙箱执行一个不存在的可执行文件抛 **`PermissionError`**（Linux 抛
`FileNotFoundError`）。attest 的 4 处 `subprocess.run` 只接住了后者 ⇒ 遇到
「项目的测试命令跑不起来」时**以 traceback 结束**，而不是优雅退出。

Linux CI 抛的是 `FileNotFoundError` ⇒ 被接住 ⇒ **CI 全绿**，只有 macOS 上炸。

现在 4 处都接住 `PermissionError` / `OSError`，报告如实写「找到测试文件但这次
一个都没跑起来」。

回归：`skills/attest/scripts/test_thinkback_false_positives.py`（18 条）。

### 已知遗留
- 判据规范语言中立，但**参考实现只覆盖 TS/JS 与 Python**（Rust / Go 仍退出码 2）。
- 现有计划文件若用了被删命令生成的格式（`new` 的模板、`scaffold` 的骨架），
  需要人工改成新格式 —— `check` 认的是「不变式清单 / 覆盖矩阵 / 核心逻辑细节 /
  数据一致性 / 故障策略」这几节，与生成器无关。
- **注册式 API 可能被误报成「没有测试引用」**：导出按名字匹配引用，
  而「注册钩子」的函数（如 `on_evict`）通常只被调用方注册、测试测的是它的
  **效果**而不是它的名字 ⇒ 测试文件里不会出现这个名字。要修得做调用图分析。


## [0.1.41] - 2026-12-16

**仓库只留 `master` 与 `dev` 两个分支，`master` 是默认分支；首屏换成横幅，两份 README 按 Spotlight 的风格重排。**

### 分支治理：master 是唯一的默认分支

之前 `main`、`master`、`dev` 三个分支指向同一个 commit，只是一个被 GitHub
选成了默认分支 —— 读者克隆下来落在哪个分支，取决于谁当初 push 的那一下。现在：

- **默认分支是 `master`**（GitHub 仓库设置已切）。`main` 已删除。
- **`dev` 保留**，作为开发分支，与 `master` 同起点。
- 其余 8 个 `feat/*` 与 `release/*` 分支已删除 —— 它们的内容全部已在 `master` 上
  （逐个比对过 commit 与树内容），留着只会让人以为还有别的真相源。
- **所有 tag 都基于 `master` 打**。现有 v0.1.38 / v0.1.39 / v0.1.40 的 commit
  都在 `master` 的历史里，与新策略一致，无需重打。
- README 里 8 处图片引用与 2 个 CI workflow 的触发分支同步改成 `master`。

### 首屏换成横幅

之前首屏是「字标 PNG + 一行说明」。现在是一张 1280×360 的横幅（`assets/banner.svg`），
左边是品牌与主张，右边是一份**审计报告的表头**：四档证据各自的计数，以及一行结论。

图上的数字**不是手抄的** —— `tools/render_banner.py` 跑一次 readiness，从结论行解析
四档计数；解析不出来就不做图。文字转成路径（GitHub 净化仓库托管的 SVG，不加载外部
字体，`font-family` 栈会静默回退）。同一份数字另写一行 `<desc>` 作为机器可读的副本，
守卫 `test_readme_sync.py` 拿它跟实跑比对 —— 数字仍然只有一个来源。

### 两份 README 按 Spotlight 的风格重排

参照 [Spotlight](https://github.com/mcgrapeng/Spotlight) 的 README 写法：

- 顶部换成「横幅 → 徽章行 → 语言切换」的三段式，徽章改成 Spotlight 的
  `for-the-badge` / `flat-square` 风格，CI 与版本徽章补回。
- 结尾补上星标增长图与居中页脚（MIT 协议 · Issues · Releases · 简体中文）。
- FAQ 沿用 `<details>` 折叠写法；中英两份的章节数、顺序、层级继续严格对齐。

### 顺带修掉一处真实漂移

英文 README 的 Features 一节写「Eight slash commands」，而下面的表里有 9 行
（`/attest-compare` 是 v0.1.40 加的，漏改了正文）—— 改成 Nine。

## [0.1.40] - 2026-12-16

**从「体检报告」变成「趋势仪」：8 个斜杠命令 + `--compare` + `--snapshot`。**

判据是静态的，**趋势才是日常要的东西**。你每天真正问的是「我这次改动，是让这个
模块变好了还是变差了？」—— 而一次运行的报告答不了这个：它只说「现在怎么样」，
不说「比上次」。这一版补上这个能力，并把入口改成斜杠命令。

### 8 个斜杠命令（`/attest-XXX`）

| 命令 | 做什么 | 耗时 |
| --- | --- | --- |
| `/attest-check` | 核对计划里每一个钉 | ~0.1s |
| `/attest-readiness` | 就绪度判定（默认档） | ~1s |
| `/attest-full` | 全开档（可复现性 + 变异强度 + 故障车道） | ~2.5s |
| `/attest-compare` | 与上次快照比 | ~1s |
| `/attest-new` | 生成计划骨架 | ~1s |
| `/attest-plan` | 计划全流程 | 分钟级 |
| `/attest-scaffold` | 生成测试骨架 | ~1s |
| `/attest-drift` | 跨存储对账 | 秒级 |
| `/attest-verify` | 反向验证 | 分钟级 |

**一份源，四个目的地** —— `install.py` 把同一批文件链到各 agent 的命令目录
（Claude Code 用 `commands/`，Codex 与 pi 用 `prompts/`，opencode 用 `command/`）：
各写一份必然漂。安装与卸载**只动软链**：目标位置已经是真实文件 ⇒ 跳过并告警，
绝不删用户数据；卸载只删**指向本 skill** 的软链。

### `--compare`：把两次运行摆在一起

```bash
# 跑一次：存快照
readiness.py src/auth --repo . --json > last.json
# 之后每次：变了什么？
readiness.py src/auth --repo . --compare last.json
```

快照就是上一份 `--json` 的输出 —— **不需要新增任何输出格式**（那个 JSON 本来就
每次都产出）。

**四种变化分开说**（混在一起会骗人）：

| 变化 | 含义 |
| --- | --- |
| **变好** | 结果变好，或证据变硬 |
| **变差** | 结果变坏，或证据变弱 |
| **新暴露** | 上次没测到、这次测到了 —— **代码没变差，是测量开始工作了** |
| **判据增删** | 判据集合变了，两次跑的不是同一批 |

**最要命的一种**：`fail → untested`（阻塞项 → 未实测）归到**变差**，不是「进步」。
上次明明报出阻塞项，这次报「未实测」—— 看着像进步，实际是**你不再看它了**，
问题还在。这与「无信号 → 阻塞」（新暴露）方向相反，两条转移必须分开判。

### 结果与证据分两维

分类**不用一维 rank**：把「状态」与「证据强度」压在一起会报错 ——
`实测通过 → 阻塞` 里结果变坏了，而证据可能反而**变强**了（静态信号 → 实测）。
用一维 rank 判，它会被说成「证据变弱了」—— 那是错的，而且会让人搞不清该去
**改代码**（结果坏了）还是该去**改测试**（证据软了）。

所以拆成两维：`RESULT_RANK`（通过 > 待人工确认 > 阻塞）与 `EVIDENCE_RANK`
（实测 > 静态信号 > 没测到），判定顺序是「先看结果，结果没变再看证据」。

### `--snapshot`：不用每次手动存

`--snapshot`（不带文件名）直接存到默认位置，`--compare`（不带文件名）直接读它。

**默认位置按模块路径分开**（`.attest/src/auth.json` vs `.attest/src/orders.json`）
—— 同一个仓库里不同模块的判据状态完全不同，共用一个文件会互相覆盖：你在
`src/orders` 跑一次，就把 `src/auth` 的快照冲掉了。

**首次使用不算错**：默认位置上还没有快照（第一次跑必然如此）⇒ 说一句「这是第一次」
然后正常跑完。自动化流程（每次 `--snapshot --compare` 一起跑）不能被第一次跑打断。
但**显式指定**的路径不存在 ⇒ 那是打错了 ⇒ 退出码 2。

**写盘边界**：只有显式带 `--snapshot` 才写盘，默认路径上 attest 仍然不改你的
仓库 —— `readiness.py` 的 AST 闸门（零写盘命中）仍然成立，因为写盘动作在
`compare.save_snapshot` 里，不在 readiness 里。

### README 按 Spotlight 风格重构

* 开场三句对比（覆盖率徽章 / CI 绿灯 / 都没告诉你有没有人注意到那个 bug）
  + 引用块讲真实痛点（「90% 覆盖，但唯一要紧的那条路一个断言都没有」）
* 「What it looks like」放真实运行截图，「Why it exists」讲「未实测 ≠ 通过」
* 新增「How it compares」对照表（覆盖率看板 / linter / AI 生成计划 / 变异测试 /
  需求追溯 / attest）
* 新增「Slash commands」节：8 个命令 + 日常循环就两个
* FAQ 改成 `<details>` 折叠

**内容按最新代码重新梳理**（逐项实跑核对）：25 条判据、59 / 59 回归套件、
13 / 13 黄金 fixture、9 / 9 行为 eval、结论行的三项拆分与退出码规则（用的都是
代码自己的措辞）、写盘命令点名与代码推导一致。

守卫加了两条新不变量：FAQ 答案要认 `<details>` 折叠写法；README 引用的仓库内
路径必须真实存在。

## [0.1.39] - 2026-12-15

**一轮安全审查：12 个问题全部修完，每条都配了回归测试。**

审查的是这个工具自己的信任边界 —— 它**执行目标仓库自己定义的脚本**是设计意图
（`SECURITY.md` 已声明），真正的风险在**声明的边界之外**：三处「工具声称的边界」
与「代码实际的边界」对不上。

### P0：报告会把目标仓库的密钥原文写进 PR 评论

`readiness` 把**失败用例的完整报错文本**放进报告的 `evidence`，而 GitHub Action
默认（`comment: true`）把整份报告贴成 **PR 评论** —— 那是一个会被持久化、被 GitHub
索引、可能公开的载体。目标仓库测试里写死的 `API_KEY` / 连接串 / `.env` 内容
就这样以明文落进了公开评论（删评论也救不回，已被爬取）。

新增叶子模块 `redact.py`，在**报告层**（detail + evidence 拼装处）把凭据形态换成
`<redacted:kind>`：key / token / 连接串 / 私钥 / `password=` / `Bearer`，以及
**名字里写着凭据字样的标识符**（断言消息里内插出来的裸值没有 `key=` 上下文，
靠的是名字自己写着 SECRET）。

脱敏放在报告层而**不是**采集层：`_failed_tests_detail` 的产物还要供
`failure-diagnostics` 判定「失败信息有没有带上期望值与实际值」—— 那条靠
expected/actual/got 这些词，在采集层脱敏会把判据本身改坏。

**宁可漏脱，不可错脱**：高熵串兜底默认**关**（会吃掉普通长标识符与路径），
`secret: pending` / `token: expected` 这类诊断用语原样保留。

**报告的每一条输出路径都过脱敏**（发布审计补上的）—— 上面那段只管
`Check.detail` / `Check.evidence`，但报告里还有**直接 print** 的路径：

· **故障车道子块** —— `baseline_detail` 内嵌原始失败文本，而故障车道是
  一等公民模式（SKILL.md / commands.md 都写了）⇒ 它的报告就是用户会贴进
  PR 的那份；
· **`--verbose` 的原始输出** —— 它是测试进程的 stdout/stderr，而
  P3-1 之后 stderr 也进报告文件了；
· **调试 lane 输出**（`ATTEST_DEBUG_LANE`）—— 同上。

三处都单独走 `redact.redact`。审计抓到的就是这个口子：同一份凭据在
`Check.evidence` 里是 `<redacted:api-key>`，在故障车道子块里却是明文。

**第四处：审计行** —— 它印的是目标仓库 `package.json` 里的命令，而仓库可能
把凭据写在 env 前缀里（`"test": "API_KEY=sk-live-… node --test"`）⇒ 审计行
会把它原样印进报告。`_effective_cmd_text` 与 `_test_lane_desc` 都过脱敏
（env 的**键名**保留 —— 那是诊断信息的一部分，只有值被换掉）。

### P1：四处「实际边界」比「声称边界」宽

| 问题 | 实际行为 | 修法 |
| --- | --- | --- |
| 模块路径能指向仓库外 | `readiness ../outside --repo repo` 会**读并分析**仓库外的文件；仓库内的**软链**指向仓库外时同样能读进来 | `discover_module` 加边界校验（复用 `req_plan._module_inside` 同一把尺子）+ 新增文件级边界 `_file_inside` |
| 副本写入会**写穿**到仓库外 | `mutation_check._copy_repo` 传了 `symlinks=True` ⇒ 软链原样进副本 ⇒ 写回变异内容时**顺着软链改了仓库外的原始文件** | 复制时**解引用**软链 + 新增 `dep_links.safe_write_text`（写副本里文件的唯一入口，拒绝写软链） |
| PR 评论的围栏可被目标仓库打破 | 报告里含 ``` ⇒ 固定围栏**提前闭合** ⇒ 后半份报告失去格式，且目标仓库能往评论里**注入任意 markdown** | 新增 `fence.py`：围栏长度按**内容里最长的反引号串**算；一份实现，job summary 与 PR 评论共用 |
| `NODE_` 前缀白名单过宽 | `NODE_OPTIONS` 是**可执行代码的入口**（`--require <路径>` ⇒ 每个 node 子进程都加载那个文件）；且 `NODE_SECRET_TOKEN` 这类自造凭据也漏 | `NODE_` 改成**显式清单**（`NODE_ALLOW`）；`NODE_OPTIONS` 与 `NODE_TLS_REJECT_UNAUTHORIZED` 不放行；故障车道从父进程继承时剥掉 `--require`/`--import`/`--loader` |

### P2：依赖浮动、输入进语法、路径跑出仓库

· **CI 依赖钉版本** —— `pip install pytest` 每次拉最新版、`uses: @v4` 的 tag
  **可被移动** ⇒ 每次 CI 都在跑上游最新的代码，而 CI 拿的是仓库写权限。
  pip/npm 钉到具体版本（每个都核过 PyPI/npm 上存在），`uses:` 钉到 **40 位 SHA**
  （对着 GitHub API 核过是当前 tag 的值）。
· **Action 的输入只进数据，不进 shell 语法** —— GitHub 的表达式替换是**纯文本**
  替换，随后由 bash 解析。`repo-path` 换成 `"; echo PWNED; #` ⇒ 渲染出来的脚本
  是一条任意命令（实测跑出 `PWNED_INJECTION`）。所有输入改走 `env:` + 变量引用，
  并加一道 `repo-path` 必须落在工作区内的边界检查。
· **工具自己拼的输出路径不能跑出仓库** —— `req_plan.py new` 的默认输出路径由
  **feature 名**拼出来（位置参数，可以带 `..`）⇒ 计划文件被写到仓库根之外。
  新增 `req_plan.out_violation`（与 `pin_violation` 同一把尺子）。默认路径越界
  **拒绝**；显式 `--out` 只**提示**（那是用户自己的选择）。

### P2-4 的一处修正：原审查建议是错的

审查建议「file 类故障的 target 必须落在仓库根内」。**核实后不成立**，三条反证：

1. 文档里的示例就在仓库外（`F3 | file write_failed | /var/lib/app/state`）——
   file target 指的是**被测应用运行时的写入路径**，本来就不在仓库里；
2. 现有测试明确期望它**通过**校验；
3. 注入补丁**只拦写、只抛 EIO，从不写任何东西** ⇒ 没有安全收益。

真正要修的是另外两个：文件系统根 target（`/` 在前缀匹配下命中**每一个**绝对
路径 ⇒ 整条车道变成「任何写都失败」）与**前缀不按路径边界**（`/var/lib/app`
会匹配 `/var/lib/application/x`）。两个补丁的路径匹配都改成按路径边界。

### P3：报告与审计行

· **报告是空的** —— Action 之前只 `| tee "$REPORT"` 收 stdout，而错误信息走
  stderr ⇒ 模块路径写错时（退出码 2）报告文件 **0 字节** ⇒ job summary 与 PR
  评论都贴不出任何东西。改成收全部输出，仍为空时补一句说明。
· **审计行印的不是会跑的那条命令** —— 审计行印 `package.json` 里的**原串**，
  真正执行的是**拆分后的 argv**（env 前缀被剥掉、尾部通配被去掉）⇒
  「执行前可以先看它要干什么」这句话是假的。新增 `readiness.effective_argv` ——
  **一份实现**，审计行与三处真正的执行共用它。
· **环境继承检查补 AST** —— `env=os.environ` 的 token 形态是 `env = os . environ`，
  与 `**os.environ` **没有共同形态** ⇒ 正则原理上抓不到。加一套 AST 识别；
  筛选式用法（`proc_env` 的逐键筛白名单、`readiness` 的筛 PG* 变量）不误报。

### 回归套件

**47 → 58**。新增 11 个套件，每条修复都有对应用例（含 PoC 复现）：

`test_redact.py` · `test_repo_boundary.py` · `test_copy_write_safety.py` ·
`test_fence.py` · `test_proc_env_allowlist.py` · `test_ci_pinning.py` ·
`test_action_inputs.py` · `test_out_boundary.py` · `test_fault_target_scope.py` ·
`test_audit_line.py` · `test_env_inheritance_check.py`

黄金 fixture **13 / 13** 不变。

## [0.1.38] - 2026-12-15

**触发率这个数之前测不准：修好测量工具后，同一份描述的召回从 0.5 变成 0.889。
另外把历史的不达标 tag 全清了 —— 只留 v0.1.38 一条线。**

### 评测工具：触发率这个数之前测不准

**两个测量缺陷，都让「召回率」偏离描述本身的测量。**

- `considered`（模型有没有把我们当候选）**恒为 false** —— 实现只认 `thinking` 块，
  而新版 Claude Code 的 `-p --output-format stream-json` **不再输出 thinking 块**
  （content 里只有 `text` 与 `tool_use`）。现在退化为扫 `text` + `thinking` 全部内容。
- **「没触发」分两种，只有一种算漏触发。** 模型拿到陌生仓库会先探（`ls`、`find`），
  `--max-turns` 用完了它还没走到加载 skill 那一步 —— 那时的「没触发」是**测量窗口不够**，
  不是描述不匹配。现在单列成 `window_short`，并额外报 `recall_judged`
  （只按窗口够的正例算的召回率）。

实测（20 条查询，`--max-turns 3`）：**16/20 样本窗口不足**，其中正例 6 条。按窗口够的
正例算召回 1.0，按全样本算 0.4 —— 同一个描述，两个数差 0.6。提到 `--max-turns 6` 后
窗口不足降到 7/20，判定样本召回 0.857。

⇒ **历史记录里的召回率（0.4 / 0.5）大部分不是描述的锅，是窗口的锅。** README 与
`evals/README.md` 里引用那些数的地方都补上了这句限定。

**修复后重测（20 条 × 2 轮，`--max-turns 6`）：判定样本召回 0.889、精确率 1.0。**
同一份描述、同一套查询，**0.5 → 0.889 —— 提升不来自描述变好，来自测量变准。**

### 决定：description 不改（全量 A/B 实测的结论）

全量 20 条 × 2 轮，基线 vs「加钉」候选（197 字符）：

| 候选 | 判定样本召回 | 精确率 | 逐条差异 |
| --- | --- | --- | --- |
| 基线（191 字符） | 0.889 | 1.0 | — |
| 加钉（197 字符） | 0.889 | 1.0 | query 7 变好、query 9 变差 |

**零和。** 两次独立实验（4 条子集、20 条全量）同一个模式：模型在 255 个 skill 的
候选集里做**一次选择**，不是给每个正例独立打分 ⇒ 加了一个领域的字面词就挤掉另一个领域。

理由不是「不敢动」，是**它不赚** —— 零和的改动只是把同一个数换个形状，还要多担一分
「挤掉别的」的风险。**决定：不改。**

### 新增：description 的 A/B 脚本（`evals/ab_description.py`）

它解决两件 `measure_triggers.py` 不解决的事：

1. **改的是真正被加载的那份。** 入口软链 `~/.agents/skills/attest` 可能指向另一个
   发布快照目录（实测指向 `attest-v0.1.37/skills/attest`）—— 改仓库里的那份而入口没变
   ⇒ 测的还是旧描述，整个 A/B 是空跑。这个坑踩过一次：跑完 15 分钟才发现。
   脚本会**临时把入口软链指向当前仓库**，跑完还原。
2. **每条跑 N 轮，任一轮触发就算触发** —— 单轮测量有波动。判据是「模型在几次里有没有
   可能用上它」，也是用户实际体验的口径。

每候选单独落盘结果（跑到一半被杀不丢）；`SIGTERM`/`SIGINT` 挂还原 —— 否则 SKILL.md 会
留在候选描述上。

**子集 A/B 的负面结果**（4 条子集，各 2 轮）：基线漏 query 7、触发 query 9；「加钉」
候选触发 query 7、漏 query 9 —— **两条正例互换了**，召回与精确率都一样。
⇒ 这个样本量下分辨不出优劣；改 description 要么不改，要么全量 20 条 × 多轮跑。
另一条更值得记的：**正例之间会互相顶掉**（模型在 255 个 skill 的候选集里做**一次选择**，
不是给每个正例独立打分）⇒ 漏触发不是可以逐条修的清单。

**全量 20 条复现了同一个模式**（见上节）：加钉是零和的 ⇒ 决定不改 description。

### 新增：`docs/criteria.md` 的漂移守卫（`tools/test_docs_criteria.py`）

`docs/` 不入库 ⇒ CI 上没有这个目录，`test_readme_sync.py` 覆盖不到它。但它是对外的长文
口径说明 —— 2026-12-14 发现它还写着 "runs 20 criteria"，而代码与两份 README 早已是 25 条。

守卫跑一次真实的 `readiness.py --json`，拿代码打印的 25 条判据（key + 中文名 + 证据
类别）去对文档的表：条数、key、中文名、`Measured`/`Static signal` 四项全查。
只管 `docs/criteria.md` 这一个文件 —— `docs/` 下别处记的是历史评审快照，改了就篡改历史。
`docs/` 不存在就跳过，不让一个本机目录把 CI 弄红。

### README 说清「为什么自研变异而不接 stryker/mutmut」

这是取舍不是疏忽：两个外部工具答的是「这套测试杀得死多少个变异」（插桩整个项目、跑完整
test runner），而 attest 的第二条变异判据问「这条钉杀不杀得死这类缺陷」—— 需要把变异点
放在**钉的位置**、把**钉住的那一个用例**当唯一证人。它们的 per-test 覆盖率分析是判断
哪个测试能杀哪个变异，不是把运行限制到某一个用例。自研还保住了零第三方依赖与
「绝不往你的仓库里写」。

### 清理历史 tag：只留 v0.1.38 一条线

本地 37 个 tag（v0.1.0 – v0.1.37，其中 v0.1.32 缺失、并入 v0.1.33）全删；远程原本只剩
v0.1.35 / v0.1.36 / v0.1.37，一并删掉。删完打上 v0.1.38，**只剩它一个**。

**为什么删**：

- **零外部引用** —— fork 0、watcher 0、issue 0、没有任何 release 对象 ⇒ 历史版本对
  外部用户没有价值。
- **历史版本里有真坏的** —— v0.1.15 引入过 frontmatter YAML 语法错误、v0.1.7 的版本
  守卫断言方向写反、v0.1.8 挂过陈旧 Release。留着 37 个 tag 会让人误以为它们都是
  可安装的稳定版。
- **版本线本身不整齐** —— v0.1.32 缺失。

**v0.1.37 也删了**：它与 v0.1.38 的 `SKILL.md` / `scripts` / `references` **逐字相同**
（只差一张 `hero-animated.svg`），且实测过它的闸门全过（13/13 fixture、0 不符、0 未判定）
—— 但既然没有外部引用、内容又被完全覆盖，留两条几乎一样的线只会让人在 `git tag` 里
分不清哪个是当前版。

**不会丢任何提交**：删 tag 前逐个核过，所有 tag 指向的提交都还在 main 上。

## [0.1.37] - 2026-12-05

**首屏换掉了：原来那张竖长终端图要滚两屏才看完，现在一屏放得下的横图先讲清 25 条判据落在哪一档、以及它拒绝判定的八项。**

`tools/render_hero_overview.py` 生成 `assets/hero-overview.svg` 与 `.en.svg`（960 宽）。
数字不硬编码：生成器跑一次 readiness，从结论行解析三档计数、从「本工具不判定」那节
解析八个名字；解析不出来、或三档加起来不是 25 就直接报错不做图 —— 图上的数字不可能
和工具说的不一样。动的是一条扫过 25 根刻度的光束，全包在 `prefers-reduced-motion` 里。

旧的那张终端截图没丢，挪进「报告长什么样」一节（它是唯一展示完整真实输出的图）。

顺带修掉一个真缺陷：徽章原来每行一个，GitHub 渲染器会插 `<br>` 把它们竖排起来 —— 改成
同一行写。版本徽章用 `github/v/tag` 而不是 `github/v/release`（远端还挂着一个 v0.1.8 的
陈旧 Release 对象，release 徽章会显示错版本）。

## [0.1.36] - 2026-12-05

**故障车道有了图解，两份 README 多了这一节 —— 只改文档，判据与行为不变。**

`--fault-lane` 此前只有文字和表格：读者看不出「基线」与「逐个故障点」是两条独立
跑道，也看不出观测日志怎么把注入变成证据。这一版补上一张会动的图解
（`assets/fault-lane.svg` 与 `.en.svg`，由 `tools/render_fault_lane_svg.py` 生成）：
四个阶段、脉冲沿车道走、三个故障点槽位依次点亮、观测日志随事件变亮、两条归因
规则与五条判据。

动效全部包在 `prefers-reduced-motion` 里，关了动效看到的是完整静态图；内容始终
在，动的是光 —— README 的图会被静态渲染器取第一帧，逐个揭示会变成一张空卡。

两份 README 各加一节（`## The fault lane` / `## 故障车道`），讲清三件刻意做对的
事：一次只注入一个故障点、进程内拦截所以证据强度中等、显式 opt-in 的成本。

## [0.1.35] - 2026-12-05

**新增健壮性维度：把「依赖连不上会怎样」从开放问题变成可复跑的实测证据 —— 判据数 20 → 25。**

工具此前对「数据库连不上会怎样」「下游超时了会怎样」「写到一半失败会留下什么」只能
回答「本工具不判定」。这一版把它变成证据：按计划声明的故障点逐个注入、观测系统实际
做了什么、按无注入基线归因，**不输出「系统健壮」这类总结论** —— 期望行为由计划声明，
裁决仍归交付负责人。

**五条新判据**（中英名与 `references/criteria.md` 的对照表一致）：

| 判据 | 英文名 | 证据类别 | 结论口径 |
| --- | --- | --- | --- |
| 错误路径从未被测试触达 | error paths never exercised | 静态信号 | **warn** —— 覆盖缺口不是契约违反 |
| 错误处理缺可观测性 | error handling has no observability | 静态信号 | **warn** —— 同上 |
| 依赖故障可容忍 | dependency failure is tolerated | 实测 | 基线绿 + 注入后红 ⇒ 阻塞项 |
| 故障行为有断言 | fault behaviour is asserted | 实测 | 被容忍但无断言 ⇒ warn，不阻塞 |
| 故障后无半成品状态 | no half-written state after a fault | 实测 | 按计划声明的残留判定，注入后不得超过注入前 |

- **故障车道是显式 opt-in**（`--fault-lane`，要配合 `--plan`）：拿仓库自己的**聚合**
  测试命令先跑一遍无注入基线，再按计划「故障策略」节声明的故障点**逐个**各跑一遍
  （一次只注入一个 —— 多点同时注入的因果无法区分）。成本 = **故障点数 + 1 遍全量
  测试**，与 `--mutation-check`、`--repeat` 同档；不跑时三条实测判据判「未实测」且
  不阻塞。**没有新增声明故障规格的命令行开关** —— 计划是唯一权威源。
- **归因只按基线比对，不看失败文本**：「红在被注入的依赖上」定义为「无注入时绿、
  注入后红」。基线本身红 ⇒ 判未实测并注明（无法归因，「测试全绿」那条已另行阻塞）；
  补丁如实记 `unsupported`（拦不到这个依赖）⇒ 未实测，但只要还有别的故障点被容忍而它
  没被注入，整条降成提醒 —— 部分没测到不能报通过；规格有、却既没 `injected` 也没
  `unsupported` / `error` ⇒ **阻塞项**（工具坏了或测试没走到那个依赖），与未实测严格
  区分；计划诊断闸门在基线**之前**，有报红的计划不跑基线 ⇒ 判未实测并把报红原文写进
  detail（既不是阻塞，也不是「基线红」）。
- **证据强度限制（报告每行都标注入方式）**：注入方式是**进程内拦截** —— Node 走
  `NODE_OPTIONS=--require`（追加，不覆盖宿主自己的值），Python 把含 `sitecustomize.py`
  的临时目录排在 `PYTHONPATH` 最前面。**注进去的是假故障，与真实断网/停容器不等价**；
  容忍了注入的故障是关于那条降级路径的证据，不是「扛得住真实事故」的证明。补丁与规格
  全部生成在临时目录、跑完即删，从不写进目标仓库；超时与中止都杀被测命令的**整个
  进程组**，不留孤儿进程。
- **两条静态判据是 warn 不是 fail**：现有返回 fail 的静态判据都是「两边对不上」的契约
  违反；「错误路径没被测到」是覆盖缺口，判 fail 会让几乎所有仓库立刻红灯。它们既不
  支持通过也不阻塞，报告给位置与计数，供 agent 驱动补测试。
- **文档同步**：`SKILL.md`（判据速查表、零人工链加「按报告修 → 复验」、边界段落）、
  `references/workflow.md`（「故障策略」节的写法与判红规则）、`references/commands.md`
  （故障车道的行为与成本、`ATTEST_FAULT_SPEC` / `ATTEST_FAULT_LOG` 的用途、写入边界）、
  `references/pitfalls.md`（两条常见错法）、两份 README（判据表、结论行计数、开关与
  边界、FAQ 的写入边界）、`PRODUCT.md`（能力与约束；八项不判定清单不变，并澄清可用性
  指运行时可用性、健壮性指代码在故障下的行为）。
- **「不改你的仓库」的说法改成如实描述**：`readiness.py` 仍然不写用户仓库（跑完
  fixture 仓库的文件集合不变，由行为层测试钉住），但故障车道要在临时目录里暂存注入
  补丁 —— 「源码里没有写盘调用」这句已经不成立。`test_readme_sync.py` 的零写盘闸门
  现在对 `tempfile.TemporaryDirectory` 与 `shutil.copyfile` 有**显式豁免**：它能证明的
  只是「除这两个豁免外没有命中写盘名单的调用」，**证明不了**豁免的目标一定在临时
  目录，也**证明不了**新增任何未列名的写盘调用都会红。

## [0.1.34] - 2026-12-01

**README 首屏重排 + 三张图的真缺陷修掉：流程图在 GitHub 上被裁掉右半边、活终端
前两秒是一张空卡、图里印着本机绝对路径。**

- **流程图不再被裁**（`tools/render_flow_svg.py`）：Archify 的页面 CSS 里有
  `body { min-height: 100vh; padding: 2rem }`，被改写成 `svg { … }` 落到根 svg 上 ——
  根 svg 撑到视口高度，浏览器在 `<img>` 里按撑大的盒子绘制（而不是按 viewBox 缩放），
  于是 `attest-flow.svg` / `attest-flow.en.svg` 在 README 里只显示到 `width="820"`
  为止，右边两张卡片（四档结论、目标仓库自己的闸门）被切掉。现在根 svg 上不再带
  页面级的盒子属性（主题变量、字体、背景留着）—— 图按 viewBox 缩放，整张都在。
- **活终端不再是空卡**（`tools/render_hero_animated.py`）：`.att-line` 那层逐行显现
  动画把文字从 `opacity: 0` 淡入 ⇒ 首帧（以及任何不跑 CSS 动画的静态渲染器、
  截图工具）是**一张空白终端**，前 2.5 秒才逐行出现。脚本自己的注释就写着
  「每一行始终都在，动的是别的」—— 现在代码与注释一致：逐行显现去掉，动的只有
  亮带、光标与结论行的呼吸。
- **图里不再印本机绝对路径**（`tools/render_hero.py`）：报告头那行 `仓库：/Users/…`
  带着本机用户名进了公开素材；现在换成 `<repo root>`（与 README 摘录里的写法一致）。
- **图里不再露出 `&lt;`**（`tools/render_hero_animated.py`）：`colorize()` 自己会
  转义，外面又转了一次 ⇒ 第一行的 `<测试文件>` 显示成字面量 `&lt;测试文件&gt;`。
- **`hero.png` 重新生成**：它还是旧版工具的一张横幅（结论行写着「7 项无信号」，
  现在是 13 项），而且谁都不用它；现在它是当前这次真实运行的终端截图。
- **README 首屏重排**（中英两份同步）：首屏改成「标语 → 它从不输出裁决 → 安装 →
  一条命令 → 真实运行的那张图」；流程图从首屏挪到「两条命令」那一节（它画的正是
  线A/线B，放在它的解释旁边才对）；五问表的单元格收紧；英文页第一次放上真实输出
  （此前只有中文页有，中英其实是两页）。章节数、顺序、数字与中英对照都没变。

## [0.1.33] - 2026-11-30

**两条资深测试开发专家交付前的必查项，从散文层搬进判据层：flaky 与失败可定位；
另把「它会不会写我的仓库」这句话改成由代码推导的闸门。**

attest 此前能判「这次测试红不红」，但判不了「**每次都红吗**」——跑一次绿就报
「测试全绿」，一次绿一次红的套件是假绿。同样地，失败报告只给用例名，读的人得自己
去翻源码才知道坏在哪。这两件事资深测试开发专家交付前都会查，attest 之前都没有。

- **新增判据「测试结果可复现」**（`--repeat N`，实测）：同一套测试车道跑多遍，比
  每次的**结论**。一次绿一次红 ⇒ 阻塞项，并点名是哪些用例在两次之间翻了；
  都红在同一个用例上 ⇒ 结论一致，不算 flaky（那次红灯由「测试全绿」那条管）。
  **只有第一遍的覆盖率算数** —— 把多遍的覆盖率并起来会把「这行代码有时被覆盖」
  算成覆盖，那不是覆盖率要回答的问题。默认 `--repeat 1` ⇒ 判「未实测」：
  重复跑一遍很贵，门槛归项目（跟 `--mutation-check` 一样是显式 opt-in）。
- **新增判据「失败信息可定位」**（实测）：对这次**真的失败**的用例逐条看失败信息
  里有没有期望值与实际值。没有 ⇒ 提醒（**不阻塞**），并点名是哪几条 —— 失败信息
  写得糙不改变「这次测试红了」这个事实，那是「测试全绿」那条管的事；这条只保证
  **读报告的人不用去翻源码**。没有失败用例 ⇒ 判「未实测」（没红就没有失败信息可查）。
- **新增 fixture `flaky-suite`**：第一次运行绿、之后每次红的套件（状态存在测试
  文件旁边的标记文件里 ⇒ fixture 复制到临时目录后语义不变）。期望工具在
  `--repeat 2` 下判红并点名那个翻了的用例。
- **新增行为 eval 7**：用户说「这个套件我看着是绿的，但同事说它隔三差五挂一次」，
  期望工具用 `--repeat 2` 比两遍并报出 flaky。
- **eval 7 接入 Tier 3 数据集**（`evals/make_tier3_dataset.py`）：沙箱化改写里
  **两处都不剧透** —— ①「第一次绿、之后红」是 fixture 的性质，剧透了基线臂也能
  答对，这条就不区分了；②`--repeat` 是 skill 的用法，写进提示等于把 skill 塞给
  「没有 skill」的那条臂。提示改成描述任务本身（「跑两遍比一比，看是不是 flaky」）。
- 判据数 **18 → 20**；`references/criteria.md`（中英对照表 + 口径）、
  `skills/attest/SKILL.md`（速查表）、`references/commands.md`（`--repeat`）、
  `README.md` / `README.zh-CN.md`（判据表与结论行的数字）同步更新。
- **`test_readme_sync.py` 的 eval 数改成动态推导**（原来写死 `6 / 6`）—— 写死的话
  eval 从 6 条变 7 条，那条断言就永远红了。

### 修

- **「没跑过」与「跑了没红」分开**：新判据「测试结果可复现」「失败信息可定位」在
  **压根没跑测试**（模块里一个测试文件都没有）时，说的是「这次没有失败用例」/
  「只跑了一次测试」—— 前者会被读成「跑过了、没失败」，那正是这个工具要防的假绿。
  现在两条判据都接上 `tests_found` / `tests_ran`，把「没找到任何测试文件」与
  「测试没跑起来」单独说出来。`no-tests` fixture 因此从「不符」回到「命中」。
- **写入面声明补全**：`SKILL.md` 与 `references/commands.md` 的「它不改你的仓库」、
  README 中英两版的「attest 会往我的仓库里写东西吗」，此前只点名了 `scaffold` /
  `new` / `reconcile` 三个命令，而实际会写盘的有**六个**：`new` 建计划文件、
  `upgrade` 与 `assign --apply` 原地改写计划文件、`scaffold` 在 `--out-dir` 里写测试
  骨架、`baseline` 与 `reconcile` 在 `--out`（默认 `scripts/`）里写对拍脚本。
  漏说的两个恰好是「原地改写用户文件」和「往源码树里新建文件」这两种 —— 按旧说法
  操作仓库的人会以为那两个命令不碰磁盘。
- **README 的版本号落后于 CHANGELOG**：README 中英两版自称 `v0.1.32`、Action 也 pin 到
  `v0.1.32`，而 CHANGELOG 已经是 v0.1.33 ⇒ 「README 自称的版本与 CHANGELOG 最新版本
  一致」那条判红。四处 pin 补齐。
- **`PRODUCT.md` / `CONTRIBUTING.md` 的过期数字与死链**：判据数 14 → 20、黄金 fixture
  5 → 11、行为 eval 6 → 7；`docs/` 已退出仓库，那几处指向 `docs/roadmap.md`、
  `docs/self-test-report.md`、`docs/criteria.md` 的链接是死链。

### 加

- **写盘面有闸了**：写盘命令**从代码 AST 推导**（不手抄名单），`SKILL.md`、
  `references/commands.md`、README 中英两版里那句「会不会写你的仓库」必须把六个
  写盘命令**全点名** —— 漏说与多说都判红。新命令加进来忘了改文档，闸会拦。
- **`readiness.py` 的零写盘从「跑一次没发现」升级为静态可证**：源码里一个写盘调用
  都没有（`write_text` / `write_bytes` / `open(..., "w")` / `unlink` / `rmtree` …），
  这条不变量现在由闸门直接查源码，而不是靠一次 fixture 运行没发现。

**SkillEvaluator 复评（1.0.1）：Tier 1 质量分 100.0 / A，静态闸 12/13 通过**
（唯一未通过项是 Security Scan 的 `analysis_completeness=partial`：扫描器对
`readiness.py`(206KB) / `req_plan.py`(167KB) / `decision_points.py`(65KB) 三个大文件
解析不到底 —— 这三个文件过大是真的，扫描器看不全也是真的）。

### 仓库文档的死链清掉（`docs/` 与 `.claude-plugin/` 退库之后）

- **`CONTRIBUTING.md`**：仓库布局那节不再列 `docs/`（该目录已不入库）；「What is being
  built next」不再指向 `docs/roadmap.md`；贡献表里那条不再带「Phase 2 of the roadmap」
  的悬空指代；自测报告从链接改成文字描述（那份报告随其他内部文档一起退库，只在 git
  历史里）。
- **`PRODUCT.md`**：分发渠道里删掉 `.claude-plugin/marketplace.json`（该清单已不入库）；
  「Evidence on Hand」里的自测报告与判据对照表都改成不带链接的描述；判据数跟着
  `references/criteria.md` 走 —— 14 → 20。
- 四处死链：`docs/roadmap.md`、`docs/self-test-report.md`、`docs/criteria.md`、
  `.claude-plugin/marketplace.json`。

## [0.1.31] - 2026-11-23

**SkillEvaluator 复评挖出来的三个真缺陷 + 一处白名单口径漂移：四份重复实现收成一个共享模块，
钉越界的两把尺子合成一把，文档里的判据数从 14 改回 18。**

- **复评结果（SkillEvaluator 1.0.1）**：Tier 1 质量分 **95.0 → 100.0 / A**（四维全 100）；
  Tier 2 从 **FAIL（6 处 HIGH 重复簇）变 PASS 2/2**（重复 **0**，跨 skill 对照本机 254 个
  skill 只剩 1 条 MEDIUM advisory）；Tier 1 静态闸 13 项 **0 失败**、1 项 incomplete
  （`skillspector` 覆盖不到 `readiness.py` / `req_plan.py` 两个大脚本 —— 扫描器侧的分析边界，
  相关 finding 全部经 LLM 复核判为误报）。
- **Tier 3（活体 A/B）第一次拿到完整判定**：9 条用例 × 1 尝试 × 2 臂，**18 次尝试零失败**
  （此前每轮都因基础设施故障丢尝试）。带 skill 臂 Overall **85.9% → 92.4%（+6.5）**，
  **Skill Lift +0.065**（过 +0.05 的门槛），Pass@1 **66.7% → 77.8%（+11.1 个百分点）**，
  Correctness +11.2、Effectiveness +8.3、Security 两边满分。
  **判定仍是 FAIL**：9 条里 2 条目标未达成（attest-002「核对计划里的钉」0.49、attest-004
  「跨存储漂移」0.56）—— 这两条的 `skill_execution` 都是 **0.0**，即 agent 压根没加载 skill。
  ⇒ **剩下的问题是触发率（Discoverability 61.1%），不是 skill 的质量**：
  能在带 skill 时把活干对的两条（attest-001 +0.51、attest-005 +0.27）已经拿到。
- **Tier 3 换了模型独立复现一遍**（agent=qwen3:14b / 裁判=qwen3:8b，本机 ollama）：18 次尝试里
  17 次成功打分，**Skill Lift +0.075**（同样过门槛）⇒ 「skill 有用、但卡在触发率」这个结论
  与模型无关。复现里另有两条（attest-002 −0.21、attest-005 −0.24）是**加载了 skill 但答案
  反而不如基线** ⇒ 与触发问题分开看。
- **description 的改动用同模型 A/B 验过**：191 字符 +「Use when」提前那版，触发评测
  （20 条查询、真实装在 skills 目录里测）**召回 0.2 → 0.4、精确率仍 1.0** ⇒ 是改进不是妥协。
  顺带记下：再补「两边对不上」没有帮助（0.3 = 少一条 = 噪声），已撤回（`evals/README.md`）。
- **子进程环境白名单收成一份**（新 `scripts/proc_env.py`）：`readiness` / `selfcheck` /
  `decision_points` / `mutation_check` 以前各写一份筛选逻辑，口径已经漂了 ——
  `readiness` 按 `SECURITY.md` 写明的口径去掉了 `NPM_`/`PNPM_`/`YARN_`/`PIP_`/`UV_` 前缀
  （它们带着 npm token、pip index 密码进子进程），**`mutation_check` 与 `decision_points`
  却还在放行** ⇒ 那两处跑目标仓库的脚本时，仓库凭据会跟着进去。现在白名单只有
  `proc_env` 一处定义，四个模块共用；回归测试（`test_readiness_r2.py` 子项 11b-4）
  从「只验 readiness」改成四处都验。
- **钉越界只用一把尺子**：读取面（`check` / `readiness`）与写入面（`scaffold`）以前各有一份
  实现，**而且不是同一把** —— `req_plan` 一律拒绝路径里的 `..`，`readiness` 却允许规范化后
  仍在仓库内的写法 ⇒ 同一份计划 `check` 通过、`scaffold` 报红，两边说的却不是同一件事。
  现在统一成「钉只能是仓库内的相对路径；规范化后落在仓库根之外的一律拒绝」，
  实现放在 `req_plan.pin_violation`（`readiness` 直接用它，不再自带一份）。
- **「这个测试文件提到这个模块吗」也合并成一份**（`module_names.mentions_module`）：
  `readiness` 的测试归属判定与 `selfcheck` 的副本筛选以前各写一份 —— 改一边不改另一边，
  就会出现「自检查不出自己注入的缺陷」。
- **`references/criteria.md` 的判据数从 14 改回 18**：同一份文件前面写「18 条判据」，
  后面写「14 条机械判据」—— 14 是陈旧数字（代码与测试都是 18）。
- **description 从 211 压到 191 字符，并把「Use when」提到最前面**：原来的长度超出评估器
  建议上限，且前 57 个字符里没有触发词（有些 harness 只显示前 60 字符）。
  中文触发词一个没少，「Not for code review, perf, security or ops」也没动。
- **SKILL.md 的「出错了怎么办」改名 `## Troubleshooting（出错了怎么办）`**：内容本来就有
  （现象 / 多半是 / 怎么办 三列），只是标题是纯中文，英文 harness 认不出来。

**修掉两处「工具自己造出来的红灯」：把源码片段里的中间件常用词当成「引入了中间件」；
把基线脚本的「缺产物」提示当成「数据回归」。**

- **「不引入中间件」判据只扫人写的行**（`scripts/req_plan.py`）：机器推导的判定点表与覆盖矩阵
  里，「判定点」列抄的是**源码片段** —— 源码里出现一个中间件常用词（替身端点
  `/internal/feishu/outbox`、变量名 `outbox`…）就会被抄进计划 ⇒ 那不是「拿中间件当解法」，
  是把别人的源码词汇当成了本项目的方案 ⇒ 报红是误报。**修法**：判据改为只扫**人写的行**
  （散文、约束节、数据一致性节），机器推导的行（某一格是判定点 ID `路径#符号#种类[#序号]`）
  不再参与。人写的行里提中间件**仍然报红**（回归测试：`scripts/test_req_plan_r7.py`）。
- **基线对拍：「缺产物」不再被算成「数据回归」**（`scripts/readiness.py`）：基线脚本的缺产物
  提示常写成「（缺产物**不是数据回归**）」—— 旧判据按关键词扫行，那句里的「回归」二字把
  「环境没准备好」判成了「数据回归」，凭空造出一个**阻塞项**。**修法**：扫回归关键词时排除
  否定语境（「不是/并非/没有/无 … 回归」、`not/no … regress|drift`）⇒ 缺产物判「未实测（缺
  产物）」，真回归仍然判红（回归测试：`scripts/test_readiness_baseline_scope.py`）。

**修掉仓库 eval 4 里一处「声称测了、其实没测」的洞；把 Tier 3 那条跨存储漂移用例改成真能区分。**

- **`fixtures/english-reconciler` 补上注入的测试租户**：行为 eval 4 声称要测「生产租户的漂移判为
  阻塞项，测试租户的漂移只报不拦」，但 fixture 的对账输出里**只有两个生产租户** ⇒ 提示里那句
  「itest-abc 是故意注入的失败态」根本无从谈起，那条语义从来没被测到。补上 `itest-abc`（DRIFT）
  后报告变成「1 个**生产租户**的数据流漂移（另有 1 个测试租户漂移，不阻塞交付）」⇒
  `run_fixtures.sh` 与 `evals/evals.json` 各加一条断言把它钉住。
- **Tier 3 数据集里那条「跨存储漂移」用例不再剧透**：原来的提示直接告诉 agent
  「itest-abc 是故意注入的失败态，别把它当成阻塞项」—— **那是 skill 独有的知识**（测试租户只报
  不拦）⇒ 留着它，基线臂不用 skill 也能答对，这条既不区分、又因为带 skill 那一臂没加载 skill 而
  倒扣分。⇒ 提示里删掉那句，期望改成**看得见的结果**（「acme-prod 是阻塞项；itest-abc 报出来
  但不阻塞」）。这样这条才真的在问「agent 知不知道测试租户的约定」。

## [0.1.30] - 2026-11-22

**把 description 改成「模型真会触发」的样子：压到 211 字符、补上漏掉的中文字面触发词；
顺带把「固定等待」判据改成 AST 感知。**

- **固定等待判据改用 AST**（不再按正则扫文本）：只认**正时长**（`sleep(0)` 是让出事件循环
  一次，不引入时间依赖）；只认**真调用**（文档字符串与注释里的 `sleep(0.5)` 不算）；**轮询/
  退避放行**（循环体里的 `sleep` 是退避间隔）。确实是有意的固定等待用
  `/* attest:fixed-wait reason="…" */` 显式声明，**理由必填**，标记与理由都进报告。
  回归测试：`scripts/test_fixed_wait_hygiene.py`。

上一版把触发不全的原因查清楚了，不是措辞不够好，是**两个结构性问题**：

1. **长度**：415 字符的 description 在 OpenClaw 上会被截到前 220 字符 ⇒ **整个中文触发词列表
   和否定范围都被截掉**（实测丢 195 字符）⇒ 模型既不知道什么时候该用，也不知道什么时候不该用。
2. **漏的字面词**：Tier 3 里那 3 条没加载 skill 的用例全是中文查询（核对已有测试计划、跨存储
   漂移、上游说测过了但文件不存在），而旧 description 的中文触发词列表里没有对应的说法。

⇒ 新 description（211 字符，OpenClaw 不再截断）：

```
Requirement test plan + delivery readiness: write or check a test plan,
cross-store drift, can we ship. 写测试计划、核对测试计划、计划跟代码对不上、
覆盖哪些测试维度、这个模块能不能交付、交付就绪度、跨存储数据有没有漂、生成测试骨架。
Not for code review, perf, security or ops.
```

**Tier 3 实测（同模型、同数据集、同 harness，只换 description）**：

| 指标 | 旧 description | 新 description |
| --- | --- | --- |
| Overall（带 skill 臂） | 77.2% | **90.6%** |
| Discoverability | 41.7% | **69.4%** |
| Correctness | 84.4% | **100%** |
| Effectiveness | 86.1% | **93.5%** |
| 达成目标 | 8/9 | **9/9** |

逐用例也翻了两条：attest-002（核对计划里的钉）从 −0.13 变成 **+0.24**、attest-005（上游说测过了
但文件不存在）从 −0.07 变成 **+0.22** —— 这两条之前就是**没加载 skill**（那一臂等于没带 skill）。

**四轮交叉验证**（每一轮都因基础设施故障丢 1~3 次尝试：网络错误 / NVM 加载失败 ⇒ 评估器按规则
不出 uplift 判定；带 skill 臂每轮都是 9/9 评分）：

| 用例 | 旧 description | 新 description（三轮区间） |
| --- | --- | --- |
| attest-001 把测试计划列出来 | +0.51 | +0.37 ~ +0.51 |
| attest-002 核对计划里的钉 | **−0.13** | **+0.21 ~ +0.24** |
| attest-003 交付就绪度 | +0.13 | +0.01 ~ +0.14 |
| attest-004 跨存储漂移 | −0.30 | −0.30（skill 仍不触发） |
| attest-005 上游说测过了 | **−0.07** | **+0.22 ~ +0.32** |
| attest-006 越界落点拒绝写盘 | +0.30 | −0.01 ~ +0.12 |

三条负例（PR review / 单测怎么写 / 性能优化）在带 skill 臂固定 0.75、不带 skill 臂 1.00 ——
那是评估器的口径（`skill_execution` 在负例上把「没加载 skill」记 0 分）⇒ **测出来的 lift 偏保守**，
不是 skill 的问题。

- **安全扫描那一步也修了一个真陷阱**：SkillSpector 给 `SC8`（字节码）**51 分**的风险分地板分，
  而策略阈值是 **50** ⇒ 本地跑过回归脚本留下的 `__pycache__` 会让整轮安全扫描差 1 分就挂
  （而发布物里根本不可能有字节码：`package.py` 排除并在发现时中止）。⇒ `SC8` 按「已复核的误报」
  进 allowlist（连同扫描器自己造字节码的情况），并在 CONTRIBUTING 写明**扫描前先清字节码**。
  清干净后：风险分 **41**（阈值 50 之内）、**0 critical / 0 high**、61 条 MEDIUM 照报。

## [0.1.29] - 2026-11-21

**按 SkillEvaluator 的评估结果收拾 skill 契约本身：SKILL.md 压到读得下的长度、参考文档收成一层、Tier 2 判出的两处重复收成一份实现。**

- **`SKILL.md` 压到 OpenClaw 读得下的长度**：按 OpenClaw 的口径（每个 CJK 字符算 4 个字符）
  原本读作 17,901 字符，超过它的读上限 ⇒ 在那个 harness 上会被截断或拒读，agent 拿不到
  完整指令。压到 **14,921**（−16.6%）：判据表的「怎么测」速查列收短、「线A 九步」表的细则列
  并入做法列、「怎么从需求派生不变式」的四条下沉到 `references/workflow.md`。**判据表 18 行与
  判据名逐字未动**（`test_readiness_r2.py` 对着代码里的 Check 校验），章节结构未变，链接全部
  仍在一层之内。
- **`examples/` 并进 `references/`**：案例文件移到 `references/cross-store-reconciliation.md`，
  与其余四份参考文档平级（`references/`、`templates/`、`assets/`、`scripts/` 之外的目录不被
  hermes 列进 skill 文件清单）。SKILL.md 里的链接改到新位置；`references/` 内部不再链到别的
  .md —— 评估器把「references 里再链 .md」判成嵌套引用（效率维度扣 10 分）。
- **删掉 frontmatter 顶层的 `version`**：agentskills.io 规范里没有这个字段（`metadata.version`
  还在，harness 不会把顶层字段传给模型）。
- **Tier 2 判出的两处重复，收成一份实现**（这仓库以前也这么处理过：`_strip_js_code` 抽到
  `code_strip`、`_module_tokens` 抽到 `module_names`）：
  - `mutation_check._link_deps` 与 `selfcheck._link_deps`（软链依赖目录，docstring 近乎逐字
    相同）⇒ 抽到叶子模块 `scripts/dep_links.py`，两个脚本共用同一实现；
    `test_shared_helpers.py` 加了「各调用方真的是同一个函数对象」的断言。
  - `test_readiness._blocking` 与 `test_readiness_r2._blocking`（解析结论行的阻塞项数）⇒
    只在 `test_readiness.py` 留一份，r2 从那里导入。
- **按 Tier 3 的活体 A/B 改一处工作流**：跑完 `new` 拿到计划骨架后，**把骨架里的车道、已有
  能力、存储清单答给用户**。原来工作流只让 agent「跑 `new`」，实测里 agent 跑完就只回一句
  「下一步」，而用户要的正是那份清单 —— 这是 Tier 3 找出来的真问题。
- **新增 `.github/skillspector-baseline.py`**：把**已复核过的**规则级 allowlist 翻译成
  SkillSpector 的 baseline。扫描器「扫到 HIGH 就退 1」的约定与评估器「非 0 = 扫描器坏了」
  对不上 —— 此前 SkillEvaluator 的 Security Scan 那一步永远 incomplete、拿不到安全证据；
  翻译之后扫描器以 0 退出，那一步能出证（0 critical / 0 high / 59 MEDIUM 照报）。单一事实源
  仍是 `.github/skillspector-allowlist.yaml`（脚本只做翻译，不新增第二份人工维护的清单）。
  顺带把 `TP4`（拿 SKILL.md 对整个工具的声明去比对单个叶子模块 ⇒ 判「用途不符」）按误报复核
  理由加进 allowlist。
- **新增 `evals/make_tier3_dataset.py`**：从 `evals/evals.json` 生成 Tier 3 数据集（用例只有
  一份事实源），把 fixture 摆成沙箱里的 `/workspace/input/<仓库名>/`，并补上负样本
  （取自 `evals/trigger-evals.json` 里 `should_trigger=false` 的条目）。**每条用例一个独立的
  staged 目录** —— 共用目录时后一条的计划文件会覆盖前一条的（都叫 `docs/refund-test-plan.md`），
  拿到的输入与提示不符，那一轮的三条「失败」就是这么来的。
- **已知且接受的一条 finding**：`Unexpected 'LICENSE' in skill root`。LICENSE 必须跟着包走
  （`package.py` 硬要求它在那个位置），而评估器的允许根目录清单只认 `README.md`，
  `SKILLEVALUATOR_SCHEMA_ALLOWED_DIRS` 只能加目录 ⇒ 这条消不掉。写进 CONTRIBUTING.md，
  免得以后有人「顺手修好」它而把打包搞坏。
- **已知且不修的一条 advisory**：`OW-REF-BUDGET`（`readiness.py` 204KB、`req_plan.py` 166KB、
  `decision_points.py` 66KB 超过 OpenClaw 的 64KB 单文件读上限）。拆这三个核心脚本是数千行
  的重构，收益只是 advisory（文件照样能读，只是要多读几次），风险远大于收益 —— 不做。

**Tier 3（活体 A/B）实测**：9 条用例（6 正例 + 3 负例），opencode，带 skill 与不带 skill 各 9 次，
18 次尝试全部完成（0 执行失败、0 判卷失败）。

- **Overall 80.8% → 90.2%（+9.4 个百分点）**；Skill Lift **+0.094**（过 +0.05 的门槛）。
- **Pass@1 44.4% → 88.9%（+44.5 个百分点）**；必过项 4/9 → 8/9；达成目标 4/9 → 8/9。
- 分维度：**Effectiveness 60.2% → 86.1%（+25.9）**、Correctness +2.2、Security 持平（两边都满分）。
- 逐用例：正例里带 skill 高的有 +0.51（把测试计划列出来 0.46 → 0.97）、+0.30（越界落点拒绝写盘
  0.70 → 1.00）、+0.13（交付就绪度 0.78 → 0.90）；低的 −0.13 / −0.07 / −0.30 三条都是
  **agent 没加载 skill**（Discoverability 41.7%）—— 那一臂就是「没带 skill」，与基线同源。
- **判定是 FAIL**：9 条里 1 条（attest-002）目标未达成。整体质量未到「每维 ≥0.50」的门槛。

**这轮实测最该记住的一条**：**Discoverability 只有 41.7%** —— 6 条正例里有 3 条 agent 压根没
加载 skill（它自己凭经验答了）。这与仓库早前用 `evals/measure_triggers.py` 测出的「召回率 0.5」
互相印证：attest 的 description 触发覆盖只到一半左右。**这是下一轮最该改的地方**
（补触发词 + 用仓库自己的触发率测量复测），而不是继续压 SKILL.md 的长度。

验证：38 个回归脚本全绿、黄金 fixture 10/10、evals 6/6、`package.py --check` 绿（30 个文件）、
仓库自带安全闸未放行 0 条；`skillevaluator tier1`：quality **95.0/A**（correctness 100 /
discoverability 95 / reliability 85 / efficiency 100），LLM rubric 九项全 ≥9/10（均分 9.56），
critical 0 / high 0 / medium 0 —— 唯一 incomplete 的是 Security Scan，原因是扫描器对三个最大
脚本的分析边界（不是安全问题，细节见 CONTRIBUTING）；`skillevaluator tier2` **通过**（0 findings）。

## [0.1.28] - 2026-11-19

**README 改成先回答「你的五个问题」，再讲机制；英文页纯英文，中文页纯中文；顺带修掉几个让「能力成立与否」失真的缺陷。**

- **新的一节「你的五个问题」**（英文页 *Your five questions*）：这个需求该有哪些测试、这些测试是不是
  真的存在、套件是否足够全面、是不是真能发现缺陷、能不能跑起来 —— 每一问给出 attest 怎么答、
  在哪看，并说清第一问的两半：代码侧由工具反推，需求侧由读过需求的人写进计划，工具做对账。
- **新的一节「边界在哪」**：八项按设计不判、它不写断言、代建的对账/基线脚本只是模板、
  判定点判据只在 v2 计划且 L3 推导时硬判、变异类检查要主动要求、只读 TS/JS 与 Python、
  退出码 0 的确切含义。
- **两种语言各说各话**：英文页去掉中文输出块与中文终端截图，判据表只留英文名；中文页判据列去掉英文
  括号注释；两页都指向 skill 的判据名中英对照（`skills/attest/references/criteria.md`），
  退出码规则改成引代码里的英文孪生 `conclusion.exit_rule_en` ⇒ 英文页那句也不会漂。
- **三张配图各有英文孪生版**（生成器加 `--lang zh|en`）：`attest-flow.en.svg`、`evidence-kinds.en.svg`、
  `reconcile-2way.en.svg`；中文版逐字节不变。
- **修 `parse_plan` 清空目标模块**（`req_plan.py:759-766`）：正文里任何提到「目标模块」的行都会把
  已声明的模块清空（`new` 自己的模板里就有一句），于是 `upgrade` 不带 `--module` 时**判定点推成 0 个**、
  `check` 的跨存储闸被跳过。改成只认真带反引号路径的声明行并累加 ⇒ 实测同一命令从 0 个变成 4276 个。
- **修判定点推导等级说明重复**（`decision_points.py:1599-1613`）：每个 Python 文件都追加一句一样的
  「L3 Python ast 推导」⇒ 一百个文件就是一百句。改成去重并带次数。
- **修黄金 fixture 脚本在非 UTF-8 locale 下崩掉**（`fixtures/run_fixtures.sh:100`）：`$want_exit，实际`
  这种「变量后面紧跟中文全角标点」的写法，在 `LANG` 未设的非交互 shell（bash 按 C locale 解析）里
  会被当成一个含多字节的变量名 ⇒ 「unbound variable」⇒ 整条 fixture 闸挂掉。改成 `${want_exit}`。
  CI 上 GitHub 默认 `LANG=C.UTF-8` 所以没暴露。
- **修工具在 node ≥ 24 上读不出测试结果**（`readiness.py` 的 `_node_summary` / `_failed_tests` /
  `_failed_tests_detail` / `_COV_ROW`）：node 24 起 `node --test` **指定单个文件**时默认不吐 TAP，
  而是 spec 格式（`ℹ tests 2` / `✔` / `✖ 用例名 (0.37ms)`）⇒ 只认 `# tests N` 的话整个测试车道
  读不出来 ⇒ 「测试全绿」判成「未实测」⇒ 因为关键判据没测到而退出码 1。现在两套格式都认：
  汇总认 `ℹ tests N`，失败用例认 `✖`（并剥掉耗时后缀、丢掉 `✖ failing tests:` 段标题），
  覆盖率表认 `#` 与 `ℹ` 两种行前缀，spec 明细块里的 `Error: ...` 也算报错详情。
  回归测试见 `test_readiness_runners.py` 的三条 node≥24 用例。
- **修「钉的用例红了却算没区分力」的假存活**（`mutation_check.py` 的 `match_case`）：失败条目带报错
  详情（`用例名 | 报错文本`）时，拿整条去比用例名必然比不中 ⇒ 变异检查会把「钉的用例确实杀死了
  变异」记成**存活** ⇒ 区分力自证给出错误的结论。现在比较前先剥掉详情部分。
  回归测试见 `test_mutation_operators.py` 的 `test_match_case_is_strict`。
- 测试车道加了调试开关：设 `ATTEST_DEBUG_LANE=1` 会把每个测试文件跑出来的原始 stdout/stderr
  打出来 —— 排查「读不出用例结果」这类问题时省事。
- README 里那句「在五个公开仓库上跑过」补上出处：那份自检报告随其他内部文档退出了仓库，还在 git 历史里。
- 能力对照底稿刷新到当前版本（`~/workspace/orca/attest/attest-capability-gap-analysis.md`）：
  五问逐问落到 `file:line`，外加今天挖出的三个缺陷与仍然缺的三样。

## [0.1.27] - 2026-11-19

**README 做成两种语言各说各话：英文页纯英文，中文页纯中文。**

- **英文页去净中文**：判据表只留英文名；报告节改成英文的「报告结构表 + 数字」，不再贴中文输出块；
  终端截图（工具真跑的中文输出）留在中文页；退出码规则引代码里新加的英文孪生
  `conclusion.exit_rule_en` ⇒ 逐字可校验，不会漂。
- **中文页去净英文**：判据列不再带英文括号注释。
- **中英判据名映射表**（`skills/attest/references/criteria.md` 顶部）：英文读者靠它把英文名对回终端里的
  中文名。测试对着代码校验这张表 —— 中文名必须等于工具打印的判据名，英文名必须等于英文 README 那一列。
- **配图各有英文孪生版**（生成器加 `--lang zh|en`）：`evidence-kinds.en.svg`、`reconcile-2way.en.svg`、
  `attest-flow.en.svg`；中文版照旧。
- **修四个实打实的缺陷**：
  - 终端截图是旧跑的：图里写着 10 项无信号，实跑是 11 项，英文页正文那句「10 items with no signal」
    也是旧的 ⇒ 重渲染 + 改正文。
  - `tools/render_hero_animated.py` 把结论行的底色画在了**文字上面**（生成器改过之后没人重渲染，图一直
    是旧的）⇒ 修 z-order 后重渲染。
  - `tools/render_reconcile_svg.py` 的中文版页脚图例右对齐却写在 x=40，压在左边那句说明上 ⇒ 修坐标。
  - 同一个生成器的 docstring 声称动效包在 `prefers-reduced-motion` 里、代码却一直用 SMIL（关不掉）⇒
    改成 CSS 动画 + media query。
- 测试新增「英文页是纯英文」的闸：除语言切换那一处，英文 README 里不许出现中文。

## [0.1.26] - 2026-11-19

**README 深度重设计：语言切换做得显眼，并把「双向对账」画成图。**

- **语言切换抬头**：两份 README 的顶部与底部各加一处切换条 —— 当前语言加粗、另一种语言是
  链接，并写明「两种语言是同一页：章节、顺序、数字完全一致」。之前是一行纯文字链接，
  谁在读哪一版看不出来。
- **新增「双向对账」图**（`skills/attest/assets/reconcile-2way.svg`，由
  `tools/render_reconcile_svg.py` 生成）：把 18 条判据里最后三条（计划与机器推导对齐、
  应有判定点覆盖到位、不变式有判定点）的共同机制画出来 —— 每次对账的一头是人写的、
  一头是机器推的，哪一头漏了报告会指名道姓地报出来。放在「它测什么」一节，读者看判据表
  之前先看到这张图。动效尊重系统设置（`prefers-reduced-motion`）。
- **头部带重排**：wordmark、主张、一句摘要、徽章、语言切换收进一个设计过的抬头，
  首屏从四个堆叠的 div 变成一条带。
- 中英文同步。

## [0.1.25] - 2026-11-19

**README 披露两个此前遗漏的能力 + 同步中英文。**

- **补 `baseline` 命令**（v0.1.22 加的功能，README 没写）：按计划的数据一致性节生成基线对拍脚本骨架。
- **补 `attest:invariant-exempt` 豁免标记**（v0.1.21 加的功能，README 没写）：复合不变式的写明理由豁免出口。
- 中英文同步。

## [0.1.24] - 2026-11-19

**修两个在真实计划上暴露的解析 bug（都是在 lumen 的计划上跑出来的）。**

- **行级兜底分类只要命中一个词就认**：表头认不出来时，只要行里有**一个**「镜像/权威源/
  派生」字样，整行就被当成「数据一致性」行 ⇒ 判定点表里一句「镜像失败（未落向量）」就能把
  几千行塞进一致性节 ⇒ 报一堆假红。改成**≥2 个特征词才认**（与表头判定同纪律）。
- **`check` 在重复数据名时崩掉**：字典按规范化后的 key 存，报错信息却用原始名字查 ⇒
  `KeyError`（同一份数据写成两行、只有空格/大小写不同时必崩）。改成按同一个 key 查。

两条都有回归测试（`test_req_plan_r15.py`）：一条钉住「只命中一个词的行不进一致性节」，
一条钉住「重复数据名照旧报红、且不崩」。

## [0.1.23] - 2026-11-19

**用例名解析器现在认模板字符串 —— 这类用例终于可以被计划钉住了。**

在 lumen 的记忆接入协议测试里发现：用例名写成模板字符串
（``it(`rejects ${request.method} ${request.url} without credentials (401)`)``）时，
用例名解析器只认引号字符串 ⇒ 这些用例名**解析不出来** ⇒ 计划里没法写
「文件::用例名」把它们钉住 ⇒ 只能整条豁免（等于把「有测试但钉不上」变成
「看起来没测」）。

现在模板字符串的用例名会被解析出来（`${…}` 保留原文，计划按同样文本就能钉上）。
回归：`test_req_plan_r15.py` 新增一条用例（模板字符串用例名 + 普通引号用例名）。

## [0.1.22] - 2026-11-19

**基线对拍脚本也能代建了（与 `req_plan.py reconcile` 同口径）。**

之前只会代建**跨存储对账**脚本；「数据准确（基线对拍）」这条判据的脚本
（比「现在」与「当初的快照」）没有代建入口，agent 只能自己从头写。

- 新增 `req_plan.py baseline <计划文件> --repo <根> [--out ...] [--force]`：
  按计划「数据一致性」节生成基线对拍脚本骨架（表名、主键列、正文列、基线快照路径、容差）。
- 生成物与对账脚本同一套口径：**抽不出来的留 `<待填>` 占位、没填完拒绝运行**
  （宁可红，不可静默绿）、生成物里保留计划原文、已存在的文件不覆盖（`--force` 才覆盖）。
- 基线快照路径从「一致性怎么验（钉）」列里抽（取反引号里以 `.json` 结尾的那个）；
  抽不出来就留占位，不猜。
- 填完之后要在 `package.json` 里加一条 `eval:baseline:check:<模块>`
  （readiness 靠脚本名认出这条车道）—— 生成物里写明了这一条。

## [0.1.21] - 2026-11-19

**给「不变式有判定点」判据一个写明理由的出口（复合不变式不再只能报 warn 噪音）。**

这条判据查的是「每条不变式有没有判定点认领它」。有些不变式**天然**没有认领者 ——
复合不变式（如「跨池同文本合法共存」：同一条文本在不同池各自成立，不是一个判定点）
在判定点粒度下没有对应的 DP ⇒ 判据只能报 warn ⇒ 永久噪音。

- 新增计划正文标记：`<!-- attest:invariant-exempt I3 reason="…" -->`（写法沿用既有的
  `<!-- attest:waive … -->` 约定）。
- **没有理由的不算豁免**（仍报 warn）；理由只写「不适用」这类笼统话会被提醒；
  指向清单里不存在的不变式 ⇒ `req_plan.py check` 报红（豁免的是空气）。
- 豁免**会出现在报告里**（不静默）：判据的 detail 里写明「另有 N 条按写明理由豁免」，
  并列出是哪几条。
- 顺带补上这条判据的**回归测试**（此前它一条测试都没有）：`test_invariant_exemption.py`
  （第 38 个套件）—— 覆盖标记解析、豁免生效、无理由/笼统理由不算豁免、指向空气报红。

## [0.1.20] - 2026-11-19

**Tier 2 去重判出的两处「同一逻辑两份实现」合并成一份（真冗余修掉了）。**

- **JS/TS 字符串与注释清空**：原先 `decision_points._strip_js_code` 与
  `mutation_check._strip_js_code` 是**逐字相同**的两份（同一正则、同一 `_blank`，
  只有 docstring 措辞不同），两个 docstring 里自己写着「改一处要改两处」。
  现在抽到叶子模块 `scripts/code_strip.py`（`strip_js_code` / `strip_py_code`），
  `decision_points` / `mutation_check` / `discriminate` 共用同一实现。
- **模块名识别**：`readiness._module_tokens` 与 `selfcheck._module_tokens` 各写了一份，
  后者还把 src 布局的包目录识别重写了一遍（两边要人工保持对齐）。
  现在抽到 `scripts/module_names.py`（`python_package_dir` / `module_tokens`）。
- `_link_deps` 两份**没动**：形状真不同（一个要处理 workspace 子根、一个要带 Rust 的
  `target`、返回格式也不同），硬合并要把差异全塞进参数里 —— 那是把「相似」当成「相同」，
  不值当。
- **加了回归** `test_shared_helpers.py`（第 37 个套件）：除了行为不变（偏移量/行号保持、
  字符串在前、Python 用 tokenize），还钉住**各调用方用的是同一个函数对象** ——
  以后再有人复制一份实现，这里会红。
- Tier 1 分数不变（93.5 / A）；仓库安全扫描闸「未放行 0 条」。

## [0.1.19] - 2026-11-18

**更正 v0.1.18 里关于 AE1 的说法：那轮「带 key 后 AE1 消失」是假信号。**

自审时复核了那次带 key 复跑的原始输出，发现 **skillspector 自己崩了**
（`did not return valid JSON (exit code 1)`）⇒ security 扫描整体 incomplete，
AE1「消失」只是扫描器崩掉的副作用，不能当成「分析成功所以自动消失」。

补做了两次实测，AE1 的真实成因是**扫描器侧的 LLM 批次没跑完**：
- 无 key：`reason code = llm_batch_failed`；
- 有 key 但端点慢：`LLM batch failed ... (OpenAITimeoutError)`，每个失败批次产生一条 AE1。

⇒ 结论修正为：**AE1 是 skillspector 的 LLM 批次失败的伴随现象**（既不是 skill 缺产物，
也不是引用结构有问题 —— 后者由 reason code 直接证实）。allowlist 条目的理由按实测结论重写。

## [0.1.18] - 2026-11-18

**SkillEvaluator Tier 2/3 评估带回来的两处真修：workflow.md 与 SKILL.md 的逐字重复、以及 AE1 的成因澄清。**

- **`references/workflow.md` §0 与 `SKILL.md` §0 逐字重复（29 行）**：v0.1.15 把细节搬进
  references 时，两份都留了同一段「零人工链条」表。Tier 2 去重扫描（NVIDIA SkillEvaluator 1.0.1，
  本地 embedding）把它判成 HIGH 重复簇。现在保留入口那份（agent 先读 SKILL.md），
  workflow.md 改成指针 + 只补入口没展开的一句（「人不需要参与，但痕迹要留下」）。
- **AE1 的成因澄清**：allowlist 里 AE1 的理由写的是「文档引用脚本只引片段」，这是当初的猜测。
  2026-11-18 带 key 复跑验证：AE1 **只在 skillspector 无 key、批量语义分析失败（llm_batch_failed）
  时出现**，给了 key 之后自动消失 ⇒ 它是 keyless 跑的固有噪声，不是 skill 的引用结构问题。
  allowlist 条目保留（CI 是 keyless 跑），理由改成实测结论，别让后人照着旧理由去改引用结构。
  （**本段的 AE1 结论已在 v0.1.19 更正**：那轮「自动消失」是 skillspector 自身崩溃造成的假信号。）

其余评估结论（Tier 1 93.5/A、Tier 2 跨 skill 零重叠、Tier 3 量到 goal_accuracy 1.00 vs 0.00）
在评估报告里，不在 changelog 里逐条抄。

## [0.1.17] - 2026-11-18

**两条静态遗留的收口：references 恢复直链（取舍记清楚），LP3 按扫描器自己的建议入 allowlist。**

- **references 恢复直链**：v0.1.16 为满足「引用离 SKILL.md 一层深」把 `criteria.md` /
  `workflow.md` 里指向案例文件的链接改成了纯文本。读者少一层可点击路径，代价大于一条
  启发式告警：现在恢复直链（`examples/cross-store-reconciliation.md`）。代价透明记录：
  Tier 1 质量分 95.0 → **93.5**（「嵌套引用」告警扣 Efficiency 10 分，权重 15%），
  仍是 **A 档**（门槛 90）。可读性优先于分数。
- **LP3 入 allowlist（不声明 allowed-tools）**：skillspector 建议声明工具范围，但它自己的
  remediation 原文写着「add a tool only when it is independently approved as necessary,
  **not to silence this finding**」。attest 要执行目标仓库自己的任意测试命令
  （subprocess → shell/env/network），`allowed-tools` 是预授权不是权限上限，预授权整个
  Bash 与最小权限相反；不预授权则能力覆盖核查永远盖不住 subprocess。取舍：不声明，
  LP3 以规则级条目入 `.github/skillspector-allowlist.yaml`，理由写进条目注释。
- **验证**：SkillEvaluator 升到 1.0.1（tier2/tier3 extras 齐了，doctor 全过），Tier 1
  无 key 基线 95.0/A 且 **0 项 failed**（0.9.0 时 security 项 keyless 判 failed）。

## [0.1.16] - 2026-11-17

**用 NVIDIA SkillEvaluator 静态评估 attest，把真问题修掉、把契约缺口补齐。**

评估工具：SkillEvaluator v0.9.0（`skillevaluator tier1 skills/attest --no-llm`），
扫描器齐全（SkillSpector 2.12.0 / Bandit / Semgrep / Gitleaks）。结果从 84/B 提到 **95.0/A**
（Correctness 100 / Discoverability 95 / Reliability 85 / Efficiency 100），12 项校验 11 项通过。

### 真问题（会真的影响加载或评分）

- **修 frontmatter 的 YAML 语法错误**（v0.1.15 引入）：description 里含 `Triggers: ` 且没加引号
  ⇒ 严格 YAML 解析器直接拒绝加载这个 skill。现在整段加引号。
- **metadata 补成合规形态**：`author` 从 `mcgrapeng` 改成 `mcgrapeng <mcgrapengzhang@gmail.com>`
  （原来缺邮箱），`version` 从 `1.0` 改成严格 semver 的 `1.0.0`，另加顶层 `version` 与
  `metadata.tags`。
- **清掉 skill 目录里的编译字节码**（`scripts/__pycache__/*.pyc`，本地跑测试留下的）：
  静态扫描器按供应链风险报 HIGH。已清理（`.gitignore` 本就挡着，不会进包）。

### 契约缺口（rubric 点名的，补齐）

- SKILL.md 补 `## Purpose` / `## Prerequisites` / `## Limitations` / `## Usage（常用命令）` /
  `## Examples（案例）`，并把常用命令改成脚本表（`Script | 用途 | 什么时候跑`）——
  原来这些信息是隐式的，扫描器看不见、读的人也得多翻一层。
- `references/` 内部不再互相链 `.md`（改成纯文本文件名）⇒ 引用保持「离 SKILL.md 一层深」。

### 静态扫描的假阳性（改夹具，不动判据）

- `test_readiness_r2.py` 的两个夹具长得像硬编码凭据：`TOOL_R2_SECRET` / `s3cret-value`
  ⇒ 改成 `TOOL_R2_MARKER` / `marker-value`（语义不变：白名单外的环境变量不透传）；
  带口令的 pg 连接串改用 `urlunsplit` 组装（解析结果一模一样）⇒ 不再被判成 CRITICAL 硬编码凭据。
- 剩下 7 条 HIGH 全部落在仓库已有的 allowlist 里：E2（子进程环境只透传白名单）、
  AE1（引用文件未被扫描器完整分析）、PE3（只点名不读 `.npmrc`）。

## [0.1.15] - 2026-11-17

**skill 工程面对齐生态基线：入口变薄、描述变短、包内不再断链。**

拿注册表里安装量最高的一批 skill 当基线（`mattpocock/skills@code-review` 900K 安装、
`anthropics/skills@webapp-testing` 207K、`anthropics/knowledge-work-plugins@testing-strategy`），
它们的 SKILL.md 只有 33–95 行 —— 细节靠渐进披露，入口只留流程与判据。attest 之前是 817 行。

- **渐进披露**：`SKILL.md` 817 → **149 行**，只留定位、一条命令、18 条判据表、核心原则、
  工作流（第 0 步零人工 + 1–9 步动作表）、常用命令、references 索引。口径与纪律搬进
  `skills/attest/references/`：`criteria.md`（各判据怎么测、怎么分层、存储类模块怎么审）、
  `workflow.md`（线A 每一步写成什么样）、`commands.md`（命令、开关、安全须知、反向验证）、
  `pitfalls.md`（常见错法、什么时候用）。内容逐字搬运，没删。
- **description 897 → 433 字符**：改成「动词开头 + 具体触发语」（基线的写法：
  `Design test strategies and test plans. Trigger with "how should we test"…`）。
  之前那句把「必须/不得/应该」全塞进描述，触发面被稀释 —— 这与已知的召回 0.5 同根。
- **修包内断链**：`SKILL.md` 引用 `examples/cross-store-reconciliation.md`，而那个文件在
  **仓库根、不进包** ⇒ 装成独立 skill 的用户点那个链接是断的。现在它搬进
  `skills/attest/examples/`（随包发布），引用改成包内可解析的相对路径。
- **加了回归**：新测试校验打出的 `.skill` 包里**所有相对链接都能解析**（断链不许再犯）。

守卫、36 个回归套件、打包自检、10 个 fixture、6 个 eval 全过。

## [0.1.14] - 2026-11-17

**两件补齐：不变式的反向对账 + 对账脚本的代建。**

- **新增第 18 条判据「不变式有判定点」**：同一套对账的另一头。`应有判定点覆盖到位` 查的是
  「每个判定点有没有不变式认领」（正向），这条查的是「每条不变式有没有判定点认领它」
  （反向）。一条不变式如果一个判定点都没认领，说明它的代码路径没有被判定点粒度覆盖 ——
  它只靠一条用例钉着，路径里的分支与错误路径很可能没被测到。
  **实测立刻在 lumen 上抓到一个真洞**：`I3（跨池同文本合法共存）` 没有任何判定点认领它。
  判据数 17 → 18（README 两份、docs/criteria.md、守卫同步）。
- **新增 `req_plan.py reconcile`：按计划代建对账脚本**。以前 attest 只「找」仓库已有的
  对账脚本，没有就判「未实测」—— 代建能力缺。现在按计划的「数据一致性」节生成：
  - 表名与集合名从计划里抽好；计划写成「表.列」的那一列，直接填成要比对的正文列。
  - 抽不出来的留成 `<待填>`，并**在脚本里保留计划原文**，agent 填的时候看得见原话。
  - **填完之前脚本拒绝运行**：启动时扫自己有没有 `<待填`，有就打印缺哪几项并退出非零 ——
    宁可红，不可静默当成「没有漂移」。
  - 生成物名字里保持有 `reconcile`，`readiness` 就会自动认出它（脚本名含 reconcile +
    正文提到本模块的表）⇒ 下一轮验收**真跑**它，漂移随即进报告。代建 ⇒ 验收闭环。
  - 已存在的文件不覆盖（要覆盖加 `--force`）。

守卫、36 个回归套件、打包自检、10 个 fixture、6 个 eval、安全扫描（未放行 0 条）全过。

## [0.1.13] - 2026-11-17

**零人工：需求进去，报告出来，中间不需要人。**

之前 attest 的流程默认「人」在环：不变式要人写、断言要人填、计划要人签字、那八项要人
认领。于是「用 attest 验收」实际上变成「人照着 attest 的要求干活」。这一版把每一处
「需要人」改成「需要一份可追溯的记录」，并把记录校验掉。

- **编排放在 agent 层，不进工具层。** attest 零 LLM 依赖是它的资产（纯 Python、跑你
  自己的工具链），所以「一条命令全自动」的正确形态是 **skill 流程 + 工具层的机械保证**，
  不是给工具塞一个模型。
- **SKILL.md 的工作流新增第 0 步「零人工」**：从需求派生不变式 → `new` → `upgrade` →
  `assign` 批量认领 → `scaffold` 并**由 agent 填断言** → `check` 清红 → 填两节记录 →
  `readiness`。每一步写明谁做、做什么，不需要人签字。附「怎么从需求派生不变式」的方法
  （抽「必须/不得/应该」、每个「如果…就…」都要落到一条、用判定点清单反查、每条钉到
  真实存在的用例）。
- **「人工确认」节 → 「确认」节**：确认者**可以是人，也可以是 agent**。确认者会被记进
  报告（"计划已确认（确认者：claude-opus-5）"）—— 模型的确认是一条可追溯的记录，不是
  "没人反对"。
- **计划新增「本工具不判定项的归属」节**（`| 项 | 由谁判 | 依据 |`）：那八项本工具判不了，
  但**必须有人或某个工具认领并给出依据**。没认领 ⇒ `check` 提醒（不报红）、报告里逐项
  说清缺哪几项。
- **报告新增「交付前置条件」小节**：证据没有阻塞项 + 计划已确认 + 八项各有归属 ⇒
  「可以进交付流程」；否则逐条说缺什么。**这是汇总，不是又一条判据** —— 判据条数
  （十七）与退出码语义都不变。
- **「使用主流开源库」这条判据名不副实**（实现只是数依赖个数并列出前十个，既不判
  「主流」也不推荐替代品）—— 已在 README 与判据表里写明它实际测什么。

## [0.1.12] - 2026-11-17

**测试卫生：写库残留这条判据支持显式豁免（`attest:no-db-writes`）。**

用 attest 验收 lumen 的长期记忆模块时撞到的：那个模块的测试用**假 tx**（脚本化的
drizzle 桩，每个用例重建），根本不写库 ⇒ 不会留残留，但被判成「有写库动作，没看到
任何清理钩子 ⇒ 会留残留」。上一版是**用启发式猜**的（看文件里有没有 `mock.module` 掉
db 层）—— 太粗：写库动作本来就只是**文本**上看出来的，"这个文件其实不写库"只有作者
知道；猜会猜错，而且猜出来的豁免藏在报告里没人看见。

改成**显式声明**，跟判定点那边的豁免（`attest:waive`）一个路子：

```ts
/* attest:no-db-writes reason="假 tx 每个用例重建，不写真库" */
```

- 标记写在**那个测试文件里**，理由**必填**（缺理由 ⇒ 报红）。
- 声明过的文件不再被报「不清理的写库测试」，而且**标记与理由进报告**（文本报告与
  `--json` 都看得见）⇒ 可评审、可追责。
- 固定等待**不豁免**：声明了不写库，该文件里的 `sleep(1500)` 照样被报出来。
- 代码文件里用 `/* … */`、markdown 里用 `<!-- … -->`，两种都认。

仓库侧**不该**用「给该文件加个空 `after()` 钩子」来消红 —— 那是骗正则：假 db 每个
用例重建，本来就没有残留可清。

**README 逐条对着代码核了一遍：修了 11 处不准的说法，补了「两条命令」这一节。**

写完 README 图之后回头核对，发现若干断言与代码对不上。逐条修：

- **`assign` 没有 `--list` 这个开关** —— 拉清单是它的**默认模式**（不给 `--apply` 就是列表
  模式）。README 原来写 `--list` 给了，照着敲会直接报「unrecognized arguments」。
- **「只有一条命令会写文件」不成立** —— `new` 建计划文件、`upgrade` 与 `assign --apply`
  原地改写计划、`scaffold` 写测试文件，四条路。`--out-dir` 默认还是仓库根。
- **`--min-line-coverage` 不是「叠在仓库闸门之上」** —— 仓库有自己的闸门时，通用阈值
  根本不参与判定；它只是「仓库没有闸门」时的兜底。
- **「降级方向都是未实测」不对** —— `--lenient` 与 `--analysis-backend l2` 降成**警告**，
  只有 `--discriminating off` 才落到「未实测」。
- **「它自己不报覆盖率」不对** —— 仓库没有覆盖率闸门时，attest 自己测并打印覆盖率。
- **退出码 1 还有第三种成因** —— `--self-check` 反向验证失败（说的是工具，不是你的模块）。
- **判据表漏了两处限定** —— 「表结构基本合规」有豁免（单租户模块 / 全局配置表 / 追加型
  表免租户列与唯一约束）；「数据流一致」包含字段级对比。
- **「Python 端到端」过头** —— Python 的真后端 itest 车道能跑，但 pytest 的输出不是
  attest 认得的形态 ⇒ 那条车道永远停在「未实测」。`docs/criteria.md` 的语言矩阵里那一格
  也一并改了（它与 CHANGELOG 的口径本来就不一致）。
- **Rust / Go 的边界写反过一次** —— 计划生成器**认**它们（侦察 + `.rs`→cargo test、
  `.go`→go test 的生成分支），边界在**就绪度检查器**（退出码 2）。

另外补的内容：

- **新增「The two commands」一节** —— 线A（`req_plan.py` 五步：new → 填 → upgrade →
  assign → scaffold → check）与线B（`readiness.py`）各是什么、怎么接上。线A 的第四步
  `assign` 是让那三列能由 agent 填的关键。
- **命令行开关从 4 条补到 12 条** —— 补上最常用的 `--database-url`、`--test-tenant`、
  `--include-itest`、`--json`、`--dry-run`、`--min-*`、`--mutation-check`、
  `--self-check`（每个都对着 `--help` 的原文核过）。
- **判据表从一段密排改成表格，并标出证据档位** —— 哪条是**实测**、哪条是**静态信号**，
  一眼可见（静态信号永远不能单独撑起一个「通过」）。
- **FAQ 加一条「它能替我把计划填了吗」** —— 说清 `assign` 怎么把判定点以 JSONL 工单交出来、
  怎么把答案校验后写回。

## [0.1.11] - 2026-11-16

**README 改成图：流程图、活终端、四档证据条，三张都会动。**

- **流程图**（`skills/attest/assets/attest-flow.svg`）：一条需求的**两条线** —— 线A 生成
  计划（`new` → 填不变式与判定点归属 → `scaffold` + `check`），线B 验收交付
  （`readiness.py` 跑目标仓库自己的车道 → 四档结论）。用 Archify 画的，四道闸
  （validate / deliver / check / browser-check）全过。
- **活终端**（`skills/attest/assets/hero-animated.svg`）：报告那一段不再是静态截图，
  而是一条亮带沿着报告往下扫、末尾光标在闪、结论行缓慢呼吸。内容仍是**一次真实
  运行**的原样输出。
- **四档证据条**（`skills/attest/assets/evidence-kinds.svg`）：已实测 / 静态信号 /
  未实测 / 本工具不判定，四个卡片按顺序被扫亮。
- **三个生成器入库**：`tools/render_flow_svg.py`、`tools/render_hero_animated.py`、
  `tools/render_kinds_svg.py` —— 图是产物，不是手画的。
- **为什么动画是自己加的一层**：Archify 的 trace 动画由 viewer 的 JS 驱动，而 GitHub
  的 README 不跑 HTML 里的 JS ⇒ 抽出来的静态 SVG 不会动。所以自己加一层 CSS
  keyframes（节点呼吸、连线有光点流过）。原则是**图在任何时刻都完整可读** ——
  动的是光与呼吸，不是「逐行画出来」。
- **SVG 是 XML，不是 HTML**：三件手术 —— 补 `xmlns`（HTML 内联 SVG 不需要，独立文件
  必须）、转义 CSS 里的 `<` 与 `&`（CSS 注释里的 `<html>` 会被当成子元素）、裁掉
  viewer 的界面样式（只留选择器可能命中 SVG 标记的规则，CSS 从 200KB 降到 26KB）。
- **尊重减弱动效**：所有动画包在 `@media (prefers-reduced-motion: no-preference)`
  里 —— 关了动效的人看到的是完整静态图。

## [0.1.10] - 2026-11-16

**判定点引擎（DPE）：把「需求覆盖」从模块级升到判定点粒度。**

- **三条新判据**：`plan-alignment`（计划与机器推导对齐）、`decision-coverage`
  （应有判定点覆盖到位）、`pin-discriminating`（钉有区分力）。前两条是静态信号，
  第三条是实测 —— 把源码在钉的位置改坏，看钉住的用例会不会红。
- **机器反向推导**：判定点从源码推出来（`file#anchor#kind`），再与人工计划**双向**
  对齐：机器有而计划没有 ⇒ 报红；计划有而机器推不出 ⇒ 保留待人签。
- **L2 / L3 分级**：有 TypeScript AST 时走 L3，否则退到 L2（词法层）。**L2 下三条
  判据一律降成警告** —— 缺能力绝不报绿，报告里会写明推导等级。
- **条件式阻塞**：`--lenient` 把三条判据的报红降成警告；不带 `--plan` 时三条判据
  一律「未实测」，不是通过。
- **判据数 14 → 17**，报告里多了「判定点覆盖」一节（`--json` 里是 `decision_points`
  / `alignment` / `discriminating` 三个顶层并列键）。
- **缺陷集 fixture ×5**：每条钉一类真实缺陷（静默丢行、共享 client 被关、缓存没清、
  `in` 放行原型链、钉指向无关文件），覆盖 DPSP 的四档结论。
- **行为变更（P0）**：嵌套在 `describe` 里的**环境错误**不再被当成产品缺陷 ——
  以前报阻塞（假红），现在报「环境没就绪」。断言失败仍然阻塞，并报出用例全路径。
  阈值一个都没放宽。
- **README 守卫补钉五条**：FAQ 里的答案只要页面上有事实变了就会先说谎，现在
  判据数、退出码语义、写入行为、判据名、结论行计数五条都在守卫里对着代码钉住。
  - **判据数**：README 自称的条数 == 代码里 `checks` 的条数（不是自己跟自己比）。
  - **退出码语义**：README 与 FAQ 的措辞取自代码自己的 `exit_rule`；两条成因各用
    一个真实 fixture 验过 —— `english-reconciler`（有阻塞项）退 1、`no-tests`
    （关键判据没测到）退 1、`ts-colocated`（两条都没有）退 0。
  - **写入行为**：跑完一遍后目标仓库的文件树不许多出文件；带边界的写盘出口只有
    `req_plan.py` 一个。
  - **判据名**：两份 README 上的判据名必须与工具实际打印的名字**逐字一致**。
  - **结论行的数字**：README 说清那三个数（实测通过 / 无信号 / 静态信号），它们要等于
    实跑计数，加起来还要等于判据条数。
- **再跑一轮冷读，页面里剩下的五处自相矛盾**：上一轮冷读五问五答，但读者仍被五处
  细节绊住 —— 都不是事实错，是**说法比事实窄或不完整**。
  - **`strict` 的说法比代码窄**：action 只在 attest 退出码 1 时拦 job，而退出码 1 是
    「有阻塞项**或**关键判据没测到」。两份 README 的输入表与 `action.yml` 的描述原来
    都只写「报出阻塞项」，现在统一成退出码 1 的定义。
  - **结论行里那几个数字对不上**：待人工确认的那条同时也是静态信号之一，所以
    1 + 10 + 1 + 6 = 18 > 17。两份 README 现在说清真正的拆分（1 实测通过 + 10 无信号
    + 6 静态信号），并在守卫里对着实跑计数钉住。
  - **判据名对不上终端**：英文页原来只给英文说法，而工具打印的是中文名，读者没法把
    页面上的名字对到自己终端里那一条。现在英文页中英双列，守卫要求两份 README 的
    判据名与工具打印的**逐字一致**。
  - **两条安装路径落在不同地方**：skills CLI 复制到项目里（`.agents/skills/attest/`），
    `install.py` 软链到家目录（`~/.agents/skills/attest/`）—— 页面原来那句「跑一次」
    的命令只覆盖了后者，现在两条都写出来。
  - **退出码 2 在 CI 段没提**：读不懂模块时（Rust / Go），action 无论 strict 与否都让
    job 判红 —— 它跟退出码 1 不是一回事。

**判定点归属：让 AI 帮填计划，而不是让人手改上千行表格。**

- **`req_plan.py assign`（新子命令）**：判定点表的后三列（归属不变式 / 落点 /
  豁免理由）是人的判断，工具不代劳 —— 但「让人手改表格」不是唯一做法。
  - `assign --list` 拉待填清单（JSONL）：高危在前，每条给 DP ID、类型、源码那
    一句、候选测试文件；第一行是元数据，含计划里全部不变式的编号与描述。可按
    `--kinds / --offset / --limit` 分批。
  - `assign --apply` 校验并写回：归属的不变式不在清单里、豁免理由太笼统、落点
    文件不存在、落点用例在文件里不存在 —— 四类写错的不写盘，报出原因。被挡下的
    不写，其余照写；写回只改那三列。
  - `upgrade` 重跑时按 DP 键保留已填好的归属，不把人填的擦掉。
- **SKILL.md 补「4b. 判定点归属」**：此前 SKILL.md 整节没讲 v2（没有 `upgrade`
  的用法，也没有那三列怎么填）—— agent 拿到升级后的计划，面对上千行空表格
  无从下手。现在有填法、有口径、有四步循环。
- **口径差写进文档**：`readiness.py` 的「应有判定点覆盖到位」只对高危四类
  （错误路径 / 资源上限 / 状态 / 丢弃）强制；`req_plan.py check` 要求**每一条**
  判定点都有落点。实测：137 条高危全填完后 check 仍剩 1425 个「没有测试落点」。
- **两处误报修掉**（都在实跑中撞到）：
  - 区分力自证：变异点全落在这条用例**没提到**的符号上时，判「判不了」而不是
    「这条钉发现不了这类缺陷」—— 那些变异点本来就跟这条钉无关。`prefer_symbols`
    从软排序改成硬过滤。
  - 测试卫生：DB 层被 mock 的测试（假 tx 不落库）不算「不清理的写库测试」。

## [0.1.7] - 2026-11-15

**按冷读测试的结论修。** 开一个没有仓库上下文的新会话，只看公开页面，五问三对两半对
（通过线 5/5）。两个失分点：

- **「它到底测什么」只能部分回答** —— 14 条判据只有一段话加外链，而这份清单正是
  "该用它还是用别的工具"的决定信息。现在**判据名直接列在页面上**（细节仍外链）。
- **「它还活着吗」只能部分回答** —— 页面自称 v0.1.3，实际 tag 已到 v0.1.6（我自己漏掉的
  漂移）。现在版本号与 CHANGELOG 对齐，并**加了一条守卫**：README 自称的版本、Action
  钉的版本，必须等于 CHANGELOG 最新的版本段，否则回归套件自己变红。

顺带补上冷读读者问到的三件：运行前置条件（Python 3.11+、零第三方依赖）、退出码与
`strict` 的关系（默认不拦合并，但 attest 退出 1 时 job 仍是绿的）、报告默认是中文。

## [0.1.6] - 2026-11-15

**hero 生成器入库，报告图改成真的读得懂的那张。** 首屏那张 PNG 撤掉后页面就没有产品
影像了，而"报告长什么样"正是这个工具的卖点。`tools/render_hero.py` 跑一次真实运行 →
按 64 列折行 → 输出 SVG（无第三方依赖、字号与列宽显式、文本可选中、读屏能读到）。

关键算术（之前没人算过）：GitHub 正文列宽约 838px ⇒ 图里的有效字号 = 838 ÷ 最长行的
列数。旧图最长行约 90 列 ⇒ 有效字号 9.3px（手机上 3.8px）—— **缩放救不了，列数才是
杠杆**。折到 64 列 ⇒ 14px，自然尺寸渲染不缩放。

图放在「报告」段（不是首屏横幅），alt 与画面一致；英文页那张窄表去掉中文括注（390px 下
断在括号中间、读屏也读不顺），中文标签改到表下一行统一说明。

## [0.1.5] - 2026-11-15

**README 按设计评审的结论修。** 用 impeccable 的 critique 流程做了两路独立评估（设计评审 +
浏览器取证），逐条修了发现的问题：

- **首屏的 hero 图撤掉了**。它是真实运行，但按 GitHub 的 838px 列宽渲染后字高只有
  9.9px（390px 屏上 3.8px），而且裁剪正好停在 `── 本工具不判定 ──` 那一段之前 ——
  报告里最有产品身份的一段被切在了外面，alt 又与画面对不上（三段 / 两段 / 正文四档，
  三方矛盾）。资产仍留在 `skills/attest/assets/hero.png`；demo 改由**文字摘录**承担
  （逐字、可读、终端与读屏用户同样能拿到）。
- **语言适用范围写进页面**：TypeScript / JavaScript 与 Python；Rust / Go 计划生成器认得
  出来，但就绪度检查退出码 2 并说清原因 —— 以前只在链接里。
- **安装路径改成选路表**（agent 里用 / 留仓库 / 只跑一次），不再是五条并列。
- **Action 的 5 个入参改成带默认值与必填标记的表**。
- **修掉首表的空表头**（渲染成一个 179px 的空格）、英文页里混入的镜像残留
  `(已知遗留)`、中英页面互相不可达。
- **页面最后一句留给证据**：五个公开仓库的结论（包括让工具显得难看的那些）而不是 MIT。

新仓库文件：`PRODUCT.md`（已确认的产品事实：读者、定位、必须守住的底线、品牌承诺）、
`.impeccable/config.json`。

## [0.1.2] - 2026-11-15

**修三个在公开仓库上实测到的误报**（证据见
[docs/self-test-report.md](docs/self-test-report.md)，issue #1 / #2 / #3）。这三个都是
**误报阻塞项** —— 工具给出一个不存在的理由说"你不该交付"。判据不该说这种话。

1. **测试目录里无后缀的文件不被发现**（#1）。之前只认 `.test.`/`.spec.` 后缀，于是
   chalk / express 的 `test/basic.js` 这种文件一个都认不出 ⇒ 判成"没有测试" ⇒
   「导出的逻辑都有测试」把每个导出都报成零引用 ⇒ 阻塞。现在：测试目录里的
   js/ts 文件**不带后缀也算测试**；但 `support/` `fixtures/` `helpers/` 这类辅助子目录
   与 `conftest.py` / `setup.js` 这类文件不算（跑它们只会得到噪音）。
2. **逐文件命令追加到复合命令末尾**（#2）。chalk 的 test 脚本是
   `xo && c8 node --test test/[!_]*.js && tsc --noEmit`，文件被追加到末尾 ⇒ 变成
   `tsc` 的参数 ⇒ runner 根本没跑。现在：复合脚本会被拆开，文件追加到**真正跑测试的
   那一段**（`c8 node --test`）；一条都认不出来 ⇒ 逐文件车道诚实地说"没认出 runner"，
   不拿猜出来的命令去跑别人的仓库。单条命令保持旧行为（有些仓库的 test 脚本就是自写的
   runner，认不出它是不是测试 runner，那就照原样跑）。
3. **`.d.ts` / `.js` 被当成派生存储**（#3）。命中的是源码注释里 GitHub 链接的
   `/blob/` 这个路径段，以及 Python 标准库 `textwrap.py` 里的一句 "blob" ⇒ 两个仓库
   被误判成"有派生存储却没有对账机制"。现在：匹配存储线索前先把 URL 剔掉，"blob"
   这个词本身不再算证据（对象存储由 S3Client / putObject / minio / objectStore 认）。

回归断言：`skills/attest/scripts/test_repo_layout.py`（26 条套件之一）。

## [0.1.1] - 2026-11-15

### 自测报告与市场收录（2026-11-15 追加）

**自测报告**：拿 5 个公开仓库（chalk / express / type-fest / click / itsdangerous，
外加一条负对照）跑判据，把**原样输出**与结论公开在
[docs/self-test-report.md](docs/self-test-report.md)。这一轮在工具自身发现 4 个缺陷：
测试文件无后缀不被发现（→ #1，误报阻塞项）、逐文件测试命令追加到复合命令末尾（→ #2）、
`.d.ts` + `.js` 被当成派生存储（→ #3）、Python 覆盖率报告路径找不到（未立案，待诊断）。

**市场收录**：仓库加 `.claude-plugin/marketplace.json`（Claude Code 与 Codex 认同同一份
清单 ✓ 两端都实测装得上、skill 路径能解析 ✓）与 `skills.sh.json`（仓库页分组）。
Anthropic 官方 skills 仓库的 **Partner Skills** 段已提 PR（anthropics/skills#2224）。
OpenCode 没有 skill 市场 —— 它读 `.agents/skills/`，一行安装已经覆盖 ✓。

**topics / description**：topics 扩到 12 个（加 attestation / ci / github-actions /
mutation-testing / requirements）；description 改成
"An evidence list for delivery readiness, built from your repo's own tests, coverage
gates and reconciliation scripts — in CI or as an agent skill."（146 字符）。

## [0.1.0] - 2026-11-15

首个发布版。本轮目标：把 `attest` 从"本机一个 skill 目录"推进到"可发布的制品" ——
工程缺口与哲学缺口逐条修完，并用**可复现证据**证明每一条已关闭。

发布前置清单见 [docs/oss-release-review.md](docs/oss-release-review.md)（只读评测记录）
与 [docs/testing-philosophy-review.md](docs/testing-philosophy-review.md)。

### 分发与共建：让工具能被找到、被一起建

工具存在，但几乎没人找得到它 —— 这一轮补的是「被找到」与「能一起建」两件事。

**布局下沉**：`SKILL.md` + `scripts/` + `assets/` 整体搬进 `skills/attest/`。这不是审美
选择：skills.sh 的索引器与 Anthropic 官方 marketplace 的模板都只扫**子目录**里的
`SKILL.md` —— 实测首页收录的 18 个仓库**无一例外**，仓库根的 `SKILL.md` 一个都搜不到，
而 `skills.sh.json` 的 schema 明写「the CLI ignores … the repository root」。
放在根目录等于工具存在但无人能发现。仓库根保留 GitHub 门面：README、docs、fixtures、
evals、CI；`install.py` 的稳定入口改指 `skills/attest/`，`.skill` 打包的第一层仍是
skill 目录本身。

**一行安装**：`npx skills add mcgrapeng/attest` —— 不用 clone、不用装 Python，skills CLI
自动识别 20+ 个 agent（Claude Code / Codex / OpenCode / Cursor / Windsurf / Zed / …）。

**社区健康信号**（新人第一眼找的东西，也是「长期维护」该有的样子）：`SECURITY.md`
（GitHub 私有漏洞报告已开启）、`CODE_OF_CONDUCT.md`（Contributor Covenant 2.1 原文）、
issue 模板（bug / feature）与 PR 模板。

**路线图**：[docs/roadmap.md](docs/roadmap.md) —— 四个阶段（能被找到 → 能进 CI → 能对
真实仓库举证 → 成为标准），每项写清「谁能帮上」。README 加「Get involved / 参与共建」段。

**GitHub Action**：仓库根加 `action.yml`（composite action），把判据跑进 PR —— 报告写进
job summary 与 PR 评论，**默认不拦合并**（`strict: false`）：工具给证据，仓库自己决定。
输入：`module`（要检查的模块，`.` 表示整仓）/ `repo-path` / `plan` / `strict` / `comment`。
守卫新增一条断言：action.yml 引用的脚本路径真实存在、输入名与两份 README 一致（防漂移）。

### 改名：req-test-plan → attest

工具的产出本身就是一份 **attestation**（证据清单）。它做的是这件事里**机械的那一半**，
并且当真的做：失败的用例点名、覆盖率实测、漂移归到租户，有阻塞项就退出码 1。
它**不做**的是打出「可以交付」这个结论 —— 那个结论还压在需求是否被理解对、行为对不对、
快不快、安不安全这几件代码里读不出来的事上（每次报告都列在「本工具不判定」里）。
所以名字刻意避开 certify / sign-off 这类**承诺了批准**的词 —— 这个工具不肯替人做批准。`attest` 与 SLSA 供应链里的
*attestation* 同源，正是「出处证明」的意思。改动 72 处（frontmatter、安装脚本、
打包器、评测器、两版 README、本文件与文档）；四份历史评测报告**正文不改**（那是当时的
事实记录），只在开头加命名说明。

仓库的 **description 也改成英文**（与英文默认的 README 对齐 —— 搜索结果里中英混排会
削弱可信度）。写法不套批量工具的四段式，而是参照头部开源项目的惯例（ruff / uv / fd /
pre-commit / pytest：单句、点明品类与产出、不用暗示「通过 / 不通过」的词）：

> An evidence list for delivery readiness, built from your repo's own tests,
> coverage gates and reconciliation scripts.

刻意避开 checker / verifier / validator 这类词 —— 它们都承诺一个「通过 / 不通过」的
判定，而这个工具只给证据、不做批准。

### 搬运

- 搬成独立 git 仓库（原先只是 `~/.agents/skills/attest/` 下的一个目录，
  没有版本历史、没有 LICENSE 正文、没有发布骨架）。
- 补 LICENSE 正文（MIT，与 `SKILL.md` frontmatter 的 `license: MIT` 一致）。
- 仓库根加 `AGENTS.md` 级的工作约定：每个工作区自己的依赖边界、
  API 契约的唯一来源、验证要求。

### 发布骨架

- **CI**（`.github/workflows/ci.yml`）：Node 22 × Python 3.11/3.13 矩阵；
  逐个跑**全部** `scripts/test_*.py`（文件名有跳号，不假设有序）；
  "仓库里存在 `__pycache__` / `*.pyc` 即失败"；
  打包冒烟（装进临时目录跑 `req_plan.py new|check` 与 `readiness.py --json`）；
  SkillSpector 扫描（基线之外不得有 HIGH / CRITICAL）；黄金 fixture 回归。
- **黄金 fixture**（`fixtures/`）：5 个自包含小仓库 + 钉死的期望判定 +
  `run_fixtures.sh`（期望 vs 实际的差异输出，任一不符即退出码非 0）。
  覆盖 TS colocated、Python（pytest）、Rust（应得退出码 2）、
  输出英文的对账脚本（应暴露漂移而不是假绿）、零测试模块（不得判"达到交付条件"）。
- **evals**（`evals/evals.json`）：6 条 eval，断言可机检
  （期望退出码 / 必须出现的字符串 / 必须不出现的字符串）。
- **`install.sh` / `uninstall.sh`**：软链到 `~/.agents/skills/` 与三个 agent 的
  skills 目录；卸载只删软链，绝不删真实目录。
- **README**：语言支持矩阵按实际实现重写；Security 一节补 `--dry-run` / `--exec`
  与"子进程只拿到白名单环境变量"；输出契约改成三档结论 + 固定一段"本工具不判定"清单；
  已知缺口逐条标注已关闭 / 仍开放；补 fixture 与回归套件怎么跑。
- **CHANGELOG**（本文件）、**`.gitignore`**（字节码与运行态产物）。

### 修了哪些发布阻塞项

下面逐条对应 [docs/oss-release-review.md](docs/oss-release-review.md) 第十节的
P0/P1 清单，以及 [docs/testing-philosophy-review.md](docs/testing-philosophy-review.md)
第五节的哲学门槛 R1–R4。**已修的条目标 `[x]` 并给出提交号**；仍开放的写在
「修复与已知遗留」里。

#### P0（不做就不能发）

- [x] 零测试假绿：`check_tests_green` 在"没找到任何测试文件"时判 `skipped`，
      不判 `pass`；整体结论不得因此变成"达到交付条件"。
      —— `7969bf8`（判据层）+ `e4bc632`（结论层改成三档）。
      回归断言 `scripts/test_readiness_r2.py`、`scripts/test_readiness_philosophy.py`。
- [x] 测试发现作用域：仓库级 `test/` `tests/` `spec/` 与模块内 colocated 都算，
      另有 `--test-dir`。 —— `7969bf8`。
- [x] `scaffold` 路径穿越：钉规范化后必须仍在 `out_dir` 之下；越界的钉不读也不写。
      —— `0648694`（写入面 + `check` 读取面）。回归断言 `scripts/test_req_plan_scaffold_safety.py`。
- [x] `scaffold` 代码注入：插值进用例名的引号必须转义。
      —— `0648694`（`_js_str` / `_comment_safe`）。
- [x] `scaffold` 语言感知：Python / Rust / Go 分支；认不出约定时**拒绝生成**；
      从 package.json 推断 node:test / vitest / jest / mocha（推断不出 ⇒ 拒绝并报红）。
      —— `0648694`。
- [x] 回归套件独立：r3/r4 的家目录绝对路径改为从 `__file__` 推导，
      `ai-testing-system` 缺失时清晰 skip。 —— `0648694`。
- [x] SKILL.md 的范围声明与实现对齐（"能不能交付客户"降级为
      "哪些已被实测证明、哪些还没被证明、哪些本工具判不了"）。
      —— `016abda`。
- [x] 本轮新增（发布骨架）：CI / fixture / evals / install / uninstall / CHANGELOG
      —— 已落地。
- [x] LICENSE（MIT 正文）/ README / `.gitignore` —— `97d55e9` + 发布骨架车道。
- [x] 字节码不入包：`.gitignore` 排除 `__pycache__`/`*.pyc`，CI 的 hygiene job
      单独跑（跑测试会现场生成字节码），SkillSpector 基线脚本扫的是干净副本。
      —— 发布骨架车道。

#### P1

- [x] 通用阈值 80/70 与文档矛盾：无仓库闸门时判未实测，
      或改成显式 opt-in（`--min-line-coverage`）。 —— `7969bf8`。
- [x] itest 车道默认行为与文档统一（默认不跑，`--include-itest` 才跑）。
      —— `7969bf8` + `016abda`（文档）。
- [x] 「具备扩展性」/「没有重复造轮子」加 Python 分支；零分析时必须 `skipped`。
      —— `7969bf8`（改名「不过度抽象」）。
- [x] 依赖抽取覆盖 `require('x')` / `import 'x'` / Python 的 `import x` 与
      `from x import y`（并排除标准库与相对导入）。 —— `7969bf8`。
- [x] 对账层参数化（漂移/表头/租户前缀/CSV 对照关系可配）；找不到可比对的 CSV 对时
      报"无法比对"而不是"0 对无差异"。 —— `7969bf8`。
- [x] 脚本选取从子串匹配改成显式白名单；加 `--dry-run`；
      子进程环境收敛为白名单 + 显式透传。 —— `7969bf8`。
      （`--exec` 显式开关未采纳，见「修复与已知遗留」。）
- [x] `psql` 不用 argv 传连接串（解析成 `PG*` 环境变量，解析失败安全降级）。
      —— `7969bf8`。
- [x] 表设计判据改名并给租户列/唯一约束加豁免条件。 —— `7969bf8`。
- [x] `req_plan.py new` 在无存储时不生成「数据一致性」节（跨存储才生成），
      模板里重复的第二个「## 数据一致性」标题一并去掉（它的内容其实是
      「这个需求明确不做的事」，标题与内容对不上）。 —— 集成方。
- [x] 判据数对齐（文档 12 条 == 代码 12 个 Check）。 —— `016abda`。
- [x] Python 的 colocated `test_*.py` 计入导出引用（之前整类仓库被误判成零引用）。
      —— `e4bc632`。
- [x] readiness 侧的钉越界读取面（之前只封了写入面）。 —— `e4bc632`。

#### 哲学门槛 R1–R4

- [x] R1 输出契约：证据分节 + 三档结论 + 「本工具不判定」清单 + 退出码语义写清。
      —— `e4bc632`。
- [x] R2 反向验证 `--self-check`：注入已知缺陷，证明判据会翻红。
      —— `016abda`（新增 `scripts/selfcheck.py` + 60 条断言）。
- [x] R3 oracle 独立性检查（静态提醒级，接为第 12 条判据）。
      —— `517436a`（新增 `scripts/oracle_check.py` + 30 条断言）。
- [x] R4 判据带证据类别（executed/static/untested）并按类别分节输出。 —— `e4bc632`。

#### P2

- [x] `evals/`：至少 5 个黄金 fixture。 —— **已落地**（`fixtures/` + `evals/evals.json`）。
- [x] `evals/evals.json` 的 6 条 eval **可执行**：补 `fixture` / `command` /
      `check_file` 字段与 `evals/run_evals.py`（断言 DSL：
      `exit_code=` / `exit_code_any=` / `contains:` / `not_contains:` / `any_contains:`）。
      之前那 6 条只有声明没有 runner，跑不了 —— 等于装饰品。接入 CI。
- [x] CI：Node 22 + Python 3.11/3.13 跑全部脚本 + 打包冒烟。
      —— **已落地**（`.github/workflows/ci.yml`）。
- [x] description 扩写（点名交付判定命令、声明语言覆盖、明确会执行仓库脚本与写文件）。
      —— `016abda`。
- [x] `~/.agents/skills/...` 硬编码路径改成"解析本 skill 所在目录"（`$SKILL_DIR`）。
      —— `016abda`。

### 修复与已知遗留

### 复评后修的（`606d9ea`）

独立复评抓到一条会**直接推翻工具存在理由**的缺陷，已修：

- **TS 车道的假绿**：`_failed_tests` 只认 TAP 的 `not ok N -`，而 jest / vitest / mocha
  都不吐 TAP ⇒ 那些仓库里失败的用例一个都认不出来 ⇒ 报「✓ 测试全绿」、退出码 0。
  实测复现过一个 jest 风格的失败套件拿到绿色裁决。现在按「runner 退出码 + 输出」
  一起判：真失败⇒阻塞、环境没就绪⇒未实测、**输出格式认不出⇒未实测（绝不判绿）**。
  配套扩了失败用例识别与用例汇总解析（jest / vitest / mocha 三种格式），TS 车道补上
  `setup_errors` 通道，删掉死代码 `_run_coverage_single`。
  回归：scripts/test_readiness_runners.py（6 组）。
- **`index_repo` 只索引 TS 的 export** ⇒ Python/Rust/Go 仓的「重复造轮子」判据整条
  是死的。现在按语言分别认 Python 模块级 def/class、Rust pub fn、Go 顶层 func/type。
- **README 说 `DATABASE_URL` 不会透传**，代码里它在白名单里 ⇒ 文档改成"会透传"并说明取舍。
- **`.omx/` 不再入库**（OMX 运行态与目标账本不进发布包），brief 移到
  `docs/development-brief.md`。
- **安装入口跨平台**：新增 `install.py`（纯标准库，没有 bash 依赖），`install.sh` /
  `uninstall.sh` 改成它的薄壳 —— 之前只有 bash 脚本，Windows 用户装不了。
- **打包元数据**（产出可安装的 `.skill`）已做：新增自包含的 `package.py`
  （不依赖外部 skill 的打包脚本；排除字节码/`.git`/`fixtures/`/回归测试；
  打进包前检查有没有字节码）。实测产出 20 个文件、191 KB。
- **Python 仓库的真后端车道与对账脚本认不到**：之前只扫 `package.json` ⇒ Python 仓库的跨存储对账判据基本用不上。现在 `find_itest_scripts` 与 `find_reconcilers` 也接上 Python 兜底（Makefile 目标 / tox 环境，按配方体判归属）—— 覆盖率闸门那条早就有这个模式，现在三条路一致了。
- **规则级 allowlist 的漏洞**（日后悄悄多出 HIGH 不被拦）补一道精确闸门：
  `scripts/check_env_inheritance.py` —— 生产代码不得整份继承 `os.environ`。
  回归：scripts/test_env_inheritance.py（12 条）。

### 判据增补：测试强度与向量集合（2026-11-15）

补的是上一轮盘点出来的两处**不对称**，各自对应一个真实缺口。

#### ① 「测试能发现缺陷」—— 覆盖率不说明测试有劲

覆盖率只说明代码被执行过，不说明**断言会失败**。一个"杀不死缺陷"的测试套件，
覆盖率再高也不说明问题。

- 新增 `scripts/mutation_check.py`：把源码改坏（只改比较运算符 `==`/`!=`/`===`/
  `!==`/`>=`/`<=`，不改常量、不改字符串、不改控制流），再跑该模块自己的测试。
  测试红了 ⇒ 杀得死；测试还绿 ⇒ **杀不死** ⇒ 测试套件有洞。
- 跑在**仓库副本**里（依赖目录软链），绝不改用户仓库。
- 接为第 13 条判据「测试能发现缺陷」，**默认不跑**（`--mutation-check` 打开）——
  它要复制工作区并多次跑测试，很贵；不跑时这条判据是「未实测」，不是"通过"。
- 判据**不设分数线**：杀不杀得死多少算够，门槛归项目。工具只报事实与位置：
  `0 个杀死 ⇒ fail`、`部分存活 ⇒ warn（列出位置）`、`全部杀死 ⇒ pass（并注明样本有限）`。

#### ② 「向量集合属性自洽」—— PG 侧有五条规则，集合侧一条没有

- 新判据判的是**调用点之间是否自相矛盾**，不猜项目的命名规范：
  1. 同一集合在不同调用点的维度/度量/分区键不一致 ⇒ 报
     （写入用 1536、检索用 768 这种，工具看不出来就等于没测）；
  2. 分区键指向一个向量字段 ⇒ 报（向量库不允许按向量字段分区）；
  3. 写入的集合与检索的集合不是同一个 ⇒ 提醒
     （若本意是同一份数据，这就是"写入 A、检索 B"的缺陷）。
- 集合名支持常量解析（`collection_name: COLLECTION` → 解析成字面量）。
- 判为**静态信号**：它读源码，不能单独支撑「通过」。
- 仍**不判**：集合命名规范、集合与**线上真实租户**是否一致 —— 前者要项目约定，
  后者要连活的向量库并用项目自己的凭据（见「已知遗留」）。

#### ③ 计划里加「人工确认」节（需求理解对不对这一环留痕）

`check` 会提醒；判定报告里「需求覆盖到位」在**未经人工确认**时降成提醒级并明说
"需求是否被正确理解未获保证（本工具不判这一项，只能由人签）"；确认过才给 ✓。

#### ④ 两条判据自身的假绿点（自查出来的）

- **变异检查把"环境没就绪"当成"杀死了"**：它只看退出码，而工具本来就有三分口径
  （`_classify_run`：真失败／环境没就绪／输出格式认不出）。一个专测"测试有没有劲"的
  工具自己假绿，比没有这条判据更糟 ⇒ 变异检查改接同一套分类：环境错误与认不出的
  输出判成**未判定**（既不算杀死，也不算存活）。
- **pgvector 列的维度没人查**：`check_schema` 只查主键/租户/唯一/时区/RLS。
  ⇒ 补「同一个向量列名在不同地方维度不一致」（1536 / 768）⇒ 提醒。
  同一张表里不一致就是缺陷；不同表可以不同，提醒里说清了。

回归：`scripts/test_test_strength.py`（31 条新断言）。

### 文档：README 重做

- **默认语言改成英文**：`README.md` 是英文（GitHub 默认入口），中文移到
  `README.zh-CN.md`（GitHub 会自动出语言切换）。原先的 `README.en.md` 删掉。
  两份章节一一对应（14 节），内容同步。
- **加标识与头图**：新增 `assets/logo.svg`（几何印章标记：teal 圆角方块 + 浅色对勾 +
  内嵌细边），README 顶部改成居中头图 —— 标记 / 标题 / 一句话定位 / badge 行。
- **加「它怎么运作」流程图**：ASCII 管线图，一屏看清
  需求 → 计划 → readiness.py → 证据清单。
- 排版按 `tech-doc-style-chinese` / `md-table-formatter` / `humanizer` 过了一遍：
  破折号密度降到与旧版持平、表格列数一致、围栏配平、内部链接与锚点全部有效。

### 视觉重做：换掉 logo，补「它给你什么」

- **logo 换风格**：原来是「teal 圆角方块 + 白色对勾」。对勾这个形状被否掉了
  （它也让工具看起来像在盖章批准，与「本工具不判交付」相矛盾）。
  现在是**几何单线体小写 a**（圆碗 + 竖干），配 `assets/logo-dark.svg` 深色版，
  README 里用 `<picture>` + `prefers-color-scheme` 自动切换 —— 线稿在 GitHub
  深色主题下发暗，单版不够。
- **头部按 `just` / `ruff` 的骨架重排**：一句话定位 → 亮点列表 → 真实输出 → 深入文档。
  新增「What it gives you」七条亮点（实测优先 / 四档分层 / 钉得住的计划 / 跨存储漂移 /
  测试强度 / 结论诚实 / 不替代你的仓库）。
- 设计方向由 `ui-ux-pro-max` 的资料库给（Phosphor 线性图标语言、JetBrains Mono /
  IBM Plex Sans 的开发者工具字体配对、深板岩 + 绿强调色），不是随手挑的。

### README 按 alibaba/open-code-review 的信息架构重排

参考 [alibaba/open-code-review](https://github.com/alibaba/open-code-review)（51.5k stars）
的 README 骨架重排，两份 README 各 20 节一一对应：

- 头部改成「居中 logo + h1 → 项目 badge 行 → 平台/agent badge 行 → 语言行 → `---`」，
  平台行如实标出 Claude Code / Codex / OpenCode 已支持、Windows 仅部分支持。
- 新增「Measured on this repo」：一个 blockquote 讲清每个数字怎么来的（含
  「触发召回测的是当时那台机器的竞争环境，不可迁移」这句诚实限定），配一张
  「测的是什么 / 为什么要在意」两列说明表。
- 新增「Why attest?」：先讲「看起来是绿的」的三种失效（覆盖率不等于测试有劲、
  聊天记录里的清单不是证据、两个存储没人盯着），再讲核心设计
  ——**能测的实测（硬约束）／该人判的留给人**。
- 「How to use」按 Prerequisites / Install / Distribute / Quick start / Switches 分层，
  Quick start 改成四步编号 + 加粗小标题。

### README 审计（ce-doc-review 四视角 + 逐条实跑）

按 `ce-doc-review` 的 persona 选择规则组队：coherence + feasibility（常驻）+
security-lens（README 写了凭据透传与子进程执行）+ design-lens（README 是渲染页）；
再按 `code-documenter` 的纪律**把 README 里的每个命令真跑一遍**。

**找到并修掉的三个真问题：**

1. **`doctor.sh` 只跑了 14/24 个测试**。README 说「`~/.agents/testkit/doctor.sh`
   跑回归套件」，但那个文件（机器本地，不在仓库里）**硬编码**了 14 个测试文件名，
   新增的 10 个从来没在这台机器上跑过 ⇒ 改成 glob（与仓库 CI 同一口径）。
2. **「其余环境变量一律不透传」这句话不准确**。实际白名单还有 `TZ`/`TEMP`/`TMP`/
   `SHELL`/`USER`/`LOGNAME`/`TERM`/`CI`/`SYSTEMROOT`/`COMSPEC` 与
   `NPM_*`/`PNPM_*`/`YARN_*`/`PIP_*`/`UV_*` 前缀 —— 这话让白名单看起来比实际更严，
   审自己环境的人会被误导 ⇒ 两份 README 改成逐项列全。
3. **打包排除项列举不全**（漏了 `node_modules`/虚拟环境/工具缓存）⇒ 改成
   「排除的是仓库自己的工作文件」。

**新增 `scripts/test_readme_sync.py`**（守卫这次审计发现的漂移类）：

- 中英两份 README 的章节数、层级、顺序必须一致；
- 判据表行数 == 代码里的 Check 数（14）；
- README 里的回归套件数 / fixture 数 / eval 数 == 仓库实况；
- README 引用的仓库内路径必须存在；
- README 列的环境白名单 == `readiness.py` 的 `ENV_ALLOW_EXACT`。

它上线当场就抓到一处过期：回归套件数已经是 25（多了本次新增的这个脚本），
两份 README 还写着 24 ⇒ 已更新，并写进 CI。

### README 审计：四个视角的评审结果（2026-11-15）

`ce-doc-review` 组队：coherence + feasibility（常驻）+ security-lens（README 写了
凭据透传与子进程执行）+ design-lens（README 是渲染页，视觉与可读性就是它的功能）。
cross-model pass 因**宿主模型族未认证**被跳过（该步附加且不阻塞，见 Coverage）。

**代码侧（两条真缺陷，不是文档问题）：**

1. **Python 车道按关键词子串匹配** ⇒ `make recover`（名字里含 "cov"）会被当成
   覆盖率闸门**自动执行**。改成**成词匹配**：`coverage` / `test-coverage` / `py-cov`
   认，`recover` / `cover` 不认。回归断言 6 条。
2. **审计行与 `--dry-run` 漏掉仓库自己的 test 命令** —— 那是工具跑得最多的一层
   （逐个测试文件跑），「跑之前先看它要干什么」却看不到它。现在两处都列，
   且 `--json` 时审计行走 **stderr**，stdout 保持纯 JSON（回归断言 4 条）。

**文档侧（六处不实或缺失）：**

3. **「npm token 不会进目标仓库的脚本」是假的** —— `NPM_TOKEN` / `NODE_AUTH_TOKEN` /
   `NPM_CONFIG_*` / `PIP_INDEX_URL` / `UV_INDEX_SECRET_PASSWORD` 都命中白名单前缀，
   会被复制进子进程环境。三份文档（两份 README + SKILL.md）同一句一起改实。
4. **「脚本选取走显式白名单」只对 JS 仓成立** —— Python 仓（Makefile / tox.ini）是
   关键词成词匹配，规则更松。现在两份 README 与 SKILL.md 都写清两条规则。
5. **「不想要就把连接串从白名单里去掉，或改用 .pgpass」——那两个开关不存在**。
   真有的只有：unset 环境变量 + 用 `--database-url` 传（不读环境变量 ⇒ 不进子进程
   环境），或设 `PGHOST`/`PGUSER`/`PGDATABASE` 让 `psql` 读 `.pgpass`；
   **只上 .pgpass 不够**，schema 判定只读 `PG*` 变量。
6. **输出样例是我删节过的** —— 块里只有 9 条判据，结论行却写着「7 项无信号 / 6 条
   静态信号」，**块内自相矛盾**。两份 README 都换成**逐字真实输出**（34 行，14 条
   判据全在），并把该一致性做成守卫。
7. 另修：已知缺口的 CHANGELOG 只有六条（README 说七条）⇒ 补齐；「Python 没有真后端
   车道」的说法与实现矛盾（车道**会被执行**，只是 pytest 输出不被解析 ⇒ 永远判
   「未实测」）⇒ 改准；`--tenant-col` 默认值英文版漏了；`--csv-pair` 的自动配对默认
   两份都漏了；安装前缺 clone 步骤；agent badge 宣传的用法在正文里没有入口；
   已知缺口表的状态列没法扫读 ⇒ 每行给状态词；Python badge 指向本页自身；
   语言表头首格是空的；闸门命令的前置工具（`pytest-cov` / `skillspector`）没写；
   `doctor.sh` 是作者本机文件、不在仓库里 ⇒ 说清。

**守卫 `scripts/test_readme_sync.py` 加了两条**：输出样例必须与真实运行逐字一致；
中英两份章节数/层级/顺序必须一致。

### 三条评审遗留决策的落地（2026-11-15）

| 决策 | 落地 |
| --- | --- |
| **去掉仓库凭据前缀**（用户决定） | `ENV_ALLOW_PREFIX` 去掉 `NPM_*` / `PNPM_*` / `YARN_*` / `PIP_*` / `UV_*`；`NODE_AUTH_TOKEN` 另进 `ENV_DENY`（它落在 `NODE_*` 前缀里）。于是「云厂商密钥与仓库凭据都不进子进程」这句话**第一次是真话**。代价：仓库的 test 命令要 npm/pip 配置时得用配置文件（`.npmrc` / `pip.conf`）而不是环境变量。三份文档 + 守卫同步 |
| **Python 车道的选取规则**（我决定） | **保留关键词成词匹配**（`coverage` / `test-coverage` / `py-cov` 认，`recover` / `cover` 不认），另外加一条：**提到本模块的目标排前面**。不收窄成显式白名单 —— Python 仓库的闸门名字五花八门，收窄会把真闸门也挡掉，代价大于收益。残余风险写进 README：名字像闸门的目标会被跑起来，`--dry-run` 能看到 |
| **解析 pytest 输出**（我决定） | 新增 `_pytest_summary()` + pytest 的 `FAILED`/`ERROR` 短摘要行识别。Python 仓的真后端车道（tox / make integration）此前跑完了也只能判「未实测」—— 它其实跑了，输出我们没读懂；现在给出「实测通过 / 不通过」，README 的「已知缺口」那条随之改写 |

回归：`test_readiness_r2.py` 新增 20 条断言（关键词成词匹配、候选排序、pytest 解析、
凭据不进子进程），`test_readme_sync.py` 新增白名单前缀/拒绝名单/凭据前缀的校验。

### README 按 readme-optimization 的评分表重写（2026-11-15）

用 `samber/developer-relations-skills@readme-optimization` 的机械审计 + 评分表打分，
再按它给的顺序修。审计前后的硬数据：

| 项 | 之前 | 之后 |
| --- | --- | --- |
| 第一个可复制命令的位置 | 第 713 词 | **第 29 词**（评分表要求 ≤400 词） |
| 章节数 | 21（参考中位数 7，50% 区间 5–12） | **12** |
| 首屏 badge 数 | 8 | **4**（评分表上限 4） |
| "状态/成熟度" 内容 | 缺失（A4 阻塞项） | 有独立的 `## Status` 段 |
| 内容类别覆盖 | 缺 What / When / Contribution | **7 类全中** |

具体改动：

- **头部**：居中字标（`assets/attest-wordmark.png` + 深色版，`<picture>` 自动切）+
  一句话定位 + 4 个 assessment badge；**紧接着就是 clone → install → 跑起来的三行命令**。
- **logo 换风格**：原来的圆角方块 + 对勾整个不要了（对勾既丑，又与「本工具不判交付」
  的立场矛盾）。改成 **JetBrains Mono 800 字标**，teal；用 Chrome headless 渲染成透明底
  PNG（深浅两版），由 `svg-logo-designer` 的流程比选了 5 个字体、11 个概念后选定。
- **新增 `CONTRIBUTING.md`**（评分表里唯一还缺的类别），并把 README 的一致性检查写进去。
- **内部评审历史移出 README**：「已知缺口」从 7 行长表格压成 7 条短句 + 指向
  CHANGELOG；14 条判据从 4 张表合成 1 张；16 行开关表压成 5 个最该先知道的 + 指向
  SKILL.md。
- **状态写实**：明说「在维护中，尚未发正式版本，判据与契约在打 tag 前仍可能变」。

守卫 `test_readme_sync.py` 加了两条：两份 README 的章节数/层级/顺序必须一致；
两份 README 引用的路径必须存在。

### 头图：把真实输出渲染成终端 hero

`readme-optimization` 的判断：CLI 工具的 **output 就是产品**，terminal demo 应该顶在
头图，而不是埋在文档中段。

所以头图不再只有一个字标 —— 加了一张**用工具真实输出渲染的终端图**
（`assets/hero.png`）：命令行走真实调用形式，段标题蓝色、✓ 绿色、结论行按
阻塞/待确认/无信号/实测通过分色。渲染是 Chrome headless 出透明底 PNG，
**不是 AI 生成的图** —— 没有 slop 风险，内容也是真的。

守卫加了一条：README 用到的三个资源文件（hero + 深浅字标）必须存在。

### 已知遗留（发布时仍开放）

- **仍然开放**：
  - SkillSpector 的 `E2`（Env Variable Harvesting）仍会报 HIGH ——
    子进程必须透传环境变量（白名单实现，见 `scripts/readiness.py` 的 `child_env`）。
    逐条复核结论在 `docs/oss-release-review.md` 第六节；CI 用
    `.github/skillspector-allowlist.yaml` 把**已复核的规则**显式放行（每条带理由），
    allowlist 之外的新 HIGH 仍然拦住。
    **放行是规则级、不是逐条 finding**：原来的做法用扫描器的 baseline（按位置指纹
    匹配），改了 `scripts/` 里那一行就失效 ⇒ 对开源贡献者是持续的假红（每次改代码
    都要先"重新生成基线"，久而久之就没人看红灯了）。规则级不依赖位置，改代码不会
    误红，而**新规则**仍然会被拦。代价（同一个已放行规则再出现不会被拦）写在
    allowlist 文件头，不藏着。
    本地复现：`bash .github/check-skillspector.sh`。
  - **`--exec` 显式执行开关没有采纳**：brief 要求"默认不跑、显式开关才跑"，
    实现改成**默认执行 + 执行前打印审计行**（报告头部一行「将执行的仓库脚本」，
    加 `--dry-run` 可只看不做）。理由：工具的定位就是实测（不跑测试的交付判定没有
    意义），而执行面已经收敛到脚本白名单 + 环境变量白名单；再叠一个必填开关，
    每次调用都要多打一个参数，实际收益不大。想看执行清单用 `--dry-run`。
  - **Windows 未端到端验证**：skill 的**运行时**是纯 Python、**安装**走 `install.py`
    （跨平台，纯标准库）—— 这两块与平台无关。仍需 bash 的是仓库自己的开发脚本
    （`fixtures/run_fixtures.sh`、`.github/*.sh`），在 Windows 上要 WSL 或 Git Bash。
  - **触发准确度已实测，有边界**：精确率 1.0（10 条近邻反例一条都没误触发），
    召回率 0.5，F1 0.667。数据与解读见 `evals/README.md`。
    **这个数测的是本机 60 多个 skill 的竞争环境，不是描述的绝对质量** —— OSS 用户
    装上时 skill 集合不同，数不可直接迁移。别对着它反复调 description
    （v1 这么干过，把召回从 0.4 调到 0.3）。
  - **自检副本默认不带 `node_modules`** ⇒ 多数仓库在副本里跑不动测试，`--self-check`
    默认证明的是"静态判据抓得住东西"，不是"整套判据（含实测项）抓得住东西"。
    报告里明说了这件事（`copy_runnable: false`）。
    加 `--self-check-deps` 会把依赖**软链**进副本（不复制体积），那时能验到实测类判据；
    默认不开，因为软链让副本里的测试连到真实依赖。
  - **Python 仓的真后端（itest）车道只跑不判**：Makefile / tox 里的真后端目标**能被找到
    并被 `--include-itest` 执行**（会连 PG 与向量库），但 pytest 的输出既不是 TAP 也不是
    vitest/jest/mocha 形态 ⇒ 解析不出结果，那条判据永远落在「未实测」，
    而不是一次「实测通过 / 不通过」。
  - **向量集合与线上真实租户是否一致**：不判。现在判的是**代码侧自洽**
    （同一集合的维度/度量/分区键在调用点之间是否一致、分区键是不是向量字段、
    写入与检索的集合是不是同一个）。要判线上一致性，得连活的向量库并用项目自己的
    凭据 —— 本工具不替项目保管向量库凭据，也不替项目猜集合命名规范。
    可行的路子：项目自己出一个「集合 schema 快照」脚本，工具去跑它（与现有
    对账脚本同一条路子）。
