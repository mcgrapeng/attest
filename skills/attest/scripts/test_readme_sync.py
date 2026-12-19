#!/usr/bin/env python3
"""README 的自检：结构、数字、链接必须与代码一致。

两类漂移会悄悄发生，靠人记不住：

1. **中英两份不同步** —— 一份改了另一份没改，读者按其中一份操作会踩空。
2. **README 里的数字过期** —— 判据数、测试文件数、闸门数变了，README 还写着旧的。

所以这里把它们全部钉住：章节数与顺序、判据行数 vs 代码里的 Check 数、
测试文件数、fixture 数、eval 数、README 里出现的路径是否存在。

    python3 scripts/test_readme_sync.py
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# skill 在 skills/attest/ 下，仓库根再往上两级
ROOT = HERE.parents[2]
SKILL_DIR = ROOT / "skills" / "attest"
FAILURES: list[str] = []


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def sections(text: str) -> list[str]:
    """章节标题（跳过代码块内的 # 注释行）。"""
    out: list[str] = []
    in_code = False
    for ln in text.splitlines():
        if ln.startswith("```"):
            in_code = not in_code
            continue
        if not in_code and re.match(r"^#{2,3} ", ln):
            out.append(ln.strip())
    return out


def para_with(text: str, marker: str) -> str:
    """包含 marker 的那一段散文（空行分段）。"""
    for p in re.split(r"\n\s*\n", text):
        if marker in p:
            return p
    return ""


def faq_answer(text: str, needle: str) -> str:
    """FAQ 里那个问题的答案段。

    **两种形态都认**：
    · `**…needle…**\n答案`（紧凑写法）
    · `<summary>…needle…</summary>\n\n答案`（折叠写法 —— README 用这个，
      问题在 summary 里，答案在 details 正文里）

    **答案可以有多段**（写到边界那一条 FAQ 有三段：读什么、有哪些例外、
    唯一显式写盘的地方）⇒ 取到 `</details>` 为止，不是第一段就停。
    """
    m = re.search(r"\*\*[^*\n]*" + re.escape(needle) + r"[^*\n]*\*\*\n(.+?)(?=\n\n|\n# )",
                  text, re.S)
    if m:
        return m.group(1).strip()
    # 折叠写法：答案一直取到 `</details>`（答案可以有多段）
    m = re.search(r"<summary>[^\n]*" + re.escape(needle) + r"[^\n]*</summary>"
                  r"\s*\n(.+?)(?=\n</details>)", text, re.S)
    if m:
        return m.group(1).strip()
    return ""


# ------------------------------------------------------------ 写盘面：代码推导
# 「attest 不往你的仓库写东西」是这份契约里最要紧的一句话 —— 读的人只在这里
# 找边界。写错的代价是别人按错的假设去操作自己的仓库。
#
# 所以写盘命令**从代码推导**（AST），不是手抄名单：改了代码，名单跟着变，
# 文档没跟上就红。手抄名单那种闸门加命令时不改就会漏 —— 那是橡皮章。

#: 方法名不通用 ⇒ 按属性名认即可（`str` 没有这些方法）。
_WRITE_METHODS = {
    "write_text", "write_bytes", "writelines", "unlink", "rmtree",
    "copytree", "copy2", "makedirs", "mkdir", "touch", "truncate",
    "symlink_to", "rmdir", "removedirs",
}

#: 这几个名字太通用（`str.replace` / `list.remove` / `dict.copy` 都有）——
#: 只认模块函数形式，别的方法调用不算写盘。
_WRITE_FUNCS = {
    "os.remove", "os.replace", "os.rename", "os.unlink", "os.rmdir",
    "os.truncate", "os.mkdir", "os.makedirs", "os.link", "os.symlink",
    "shutil.rmtree", "shutil.move", "shutil.copy", "shutil.copy2",
    "shutil.copytree", "shutil.copymode", "shutil.copystat",
}

#: **显式豁免**：只在**临时目录**里暂存、退出即删、不碰用户仓库的两个调用。
#:
#: `run_fault_lane` 必须把注入补丁拷进临时目录（全局约束：补丁与规格不写目标仓库，
#: 简报第 4 步也强制要求），`tempfile.TemporaryDirectory` 的 `with` 退出即删 —— 这两个
#: 调用是那条约束的**实现本身**，不是「往用户仓库写东西」。
#:
#: 豁免必须写在这里而不是靠「名字不在名单里」的漏网：`copyfile` / `TemporaryDirectory`
#: 都不在 `_WRITE_METHODS` / `_WRITE_FUNCS` 里，闸门会**看不见**它们。
#:
#: **这个闸门能证明什么、不能证明什么**（别把注释写成它不提供的保证 —— 那正是这条
#: Important 的成因）：
#: - 能证明：`readiness.py` 里没有命中 `_WRITE_METHODS` / `_WRITE_FUNCS` 的写盘调用，
#:   且被豁免的调用只有这两个名字。
#: - **不能**证明：豁免的目标一定在临时目录里；也**不能**证明「新增任何未列名的写盘
#:   调用都会红」—— `shutil.copyfileobj`、`Path.open("w")`、临时目录之外的第二个
#:   `shutil.copyfile` 照样绿（它们既不在名单里也不在豁免名单里）。真正会红的是
#:   **删掉**这两个调用之一，或新增一个命中 `_WRITE_METHODS` / `_WRITE_FUNCS` 的调用。
#:   「目标在临时目录」这条保证来自 `test_fault_lane.py` 的用例 #8（跑完目标仓库文件
#:   集合不变），不来自这个静态闸门。
_TEMP_ONLY = frozenset({"tempfile.TemporaryDirectory", "shutil.copyfile"})


def _write_hits(node) -> list[str]:
    """节点树里所有写盘调用（`["write_text()@123", …]`；空列表 = 不写盘）。"""
    hits: list[str] = []
    for n in ast.walk(node):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if isinstance(f, ast.Attribute):
            dotted = ast.unparse(f)
            if dotted in _TEMP_ONLY:
                continue          # 显式豁免：仅临时目录，退出即删，不碰用户仓库
            if f.attr in _WRITE_METHODS:
                hits.append(f"{f.attr}()@{n.lineno}")
            elif f.attr in ("remove", "replace", "rename", "move", "copy", "write"):
                if dotted in _WRITE_FUNCS:
                    hits.append(f"{dotted}()@{n.lineno}")
        elif isinstance(f, ast.Name) and f.id == "open":
            mode = ""
            args = list(n.args)[:2] + [k.value for k in n.keywords if k.arg == "mode"]
            for a in args:
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    mode = a.value
            if set(mode) & set("wax+"):
                hits.append(f"open({mode!r})@{n.lineno}")
    return hits


def _temp_only_hits(node) -> list[str]:
    """被 `_TEMP_ONLY` 显式豁免的调用点（`["shutil.copyfile()@519", …]`）。

    豁免的**名单**在这里看得见（不再靠「名字不在名单里」的漏网）。它能钉住的是
    「被豁免的调用只有这两个名字」—— 少一个或换成别的名字会红；它**不能**钉住
    「新增任何未列名的写盘调用」（那些调用既不在写盘名单里也不在豁免名单里，照样绿）。
    """
    out: list[str] = []
    for n in ast.walk(node):
        if not isinstance(n, ast.Call) or not isinstance(n.func, ast.Attribute):
            continue
        dotted = ast.unparse(n.func)
        if dotted in _TEMP_ONLY:
            out.append(f"{dotted}()@{n.lineno}")
    return out


def _cli_commands(src: str) -> dict[str, str]:
    """{子命令名: 处理函数名} —— 从 argparse 的注册处读出来的。"""
    tree = ast.parse(src)
    parser_cli: dict[str, str] = {}
    parser_fn: dict[str, str] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call):
            fn = n.value.func
            if isinstance(fn, ast.Attribute) and fn.attr == "add_parser":
                arg = n.value.args[0] if n.value.args else None
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    for t in n.targets:
                        if isinstance(t, ast.Name):
                            parser_cli[t.id] = arg.value
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                and n.func.attr == "set_defaults" and isinstance(n.func.value, ast.Name):
            for kw in n.keywords:
                if kw.arg == "func" and isinstance(kw.value, ast.Name):
                    parser_fn[n.func.value.id] = kw.value.id
    return {cli: parser_fn[var] for var, cli in parser_cli.items() if var in parser_fn}


def _writing_commands(src: str) -> tuple[dict[str, list[str]], set[str]]:
    """(会写盘的子命令 {名字: 写盘调用}, 全部子命令名)。"""
    tree = ast.parse(src)
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}

    def calls_of(name: str) -> set[str]:
        fn = funcs.get(name)
        if fn is None:
            return set()
        return {n.func.id for n in ast.walk(fn)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id in funcs}

    def reaches(name: str, seen: frozenset[str]) -> list[str]:
        if name in seen:
            return []
        fn = funcs.get(name)
        if fn is None:
            return []
        hits = _write_hits(fn)
        for c in calls_of(name):
            hits += reaches(c, seen | {name})
        return hits

    cmds = _cli_commands(src)
    writers: dict[str, list[str]] = {}
    for cli, handler in cmds.items():
        hits = reaches(handler, frozenset())
        if hits:
            writers[cli] = sorted(set(hits))
    return writers, set(cmds)


def _named_commands(text: str, known: set[str]) -> set[str]:
    """这段话里点名的子命令。

    整词匹配：`--self-check` 不算 `check`，`check:coverage` 也不算 ——
    那两个是别的东西，不是子命令。
    """
    out = set()
    for name in known:
        if re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w:-])", text):
            out.add(name)
    return out


def _bullet(text: str, marker: str) -> str:
    """包含 marker 的那一条列表项（到下一条列表项为止）。"""
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if marker in ln and re.match(r"^\s*[-*]\s", ln):
            out = [ln]
            for nxt in lines[i + 1:]:
                if re.match(r"^\s*[-*]\s", nxt):
                    break
                out.append(nxt)
            return " ".join(" ".join(out).split())
    return ""


def main() -> int:
    en_path = ROOT / "README.md"
    zh_path = ROOT / "README.zh-CN.md"
    expect(en_path.is_file(), "README.md 存在")
    expect(zh_path.is_file(), "README.zh-CN.md 存在")
    if not (en_path.is_file() and zh_path.is_file()):
        return 1
    en, zh = en_path.read_text(encoding="utf-8"), zh_path.read_text(encoding="utf-8")

    print("\n中英两份结构一致")
    en_s, zh_s = sections(en), sections(zh)
    expect(len(en_s) == len(zh_s),
           f"章节数一致（英文 {len(en_s)} / 中文 {len(zh_s)}）")
    expect([s.split(" ", 1)[0] for s in en_s]
           == [s.split(" ", 1)[0] for s in zh_s],
           "章节层级与顺序一致")

    print("\n判据条数与代码一致")
    # 写入行为那节要用：跑之前目标仓库长什么样
    fixture_dir = ROOT / "fixtures" / "ts-colocated"
    before_tree = {str(p) for p in fixture_dir.rglob("*")}
    # 代码里的 Check 数：跑一次 readiness --json 数
    out = subprocess.run(
        [sys.executable, str(HERE / "readiness.py"), "src",
         "--repo", str(ROOT / "fixtures" / "ts-colocated"), "--json"],
        capture_output=True, text=True, cwd=str(ROOT))
    code_n = 0
    try:
        code_n = len(json.loads(out.stdout)["checks"])
    except Exception:
        pass
    expect(code_n == 25, f"代码里 25 条判据（实际 {code_n}）")
    # README 自己写的判据数也要跟着变（FAQ 里的答案最容易在这上面说谎）
    for label, text, pat in (("英文", en, r"(\d+)\s+criteria"),
                             ("中文", zh, r"(\d+)\s*条判据")):
        claimed = set(re.findall(pat, text))
        expect(claimed == {str(code_n)},
               f"{label} README 自称的判据数 == 代码 {code_n}"
               f"（实际 {sorted(claimed) or '没写'}）")
    # 判据名对照表在 skills/attest/references/criteria.md（docs/ 已不入库）：
    # 工具打印中文名，两份 README 各自只写自己那一种语言，对照表是唯一的桥。
    # 中文名必须逐字等于工具打印的名字，否则读者对着自己的运行结果对不上号
    # （冷读提过的那个失分点）；英文名必须等于英文 README 表里那一列。
    titles = [c["title"] for c in json.loads(out.stdout)["checks"]]
    mapping = (SKILL_DIR / "references" / "criteria.md").read_text(encoding="utf-8")
    pairs = re.findall(r"^\| ([^|]+?) \| ([^|]+?) \|$", mapping, re.M)
    # 对照表里有两张表：四档证据（4 行）与 20 条判据。判据那张的左边是中文名。
    doc_zh = [zh.strip() for zh, en in pairs if zh.strip() in titles]
    doc_en = {zh.strip(): en.strip() for zh, en in pairs}
    expect(sorted(doc_zh) == sorted(titles),
           f"对照表里的中文判据名 == 工具打印的名字（缺："
           f"{sorted(set(titles) - set(doc_zh))}）")

    def table_col(text: str, header: str) -> list[str]:
        """某张表的第一列（表头行之后、直到空行）。"""
        rows = []
        started = False
        for ln in text.splitlines():
            if ln.startswith(header):
                started = True
                continue
            if started:
                if not ln.startswith("|"):
                    break
                if set(ln) <= set("| -:"):
                    continue
                rows.append(ln.split("|")[1].strip())
        return rows

    en_col = table_col(en, "| Criterion |")
    zh_col = table_col(zh, "| 判据 |")
    expect(sorted(en_col) == sorted(doc_en[t] for t in titles),
           "英文 README 的判据表 == 对照表的英文列")
    expect(sorted(zh_col) == sorted(titles),
           "中文 README 的判据表 == 工具打印的判据名")
    # 纯语言：英文页不得出现中文判据名，中文页的判据列不得带英文注释
    expect(not [t for t in titles if t in en],
           "英文 README 里没有中文判据名")
    expect(not [c for c in zh_col if "(" in c],
           f"中文 README 的判据列没有英文注释（实际：{[c for c in zh_col if '(' in c]}）")

    print("\nREADME 里的数字与仓库实况一致")
    tests = sorted(p.name for p in SKILL_DIR.joinpath("scripts").glob("test_*.py"))
    expect(f"{len(tests)} / {len(tests)}" in en or f"{len(tests)}/{len(tests)}" in en,
           f"英文 README 的回归套件数是 {len(tests)}")
    expect(f"{len(tests)} / {len(tests)}" in zh or f"{len(tests)}/{len(tests)}" in zh,
           f"中文 README 的回归套件数是 {len(tests)}")
    fixtures = len([d for d in (ROOT / "fixtures").iterdir() if d.is_dir()])
    # 断言必须真比数字：写死「5 / 5」的话，fixture 从 5 个变成 10 个
    # 也不会红 —— 那是橡皮章。
    expect(all((f"{fixtures} / {fixtures}" in t or f"{fixtures}/{fixtures}" in t)
               for t in (en, zh)),
           f"README 写 {fixtures} / {fixtures} fixture")
    evals = json.loads((ROOT / "evals" / "evals.json").read_text(encoding="utf-8"))
    n_evals = len(evals if isinstance(evals, list) else evals.get("evals", []))
    # 数字跟着实况走（写死「6 / 6」的话，eval 从 6 条变成 7 条这条就永远红了）
    expect(all((f"{n_evals} / {n_evals}" in t or f"{n_evals}/{n_evals}" in t)
               for t in (en, zh)),
           f"README 写 {n_evals} / {n_evals} eval（实际 {n_evals}）")

    print("\n输出样例是逐字真实输出（中文页）")
    run_out = subprocess.run(
        [sys.executable, str(HERE / "readiness.py"), "src",
         "--repo", str(ROOT / "fixtures" / "ts-colocated")],
        capture_output=True, text=True, cwd=str(ROOT)).stdout
    run_out = re.sub(r"/\S*/fixtures/ts-colocated", "<repo root>", run_out).rstrip("\n")
    # 中文 README 里放的是**摘录**（首段 + 结论段），每一段都必须是真实输出的原样行。
    # 英文 README 不贴中文输出：它写英文，数字的一致性在下面单独查。
    blocks = re.findall(r"```\n([^`]+?)```", zh, re.S)
    expect(len(blocks) >= 2, f"中文 README 有输出摘录（实际 {len(blocks)} 段）")
    real_lines = [l.rstrip() for l in run_out.splitlines()]
    for b in blocks:
        if not b.startswith("将执行的仓库脚本") and not b.startswith("结论："):
            continue
        # 逐行比对（摘录的两段在真实输出里并不相邻 ⇒ 连续子串不成立）
        for l in b.strip().splitlines():
            expect(l in real_lines,
                   f"中文 README 的输出摘录与真实运行逐字一致：{l[:28]!r}")
    expect("结论：0 项阻塞" in zh, "中文 README 引用了真实结论行")
    expect("结论：" not in en, "英文 README 不贴中文结论行")

    print("\n英文 README 是纯英文（语言切换那一处除外）")
    cjk = set(re.findall(r"[一-鿿]+", en))
    expect(cjk <= {"中文"},
           f"英文 README 里只有语言切换那处中文（实际还有：{sorted(cjk - {'中文'})}）")

    # 结论行里那几个数字是重叠的（待人工确认的那条也在静态信号里）⇒ 加起来会大于
    # 判据条数。README 得说清真正的拆分，且那三个数 == 实跑。
    concl = json.loads(out.stdout)["conclusion"]
    for label, text, pat in (
            ("英文", en,
             r"(\d+)\s+measured\s+pass\s*\+\s*(\d+)\s+with\s+no\s+signal"
             r"\s*\+\s*(\d+)\s+static\s+signals"),
            ("中文", zh,
             r"(\d+)\s+项实测通过\s*\+\s*(\d+)\s+项无信号"
             r"\s*\+\s*(\d+)\s+条静态信号")):
        m = re.search(pat, text)
        expect(m is not None, f"{label} README 说清了结论行里几个数字为什么对不上")
        if m:
            got = tuple(int(x) for x in m.groups())
            expect(got == (concl["measured_pass"], concl["no_signal"],
                           concl["static_signals"]),
                   f"{label} README 的三项拆分 == 实跑 {got}")
            expect(sum(got) == code_n,
                   f"{label} README 的三项拆分加起来 == {code_n} 条")

    print("\nREADME 说的退出码语义与代码一致")
    # 代码侧的机器可读规则（JSON 里带的那条）
    rule = json.loads(out.stdout)["conclusion"]["exit_rule"]
    causes = [c for c in rule.split("，或") if c]
    expect(len(causes) == 2,
           f"代码的退出码规则还是两条成因（实际 {len(causes)}）")
    # 实测：规则的两条成因各自都得为真，两条都不成立时才退 0
    runs = [("ts-colocated", "两条都没有", False, False, out)]
    for fx, why, wb, wk in (("english-reconciler", "有阻塞项", True, False),
                            ("no-tests", "关键判据没测到", False, True)):
        runs.append((fx, why, wb, wk, subprocess.run(
            [sys.executable, str(HERE / "readiness.py"), "src",
             "--repo", str(ROOT / "fixtures" / fx), "--json"],
            capture_output=True, text=True, cwd=str(ROOT))))
    for fx, why, wb, wk, r in runs:
        d = json.loads(r.stdout)
        blocking = d["conclusion"]["blocking"]
        key_untested = [c for c in d["checks"] if c["key"] == "tests-green"
                        and c["status"] in ("skipped", "untested")]
        expect((blocking > 0) == wb and bool(key_untested) == wk,
               f"{fx} 真的是「{why}」这一档")
        expect(r.returncode == (1 if (blocking or key_untested) else 0),
               f"{fx} 的退出码符合规则（实退 {r.returncode}）")
    # README 的结论块逐字用上代码自己的措辞：中文页引中文那句，
    # 英文页引代码里成对的英文那句（exit_rule_en）—— 人写的中文改写会漂。
    # 比较时忽略换行：README 会折行，句子本身不能被折断。
    core = " ".join(rule.replace(" ⇒ 退出码 1", "").split())
    rule_en = json.loads(out.stdout)["conclusion"]["exit_rule_en"]
    core_en = " ".join(rule_en.replace(" ⇒ exit code 1", "").split())
    expect(core in " ".join(zh.split()),
           "中文 README 的退出码说明用了代码自己的措辞")
    expect(core_en in " ".join(en.split()),
           "英文 README 的退出码说明用了代码自己的英文措辞")
    # README 讲的这次运行（ts-colocated）退出码 == 真跑的退出码
    for label, text, marker, pat in (
            ("英文", en, "Look at the verdict line", r"exit code `(\d)`"),
            ("中文", zh, "看最后一行", r"退出码[^。]{0,12}`(\d)`")):
        p = para_with(text, marker)
        m = re.search(pat, p)
        expect(m is not None, f"{label} README 写明了这次运行的退出码")
        if m:
            expect(int(m.group(1)) == out.returncode,
                   f"{label} README 说的退出码 {m.group(1)} == 实跑 {out.returncode}")
    # FAQ 那条回答也要说清两种成因（中英措辞不同，映射写死）
    for label, text, needle, words in (
            ("英文", en, "exit code 1", ("below the bar", "not be measured")),
            ("中文", zh, "退出码 1", ("没达标", "没测到"))):
        ans = " ".join(faq_answer(text, needle).split())
        expect(bool(ans), f"{label} FAQ 回答了「退出码 1 是什么意思」")
        for w in words:
            expect(w in ans, f"{label} FAQ 提到了退出码的成因：{w}")
    # Action 的 strict 默认值 = README 说的那个
    act = (ROOT / "action.yml").read_text(encoding="utf-8")
    block = re.search(r"^  strict:\n((?:[ \t]+.*\n)+)", act, re.M)
    dflt = re.search(r"default:\s*\"?([\w-]+)\"?", block.group(1)) if block else None
    expect(dflt is not None, "action.yml 的 strict 有默认值")
    if dflt:
        expect(dflt.group(1) == "false", f"strict 默认是 false（实际 {dflt.group(1)}）")
        for label, text in (("英文", en), ("中文", zh)):
            expect(f"`strict: {dflt.group(1)}`" in text,
                   f"{label} README 写了 action 的 strict 默认值")
            expect("`strict: true`" in text,
                   f"{label} README 说了 strict: true 会拦 job")

    print("\nREADME 说的写入行为与代码一致")
    # 实测：跑完一遍，目标仓库里没多出文件 ⇒「attest 不往你的仓库写」是真的
    after_tree = {str(p) for p in fixture_dir.rglob("*")}
    expect(after_tree <= before_tree,
           f"attest 不往目标仓库写文件（多出来的：{sorted(after_tree - before_tree)}）")
    # 代码侧：**零**写盘出口（2026-12-20 收缩后 req_plan.py 只剩 check，
    # 而 check 是只读的）。有任何一个生产脚本带 --out-dir 写盘出口就红。
    writers = sorted(p.name for p in HERE.glob("*.py")
                     if not p.name.startswith("test_")
                     and ("--out-dir" in p.read_text(encoding="utf-8")
                          or '"--out"' in p.read_text(encoding="utf-8")))
    expect(not writers,
           f"生产代码没有写盘出口（实际：{writers}）")
    # FAQ 那条回答要说清：attest 全程只读，副本上的操作在临时目录里
    for label, text, needle, words in (
            ("英文", en, "write to my repository",
             ("--mutation-check", "temporary")),
            ("中文", zh, "往我的仓库里写",
             ("--mutation-check", "临时"))):
        ans = " ".join(faq_answer(text, needle).split())
        expect(bool(ans), f"{label} FAQ 回答了「会不会往我的仓库里写」")
        for w in words:
            expect(w in ans, f"{label} FAQ 写清了写入的边界：{w}")

    print("\n写盘面声明与代码一致（从代码推导，不是手抄名单）")
    req_src = (SKILL_DIR / "scripts" / "req_plan.py").read_text(encoding="utf-8")
    writers, all_cmds = _writing_commands(req_src)
    expect(not writers,
           f"req_plan.py 没有会写盘的子命令（实际 {sorted(writers)}）")
    # 文档里那句「会不会动你的仓库」必须把写盘命令**全点名** ——
    # 漏说（读者以为不写）与多说（读者以为会写）都是错的。
    for label, para in (
            ("SKILL.md", _bullet((SKILL_DIR / "SKILL.md").read_text(encoding="utf-8"),
                                 "不改你的仓库")),
            ("commands.md", _bullet((SKILL_DIR / "references" / "commands.md")
                                    .read_text(encoding="utf-8"), "只读为主")),
            ("英文 README", " ".join(faq_answer(en, "write to my repository").split())),
            ("中文 README", " ".join(faq_answer(zh, "往我的仓库里写").split()))):
        expect(bool(para), f"{label} 有「会不会写你的仓库」那句话")
        named = _named_commands(para, all_cmds)
        expect(not named,
               f"{label} 点名的写盘命令与代码一致（说的 {sorted(named)}，"
               f"代码 {sorted(writers)}）")
    # readiness.py 的「不改你的仓库」是**静态**成立的，不是「跑一次没发现」。
    # 故障车道要在临时目录里暂存补丁 ⇒ 那两个调用（`tempfile.TemporaryDirectory` /
    # `shutil.copyfile`）显式豁免。闸门比原来**更明确**（豁免的名单看得见），但不比原来
    # 更严：它证明的是「除这两个显式豁免外没有命中写盘名单的调用」，证明不了「豁免的
    # 目标一定在临时目录」，也证明不了「新增任何未列名的写盘调用都会红」——
    # 后者靠 `test_fault_lane.py` 的用例 #8（跑完目标仓库文件集合不变）。
    ready_tree = ast.parse(
        (SKILL_DIR / "scripts" / "readiness.py").read_text(encoding="utf-8"))
    ready_hits = _write_hits(ready_tree)
    expect(not ready_hits,
           f"readiness.py 除临时目录豁免外没有写盘调用（实际 {ready_hits}）")
    temp_hits = _temp_only_hits(ready_tree)
    expect(sorted({h.split("()@")[0] for h in temp_hits}) == sorted(_TEMP_ONLY),
           f"readiness.py 命中写盘名单的调用只有那两个显式豁免"
           f"（未列名的写盘调用照样绿 —— 行为层靠 test_fault_lane.py #8；实际 {temp_hits}）")

    print("\nREADME 用到的资源文件都存在")
    for asset in ("skills/attest/assets/hero.png",
                  "skills/attest/assets/attest-wordmark.png",
                  "skills/attest/assets/attest-wordmark-dark.png",
                  "skills/attest/assets/banner.svg"):
        expect((ROOT / asset).is_file(), f"{asset} 存在")

    print("\n首屏横幅与实跑一致（数字不许手抄）")
    # banner 上写着「1 measured / 6 static / 18 not measured」和结论行 ——
    # 那是**一次真实运行**的计数。判据集合变了而图没重画，图就在说谎。
    # 图上的文字是路径（转路径才能保证到处渲染一致）⇒ 机器读不到；
    # 生成脚本另写一行 <desc> 作为同一份数字的可读副本，守卫拿它比对。
    banner = (ROOT / "skills/attest/assets/banner.svg").read_text(encoding="utf-8")
    desc = re.search(r"<desc>([^<]*)</desc>", banner)
    expect(desc is not None, "横幅有 <desc> 元数据")
    if desc:
        shown = dict(re.findall(r"(\w+)=(\d+)", desc.group(1)))
        for key, label in (("measured_pass", "实测通过"),
                           ("static_signals", "静态信号"),
                           ("no_signal", "无信号"),
                           ("blocking", "阻塞项")):
            expect(shown.get(key) == str(concl[key]),
                   f"横幅上的{label}数 == 实跑 {concl[key]}"
                   f"（图上 {shown.get(key)}）")
    # 两份 README 都得用这张图（换了图而 README 还指着旧图 = 首屏对不上）
    for label, text in (("英文", en), ("中文", zh)):
        expect("skills/attest/assets/banner.svg" in text,
               f"{label} README 用的是首屏横幅")

    print("\nREADME 引用的路径都存在")
    for label, text in (("英文", en), ("中文", zh)):
        missing = []
        for tok in set(re.findall(r"(?:[\w./~-]+/)*[\w.-]+\.(?:py|md|sh|svg|yml|yaml)\b", text)):
            if tok.startswith(("http", "//", "dist/", "<", "-", "~/.agents/testkit",
                               "SKILL_DIR", "skills.sh")):
                continue
            if "*" in tok:
                continue
            # 装完的 skill 在 ~/.agents/skills/attest/（install.py）或
            # .agents/skills/attest/（skills CLI）—— 两者都是仓库里的 skills/attest/
            p = (tok.replace("~/.agents/skills/attest/", "skills/attest/")
                     .replace(".agents/skills/attest/", "skills/attest/")).lstrip("~/")
            if p == "SKILL.md":
                p = "skills/attest/SKILL.md"
            if p.startswith(("github.com", "img.shields")):
                continue
            if "/" not in p and p.endswith(".py"):
                # 正文里提到的裸文件名：仓库根与 skill 的 scripts/ 都可能
                if (ROOT / p).exists():
                    continue
                p = f"skills/attest/scripts/{p}"
            if not (ROOT / p).exists():
                # skill 自己的文档目录也可能是引用目标（references/…）
                alt = f"skills/attest/{p}"
                if (ROOT / alt).exists():
                    p = alt
            if not (ROOT / p).exists():
                missing.append(tok)
        expect(not missing, f"{label} README 引用的仓库内文件都存在（缺：{missing}）")

    print("\n安全扫描：allowlist 之外必须是 0")
    # **默认跳过**（2026-12-20）：这一遍扫描要 4–5 分钟，而 CI 里它已经是
    # 独立的 `skillspector` job —— 在回归套件里再跑一遍是白烧 5 分钟，
    # 还会把本地回归的预算吃光（并行跑时最先超时的就是它）。
    # 本地要跑：`ATTEST_SCAN=1 python3 skills/attest/scripts/test_readme_sync.py`
    if os.environ.get("ATTEST_SCAN", "") not in ("1", "true", "yes"):
        print("  跳过（设 ATTEST_SCAN=1 才跑 —— CI 里由独立的 skillspector job 负责）")
    else:
        scan = subprocess.run(["bash", str(ROOT / ".github" / "check-skillspector.sh")],
                              capture_output=True, text=True, cwd=str(ROOT))
        if scan.returncode == 2:
            print("  跳过（本机没装 skillspector，扫描没跑）")
        else:
            outside = re.search(r"未放行\s*(\d+)\s*条", scan.stdout)
            expect(outside is not None and outside.group(1) == "0",
                   f"allowlist 之外 0 条（实际 {outside.group(1) if outside else '读不出来'}）")

    print("\nGitHub Action 的入口路径与输入名不漂移")
    action = ROOT / "action.yml"
    expect(action.is_file(), "action.yml 存在")
    if action.is_file():
        atext = action.read_text(encoding="utf-8")
        for p in set(re.findall(r"\$GITHUB_ACTION_PATH/([\w./-]+)", atext)):
            expect((ROOT / p).is_file(), f"action.yml 引用的 {p} 真实存在")
        block = re.search(r"^inputs:\n((?:  .*\n|\n)+)", atext, re.M)
        names = set(re.findall(r"^  ([a-z][a-z0-9-]*):$", block.group(1), re.M)) if block else set()
        expect(bool(names), f"action.yml 的 inputs 段解析得到 {len(names)} 个输入")
        for label, text in (("英文", en), ("中文", zh)):
            # 输入名在 YAML 示例里就是 key（module: src/auth）⇒ 不要求反引号
            miss = sorted(n for n in names if n not in text)
            expect(not miss, f"{label} README 写全了 action 的输入（缺：{miss}）")

    print("\nREADME 自称的版本与 CHANGELOG 最新版本一致")
    ch = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    versions = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", ch, re.M)
    expect(bool(versions), "CHANGELOG 里有版本段")
    latest = versions[0] if versions else ""
    for label, text in (("英文", en), ("中文", zh)):
        claimed = re.findall(r"(?:Released as|已发)\s*`v(\d+\.\d+\.\d+)`", text)
        expect(claimed == [latest],
               f"{label} README 自称 v{claimed[0] if claimed else '?'} =="
               f" CHANGELOG 最新 v{latest}")
        pinned = set(re.findall(r"mcgrapeng/attest@v(\d+\.\d+\.\d+)", text))
        expect(pinned <= {latest},
               f"{label} README 的 Action pin 指向最新版本（实际 {sorted(pinned)}）")

    print("\nREADME 的环境白名单描述与代码一致")
    code = (HERE / "proc_env.py").read_text(encoding="utf-8")
    exact = set(re.findall(r'"([A-Z_]+)"',
                           re.search(r"ALLOW_EXACT = frozenset\(\{(.*?)\}\)",
                                     code, re.S).group(1)))
    prefixes = set(re.findall(r'"([^"]+)"',
                              re.search(r"ALLOW_PREFIX = \((.*?)\)", code, re.S).group(1)))
    deny = set(re.findall(r'"([A-Z_]+)"',
                          re.search(r"DENY = frozenset\(\{(.*?)\}\)",
                                    code, re.S).group(1)))
    node_allow = set(re.findall(r'"([A-Z_]+)"',
                                 re.search(r"NODE_ALLOW = frozenset\(\{(.*?)\}\)",
                                           code, re.S).group(1)))
    # 真不变量在代码侧：凭据类前缀不得进白名单
    cred_prefixes = ("NPM_", "PNPM_", "YARN_", "PIP_", "UV_")
    leaked = sorted(p for p in cred_prefixes if p in prefixes)
    expect(not leaked, f"白名单里没有凭据前缀（代码侧，实际有：{leaked}）")
    expect("NODE_AUTH_TOKEN" in deny,
           "NODE_AUTH_TOKEN 在拒绝名单里（NODE_* 前缀内的 npm registry token）")
    # `NODE_` **不得按前缀放行**（2026-12-15 安全审查 P1-4）：
    # `NODE_OPTIONS` 是可执行代码的入口（`--require <路径>` ⇒ 每个 node
    # 子进程都加载那个文件），继承它等于让攻击者指定的代码在 CI 权限下跑。
    expect("NODE_" not in prefixes,
           "NODE_ 不再按前缀放行（只走 NODE_ALLOW 的显式清单）")
    expect("NODE_OPTIONS" not in node_allow,
           "NODE_OPTIONS 不在放行清单里（它是代码加载入口）")
    # `NODE_OPTIONS` 不必进 DENY —— `NODE_` 已经不走前缀放行了，
    # 显式清单之外的键本来就进不去。DENY 是给**前缀内**的例外用的。
    expect("NODE_OPTIONS" not in node_allow
           and "NODE_" not in prefixes,
           "NODE_OPTIONS 进不了子进程（既不在放行清单，前缀也不放行）")
    # 白名单只有一处定义 —— 各写一份时口径漂过（mutation_check 还在放行 NPM_ 前缀）
    for other in ("readiness.py", "decision_points.py",
                  "mutation_check.py"):
        src = (HERE / other).read_text(encoding="utf-8")
        expect("ALLOW_PREFIX" not in src and "ALLOW_EXACT" not in src,
               f"{other} 不再自带环境白名单（口径只在 proc_env）")
    # 环境白名单搬到了 SECURITY.md（README 只剩一行链接）
    sec = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    miss = sorted(x for x in exact if f"`{x}`" not in sec)
    expect(not miss, f"SECURITY.md 列全了环境白名单（缺：{miss}）")
    missp = sorted(x for x in prefixes if f"{x}*" not in sec and f"`{x}`" not in sec)
    expect(not missp, f"SECURITY.md 列全了白名单前缀（缺：{missp}）")
    missd = sorted(x for x in deny if f"`{x}`" not in sec)
    expect(not missd, f"SECURITY.md 写明了拒绝名单（缺：{missd}）")
    expect(any(k in sec for k in ("NPM_TOKEN", "NODE_AUTH_TOKEN")),
           "SECURITY.md 点明了哪些凭据不外泄")
    for label, text in (("英文", en), ("中文", zh)):
        expect("SECURITY.md" in text, f"{label} README 链到了 SECURITY.md")

    print()
    if FAILURES:
        print(f"失败 {len(FAILURES)} 条：")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
