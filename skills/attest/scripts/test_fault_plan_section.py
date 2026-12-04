#!/usr/bin/env python3
"""计划里「故障策略」节的解析回归测试。

盯五件事：

1. **表头认列** —— 列名说了算，不按列数猜；`need_assert` 只认 是 / yes / true。
2. **缺节不是错** —— 没有这一节 ⇒ 空列表、零报红（全部判未实测，不是红）。
3. **报红清单** —— 写了节没数据行、id 重复、target 不合法、期望行为为空、
   检查状态表与残留判定只填一边、残留判定格式不认识。
4. **字段名与 `fault_inject.compile_spec` 对齐** —— `asdict(FaultRow)` 直接
   能喂进 `compile_spec`，名字不一致会让每一行都报红。
5. **解析器不崩** —— `validate_target` 的 db 分支对超长数字串会抛 ValueError，
   这里必须接住并转成一行报红，不能让 `parse_plan` 的调用方崩掉。

    python3 skills/attest/scripts/test_fault_plan_section.py
"""
from __future__ import annotations

import sys
import tempfile
from dataclasses import asdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fault_inject import compile_spec  # noqa: E402
from req_plan import (  # noqa: E402
    FaultRow,
    fault_section_errors,
    parse_fault_rows,
    parse_plan,
)

FAILURES: list[str] = []

HEADER = ("| 故障点 id | 注入方式 | target | 期望行为 | 需要断言 "
          "| 检查状态表 | 残留判定 |\n"
          "| --- | --- | --- | --- | --- | --- | --- |\n")

# 规格 §7 的示例表
EXAMPLE = """## 故障策略

| 故障点 id | 注入方式 | target | 期望行为 | 需要断言 | 检查状态表 | 残留判定 |
| --- | --- | --- | --- | --- | --- | --- |
| F1 | http timeout | billing.internal | 降级为默认额度，不向上抛错 | 是 | | |
| F2 | db query_failed | 5432 | 事务回滚，无半写行 | 是 | refresh_token | count |
| F3 | file write_failed | /var/lib/app/state | 退出码非 0，不吞错误 | 否 | | |
"""


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def _section(rows: list[str]) -> str:
    return "## 故障策略\n\n" + HEADER + "".join(r + "\n" for r in rows)


def _plan(body: str, title: str = "测试计划"):
    tmp = tempfile.mkdtemp()
    p = Path(tmp) / "plan.md"
    p.write_text(f"# {title}\n\n" + body, encoding="utf-8")
    return parse_plan(p)


def _any(errs: list[str], *needles: str) -> bool:
    return any(all(n in e for n in needles) for e in errs)


# ---------------------------------------------------------------- 解析


def test_parses_fault_section() -> None:
    print("\n故障策略节：三行按表头认列")
    plan = _plan(EXAMPLE)
    rows = parse_fault_rows(plan)
    expect(len(rows) == 3, f"解析出 3 行（实际 {len(rows)}）")
    expect([r.id for r in rows] == ["F1", "F2", "F3"],
           f"id 是 F1/F2/F3（实际 {[r.id for r in rows]}）")
    if len(rows) != 3:
        return
    expect(all(isinstance(r, FaultRow) for r in rows), "每行都是 FaultRow")
    expect(rows[0].inject == "http timeout",
           f"F1 的 inject（实际 {rows[0].inject!r}）")
    expect(rows[0].target == "billing.internal",
           f"F1 的 target（实际 {rows[0].target!r}）")
    expect(rows[0].expect == "降级为默认额度，不向上抛错",
           f"F1 的 expect（实际 {rows[0].expect!r}）")
    expect(rows[1].need_assert is True, "F2 的 need_assert 为 True")
    expect(rows[1].table == "refresh_token",
           f"F2 的 table（实际 {rows[1].table!r}）")
    expect(rows[1].residual == "count",
           f"F2 的 residual（实际 {rows[1].residual!r}）")
    expect(rows[2].need_assert is False, "F3 的 need_assert 为 False")
    expect(rows[2].table == "" and rows[2].residual == "",
           f"F3 的 table/residual 都是空（实际 {rows[2].table!r}/{rows[2].residual!r}）")
    errs = fault_section_errors(plan)
    expect(errs == [], f"合规节零报红（实际 {errs}）")


def test_need_assert_accepts_yes_and_true() -> None:
    print("\n需要断言：是 / yes / true / y / 需要 / 1 视为 True；否 / no / 空 视为 False")
    plan = _plan(_section([
        "| F1 | http timeout | a.example.com | 降级 | 是 | | |",
        "| F2 | http timeout | a.example.com | 降级 | yes | | |",
        "| F3 | http timeout | a.example.com | 降级 | TRUE | | |",
        "| F4 | http timeout | a.example.com | 降级 | 否 | | |",
        "| F5 | http timeout | a.example.com | 降级 |  | | |",
        "| F6 | http timeout | a.example.com | 降级 | Y | | |",
        "| F7 | http timeout | a.example.com | 降级 | 需要 | | |",
        "| F8 | http timeout | a.example.com | 降级 | 1 | | |",
    ]))
    got = [r.need_assert for r in parse_fault_rows(plan)]
    expect(got == [True, True, True, False, False, True, True, True],
           f"need_assert 序列（实际 {got}）")
    expect(fault_section_errors(plan) == [],
           f"这些写法都不报红（实际 {fault_section_errors(plan)}）")


def test_unrecognized_need_assert_value_is_error() -> None:
    """I4：未识别的值必须报红 —— 静默当成 False 会**关掉**那条故障点的 5.4，
    而 5.4 的分母只数声明了的那几条，报出来的绿会夸大测过的东西。"""
    print("\n需要断言写认不出的值（zzz）：报红，不许静默通过")
    plan = _plan(_section([
        "| F1 | http timeout | a.example.com | 降级 | 是 | | |",
        "| F2 | http timeout | a.example.com | 降级 | zzz | | |",
    ]))
    errs = fault_section_errors(plan)
    expect(_any(errs, "F2", "需要断言"),
           f"报红点名 F2 的需要断言列（实际 {errs}）")
    expect(not _any(errs, "F1", "需要断言"),
           f"写对了的那一行不报红（实际 {errs}）")
    expect([r.need_assert for r in parse_fault_rows(plan)] == [True, False],
           "解析仍按 False 走（判据不会因此崩，但计划核对会拦住）")


def test_prose_section_before_table_section() -> None:
    """I3：关键词命中好几节时挑第一个**确实含表格**的。

    `## 健壮性目标`（散文）+ `## 故障策略`（表）是文档化的常见形态（workflow.md 就
    宣传了这个关键词集）。只认第一节会拿散文去解析 ⇒ 报一条点名错误章节的
    「写了节但没数据行」，真正的故障点整节消失，三条实测判据全部未实测。
    """
    print("\n先散文后表格：## 健壮性目标 不该遮蔽 ## 故障策略 的真表")
    plan = _plan("## 健壮性目标\n\n"
                 "本模块要求在依赖不可用时降级，不许抛错。\n\n"
                 + _section([
                     "| F1 | http timeout | billing.internal | 降级为默认额度 | 是 | | |",
                 ]))
    rows = parse_fault_rows(plan)
    expect([r.id for r in rows] == ["F1"],
           f"解析出真表里的 F1（实际 {[r.id for r in rows]}）")
    expect(fault_section_errors(plan) == [],
           f"零报红（实际 {fault_section_errors(plan)}）")


def test_missing_section_returns_empty() -> None:
    print("\n没有故障策略节：不报错，全部判未实测")
    plan = _plan("## 不变式\n\n"
                 "| 编号 | 不变式 | 钉在哪 |\n| --- | --- | --- |\n"
                 "| I1 | 空值当默认值 | src/a.test.ts:1 |\n")
    expect(parse_fault_rows(plan) == [], "parse_fault_rows 返回 []")
    expect(fault_section_errors(plan) == [],
           f"fault_section_errors 返回 []（实际 {fault_section_errors(plan)}）")


def test_document_title_with_keyword_is_not_a_section() -> None:
    print("\n一级文档标题带关键词（req_plan new 的模板）：不是故障策略节")
    title = "测试计划：robustness-fault-injection"
    plan = _plan("## 不变式\n\n"
                 "| 编号 | 不变式 | 钉在哪 |\n| --- | --- | --- |\n"
                 "| I1 | 空值当默认值 | src/a.test.ts:1 |\n", title=title)
    expect(fault_section_errors(plan) == [],
           f"没有故障策略节 ⇒ 零报红（实际 {fault_section_errors(plan)}）")
    expect(parse_fault_rows(plan) == [], "不产出故障行")

    print("\n同一标题外加写好的 `## 故障策略` 节：真节不被文档标题遮蔽")
    plan2 = _plan("## 不变式\n\n"
                  "| 编号 | 不变式 | 钉在哪 |\n| --- | --- | --- |\n"
                  "| I1 | 空值当默认值 | src/a.test.ts:1 |\n\n"
                  + _section([
                      "| F1 | http timeout | billing.internal | 降级为默认额度 | 是 | | |",
                  ]), title=title)
    rows = parse_fault_rows(plan2)
    expect(len(rows) == 1, f"解析出 1 行（实际 {len(rows)}）")
    expect([r.id for r in rows] == ["F1"], f"id 是 F1（实际 {[r.id for r in rows]}）")
    expect(fault_section_errors(plan2) == [],
           f"零报红（实际 {fault_section_errors(plan2)}）")


def test_section_without_data_rows_is_error() -> None:
    print("\n写了节但没数据行：报红")
    plan = _plan("## 故障策略\n\n" + HEADER)
    errs = fault_section_errors(plan)
    expect(parse_fault_rows(plan) == [], "parse_fault_rows 返回 []")
    expect(_any(errs, "写了节但没数据行"),
           f"报红点名「写了节但没数据行」（实际 {errs}）")


def test_header_only_section_reports_no_data_rows_only() -> None:
    print("\n只有标题与表头、确实没数据行：只报「没数据行」，不报表头那条")
    plan = _plan("## 故障策略\n\n" + HEADER)
    errs = fault_section_errors(plan)
    expect(_any(errs, "没数据行"), f"报的是没数据行那条（实际 {errs}）")
    expect(not _any(errs, "表头"), f"不出现表头那条（实际 {errs}）")


def test_unrecognizable_header_is_its_own_error() -> None:
    print("\n有数据行但表头写错：独立报「表头认不出」并列出期望列名")
    plan = _plan("## 故障策略\n\n"
                 "| 编号 | 方式 | 目标 | 行为 |\n"
                 "| --- | --- | --- | --- |\n"
                 "| F1 | http timeout | a.example.com | 降级 |\n")
    errs = fault_section_errors(plan)
    expect(_any(errs, "表头"), f"报红点名表头（实际 {errs}）")
    hits = [n for n in ("故障点 id", "注入方式", "target", "期望行为")
            if any(n in e for e in errs)]
    expect(len(hits) >= 2, f"文案列出期望列名（命中 {hits}）")
    expect(not _any(errs, "没数据行"), "不误报成「没数据行」")
    expect(parse_fault_rows(plan) == [], "认不出列 ⇒ 不产出半截行")

    print("\n手写表漏了表头（有数据行）：同样报「表头认不出」")
    plan2 = _plan("## 故障策略\n\n"
                  "| F1 | http timeout | a.example.com | 降级 | 是 | | |\n")
    errs2 = fault_section_errors(plan2)
    expect(_any(errs2, "表头"), f"漏表头也报「表头认不出」（实际 {errs2}）")
    expect(not _any(errs2, "没数据行"), "有数据行 ⇒ 不报「没数据行」")


def test_separator_after_data_row_does_not_silently_drop() -> None:
    print("\n数据行在前、分隔行在后（畸形 markdown）：不静默丢行")
    plan = _plan("## 故障策略\n\n"
                 "| F1 | http timeout | a.example.com | 降级 | 是 | | |\n"
                 "| --- | --- | --- | --- | --- | --- | --- |\n"
                 "| F2 | db query_failed | 5432 | 回滚 | 否 | | |\n")
    rows = parse_fault_rows(plan)
    errs = fault_section_errors(plan)
    expect(len(rows) == 2 or bool(errs),
           f"两行都解析出来，或给一条明确的报红（rows={len(rows)} errs={errs}）")
    expect(not (len(rows) < 2 and not errs),
           f"不是静默丢行（rows={len(rows)} errs={errs}）")

    print("\n数据行后空一行再跟分隔行：有数据行 ⇒ 不误报「没数据行」")
    plan2 = _plan("## 故障策略\n\n"
                  "| F1 | http timeout | a.example.com | 降级 | 是 | | |\n"
                  "\n"
                  "| --- | --- | --- | --- | --- | --- | --- |\n")
    errs2 = fault_section_errors(plan2)
    expect(_any(errs2, "表头"), f"报的是表头那条（实际 {errs2}）")
    expect(not _any(errs2, "没数据行"),
           f"有数据行 ⇒ 不报「没数据行」（实际 {errs2}）")


def test_blank_line_separates_two_tables() -> None:
    print("\n两张用空行隔开的表：第二张不并进第一张，且丢行要报红")
    plan = _plan("## 故障策略\n\n" + HEADER
                 + "| F1 | http timeout | a.example.com | 降级 | 是 | | |\n"
                 + "\n"
                 + "| 编号 | 说明 |\n| --- | --- |\n| 备注 | 与故障无关 |\n")
    rows = parse_fault_rows(plan)
    expect([r.id for r in rows] == ["F1"],
           f"只解析第一张表的 F1（实际 {[r.id for r in rows]}）")
    errs = fault_section_errors(plan)
    expect(_any(errs, "中断"), f"第二张表被丢掉要报红（实际 {errs}）")
    expect(_any(errs, "还有 2 行"), f"点名丢掉的行数（实际 {errs}）")


def test_blank_line_between_data_rows_is_reported() -> None:
    print("\n数据行之间夹空行：后面的行不能静默消失")
    plan = _plan("## 故障策略\n\n" + HEADER
                 + "| F1 | http timeout | a.example.com | 降级 | 是 | | |\n"
                 + "\n"
                 + "| F2 | db query_failed | 5432 | 回滚 | 否 | | |\n")
    errs = fault_section_errors(plan)
    expect(bool(errs), f"报红非空（实际 {errs}）")
    expect(_any(errs, "中断"), f"点名表格中断（实际 {errs}）")
    expect(_any(errs, "还有 1 行"), f"点名后面还有 1 行（实际 {errs}）")
    expect(_any(errs, "解析出 1 行"), f"点名只解析出 1 行（实际 {errs}）")
    expect([r.id for r in parse_fault_rows(plan)] == ["F1"],
           f"解析出的仍是 F1（实际 {[r.id for r in parse_fault_rows(plan)]}）")

    print("\n空行是节内容的自然结尾（后面没有表格行）：不报这条红")
    plan2 = _plan("## 故障策略\n\n" + HEADER
                  + "| F1 | http timeout | a.example.com | 降级 | 是 | | |\n"
                  + "\n")
    errs2 = fault_section_errors(plan2)
    expect(not _any(errs2, "中断"), f"正常结尾不报中断（实际 {errs2}）")
    expect(errs2 == [], f"零报红（实际 {errs2}）")

    print("\n回归：表头与数据行之间夹空行仍报「表头认不出」")
    plan3 = _plan("## 故障策略\n\n"
                  "| 编号 | 方式 | 目标 | 行为 |\n"
                  "\n"
                  "| --- | --- | --- | --- |\n"
                  "| F1 | http timeout | a.example.com | 降级 |\n")
    errs3 = fault_section_errors(plan3)
    expect(_any(errs3, "表头"), f"报的是表头那条（实际 {errs3}）")


def test_residual_keywords_are_case_insensitive() -> None:
    print("\n残留判定关键字大小写不敏感：Count / COLUMN:… 都收")
    plan = _plan(_section([
        "| F1 | db query_failed | 5432 | 回滚 | 是 | refresh_token | Count |",
        "| F2 | db query_failed | 5432 | 回滚 | 是 | refresh_token "
        "| COLUMN:status=a,b |",
    ]))
    errs = fault_section_errors(plan)
    expect(not _any(errs, "格式不认识"), f"不报格式不认识（实际 {errs}）")
    expect(errs == [], f"零报红（实际 {errs}）")
    expect([r.residual for r in parse_fault_rows(plan)]
           == ["Count", "COLUMN:status=a,b"],
           f"residual 原样保留（实际 {[r.residual for r in parse_fault_rows(plan)]}）")


def test_placeholder_rows_are_not_data() -> None:
    print("\n模板占位行不算数据行")
    plan = _plan(_section([
        "| <待填> | <待填> | <待填> | <待填> | <待填> | <待填> | <待填> |",
    ]))
    expect(parse_fault_rows(plan) == [], "占位行被跳过")
    expect(_any(fault_section_errors(plan), "写了节但没数据行"),
           "只剩占位行 ⇒ 报红没数据行")


def test_section_inside_code_fence_is_ignored() -> None:
    print("\n代码围栏里的示例表不是真数据")
    plan = _plan("## 说明\n\n```markdown\n" + EXAMPLE + "```\n")
    expect(parse_fault_rows(plan) == [], "围栏里的节被跳过")
    expect(fault_section_errors(plan) == [], "围栏里的节不报红")


# ---------------------------------------------------------------- 报红


def test_duplicate_id_is_error() -> None:
    print("\n故障点 id 重复：报红")
    plan = _plan(_section([
        "| F1 | http timeout | a.example.com | 降级 | 是 | | |",
        "| F1 | db query_failed | 5432 | 回滚 | 否 | | |",
    ]))
    errs = fault_section_errors(plan)
    expect(_any(errs, "F1", "重复"),
           f"报红点名重复的 id（实际 {errs}）")


def test_empty_expect_is_error() -> None:
    print("\n期望行为为空：报红")
    plan = _plan(_section([
        "| F1 | http timeout | a.example.com | | 是 | | |",
    ]))
    errs = fault_section_errors(plan)
    expect(_any(errs, "F1", "expect"),
           f"报红点名 F1 的 expect 列（实际 {errs}）")


def test_bad_target_is_error() -> None:
    print("\ntarget 不合法：报红（复用 validate_target）")
    plan = _plan(_section([
        "| F1 | http timeout | *.example.com | 降级 | 是 | | |",
    ]))
    errs = fault_section_errors(plan)
    expect(_any(errs, "F1", "target"),
           f"报红点名 F1 的 target 列（实际 {errs}）")


def test_huge_db_target_does_not_crash() -> None:
    print("\n超长 db target：validate_target 抛异常也要变成一行报红")
    plan = _plan(_section([
        f"| F1 | db query_failed | {'9' * 5000} | 回滚 | 是 | | |",
    ]))
    try:
        errs = fault_section_errors(plan)
    except Exception as e:  # noqa: BLE001
        expect(False, f"fault_section_errors 抛了异常：{type(e).__name__}: {e}")
        return
    expect(_any(errs, "F1", "target"),
           f"报红点名 F1 的 target 列（实际 {errs}）")


def test_residual_without_table_is_error() -> None:
    print("\n残留判定填了但检查状态表空着：报红")
    plan = _plan(_section([
        "| F1 | db query_failed | 5432 | 回滚 | 是 | | count |",
    ]))
    errs = fault_section_errors(plan)
    expect(_any(errs, "F1", "残留判定"),
           f"报红点名 F1 的残留判定列（实际 {errs}）")


def test_table_without_residual_is_error() -> None:
    print("\n检查状态表填了但残留判定空着：报红")
    plan = _plan(_section([
        "| F1 | db query_failed | 5432 | 回滚 | 是 | refresh_token | |",
    ]))
    errs = fault_section_errors(plan)
    expect(_any(errs, "F1", "残留判定"),
           f"报红点名 F1 的残留判定列（实际 {errs}）")


def test_bad_residual_format_is_error() -> None:
    print("\n残留判定格式不认识：报红")
    plan = _plan(_section([
        "| F1 | db query_failed | 5432 | 回滚 | 是 | refresh_token | rows |",
    ]))
    errs = fault_section_errors(plan)
    expect(_any(errs, "格式不认识"),
           f"报红点名格式不认识（实际 {errs}）")


def test_column_residual_format_is_accepted() -> None:
    print("\ncolumn:<列>=<值集合> 是合法的残留判定")
    plan = _plan(_section([
        "| F1 | db query_failed | 5432 | 回滚 | 是 | refresh_token "
        "| column:status=pending,writing |",
    ]))
    errs = fault_section_errors(plan)
    expect(errs == [], f"column: 形态不报红（实际 {errs}）")
    rows = parse_fault_rows(plan)
    expect(rows and rows[0].residual == "column:status=pending,writing",
           f"residual 原样保留（实际 {rows[0].residual if rows else None!r}）")


# ---------------------------------------------------------------- 节识别


def test_fault_heading_is_its_own_kind() -> None:
    print("\n标题识别：「故障策略」只命中 fault 类，不混节")
    plan = _plan(EXAMPLE)
    expect("fault" in plan.sections, "fault 类被认出来")
    expect(plan.mixed_sections == [],
           f"「故障策略」不混节（实际 {plan.mixed_sections}）")


def test_covering_in_the_title_mixes_sections() -> None:
    print("\n「故障覆盖策略」同时命中 matrix 与 fault ⇒ 混节报红")
    plan = _plan(EXAMPLE.replace("## 故障策略", "## 故障覆盖策略"))
    expect(len(plan.mixed_sections) == 1,
           f"混节被记下来（实际 {plan.mixed_sections}）")


def test_default_heading_is_not_a_fault_section() -> None:
    print("\n「Default」里的 fault 不该把普通标题认成故障节")
    plan = _plan("## Default 行为\n\n"
                 "| 编号 | 不变式 | 钉在哪 |\n| --- | --- | --- |\n"
                 "| I1 | 空值当默认值 | src/a.test.ts:1 |\n")
    expect("fault" not in plan.sections, "Default 标题没被认成 fault")
    expect(parse_fault_rows(plan) == [], "没有故障行")


# ---------------------------------------------------------------- 桥接


def test_rows_bridge_into_compile_spec() -> None:
    print("\nFaultRow 的字段名与 compile_spec 吃的键名一致")
    plan = _plan(EXAMPLE)
    rows = parse_fault_rows(plan)
    dicts = [asdict(r) for r in rows]
    expect(all({"id", "inject", "target", "expect"} <= set(d) for d in dicts),
           f"四个键都在（实际 {sorted(dicts[0]) if dicts else None}）")
    specs, errs = compile_spec(dicts)
    expect(errs == [], f"compile_spec 零报红（实际 {errs}）")
    expect([s.id for s in specs] == ["F1", "F2", "F3"],
           f"编译出三条规格（实际 {[s.id for s in specs]}）")
    expect([(s.kind, s.mode) for s in specs]
           == [("http", "timeout"), ("db", "query_failed"),
               ("file", "write_failed")],
           f"kind/mode 拆对（实际 {[(s.kind, s.mode) for s in specs]}）")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    test_parses_fault_section()
    test_need_assert_accepts_yes_and_true()
    test_unrecognized_need_assert_value_is_error()
    test_prose_section_before_table_section()
    test_missing_section_returns_empty()
    test_document_title_with_keyword_is_not_a_section()
    test_section_without_data_rows_is_error()
    test_header_only_section_reports_no_data_rows_only()
    test_unrecognizable_header_is_its_own_error()
    test_separator_after_data_row_does_not_silently_drop()
    test_blank_line_separates_two_tables()
    test_blank_line_between_data_rows_is_reported()
    test_residual_keywords_are_case_insensitive()
    test_placeholder_rows_are_not_data()
    test_section_inside_code_fence_is_ignored()
    test_duplicate_id_is_error()
    test_empty_expect_is_error()
    test_bad_target_is_error()
    test_huge_db_target_does_not_crash()
    test_residual_without_table_is_error()
    test_table_without_residual_is_error()
    test_bad_residual_format_is_error()
    test_column_residual_format_is_accepted()
    test_fault_heading_is_its_own_kind()
    test_covering_in_the_title_mixes_sections()
    test_default_heading_is_not_a_fault_section()
    test_rows_bridge_into_compile_spec()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
