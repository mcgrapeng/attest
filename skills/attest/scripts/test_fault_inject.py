#!/usr/bin/env python3
"""故障规格编译与观测日志解析的回归测试。

盯四件事：

1. **target 严格校验** —— 空、通配符、形态不对一律报红。严格 target 是注入
   方案的安全前提（补丁会被 npm、vitest 加载，只有精确匹配才注入）。
2. **编译报红要说清哪一列** —— id 重复、mode 不认识、expect 为空。
3. **规格 JSON 的形状钉死** —— `{"faults":[{id,kind,mode,target,after}]}`，
   补丁按这个形状读；形状不一致的后果是注入全部静默失效。
4. **日志解析不挑食** —— 坏行跳过、半行跳过、四类事件分对、并发写不丢事件。

    python3 skills/attest/scripts/test_fault_inject.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fault_inject import (  # noqa: E402
    ENV_LOG,
    ENV_SPEC,
    EVENTS,
    KINDS,
    MODES,
    FaultLog,
    FaultSpec,
    compile_spec,
    dump_spec,
    parse_log,
    validate_target,
)

FAILURES: list[str] = []


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def _write_log(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- target 校验


def test_validate_target_rejects_wildcard() -> None:
    print("\ntarget：空串 / 通配符 / 形态不对一律报红")
    expect(validate_target("http", "*.example.com") is not None,
           "http 的通配符报红")
    expect(validate_target("http", "billing?.internal") is not None,
           "http 的 ? 通配符报红")
    expect(validate_target("http", "") is not None, "空 target 报红")
    expect(validate_target("db", "abc") is not None, "db 要端口")
    expect(validate_target("file", "relative/path") is not None,
           "file 要绝对路径")
    expect(validate_target("http", "billing.internal") is None,
           "http 的主机名合规")
    expect(validate_target("db", "5432") is None, "db 的端口合规")
    expect(validate_target("file", "/var/lib/app/state") is None,
           "file 的绝对路径合规")


def test_validate_target_edges() -> None:
    print("\ntarget：边界（端口范围、主机名至少一个点、未知 kind）")
    expect(validate_target("db", "0") is not None, "端口 0 报红")
    expect(validate_target("db", "65536") is not None, "端口 65536 报红")
    expect(validate_target("db", "65535") is None, "端口 65535 合规")
    expect(validate_target("http", "localhost") is not None,
           "http 至少要有一个点")
    expect(validate_target("http", "billing-internal.local") is None,
           "带连字符的主机名合规")
    expect(validate_target("http", "billing internal") is not None,
           "主机名里有空格报红")
    expect(validate_target("smtp", "billing.internal") is not None,
           "未知的 kind 报红")


# ---------------------------------------------------------------- 规格编译


def test_compile_spec_reports_duplicate_id() -> None:
    print("\n编译：id 重复要报红，且点名 F1")
    rows = [{"id": "F1", "inject": "http timeout", "target": "a.internal", "expect": "x"},
            {"id": "F1", "inject": "db connect_refused", "target": "5432", "expect": "y"}]
    specs, errors = compile_spec(rows)
    dup = [e for e in errors if "F1" in e and "重复" in e]
    expect(len(dup) == 1, f"一条点名 F1 重复（实际 {errors!r}）")
    expect(len(specs) == 1 and specs[0].mode == "timeout",
           f"只留第一条 F1，后一条被排除（实际 {specs!r}）")


def test_compile_spec_rejects_unknown_mode() -> None:
    print("\n编译：不认识的 mode 要报红，且点名 mode")
    rows = [{"id": "F1", "inject": "http explode", "target": "a.internal", "expect": "x"}]
    specs, errors = compile_spec(rows)
    expect(any("F1" in e and "mode" in e for e in errors),
           f"errors 里点名 mode 不认识（实际 {errors!r}）")
    expect(not specs, f"不合规的行不进规格（实际 {specs!r}）")


def test_compile_spec_rejects_unknown_kind() -> None:
    print("\n编译：不认识的 kind 要报红")
    rows = [{"id": "F1", "inject": "smtp timeout", "target": "a.internal", "expect": "x"}]
    _specs, errors = compile_spec(rows)
    expect(any("kind" in e for e in errors),
           f"errors 里点名 kind 不认识（实际 {errors!r}）")


def test_compile_spec_reports_empty_columns() -> None:
    print("\n编译：id / target / expect 为空都要报红，并说清是哪一列")
    rows = [
        {"id": "", "inject": "http timeout", "target": "a.internal", "expect": "x"},
        {"id": "F2", "inject": "http timeout", "target": "", "expect": "x"},
        {"id": "F3", "inject": "http timeout", "target": "a.internal", "expect": " "},
    ]
    specs, errors = compile_spec(rows)
    expect(any("id 列" in e for e in errors), f"id 列为空报红（实际 {errors!r}）")
    expect(any("target 列" in e for e in errors), f"target 列为空报红（实际 {errors!r}）")
    expect(any("expect 列" in e for e in errors), f"expect 列为空报红（实际 {errors!r}）")
    expect(not specs, f"报红的行都不进规格（实际 {specs!r}）")


def test_compile_spec_rejects_bad_target() -> None:
    print("\n编译：target 不合规要报红（通配符不许进规格）")
    rows = [{"id": "F1", "inject": "http timeout", "target": "*.internal", "expect": "x"}]
    specs, errors = compile_spec(rows)
    expect(any("target" in e for e in errors), f"target 报错（实际 {errors!r}）")
    expect(not specs, f"不合规的行不进规格（实际 {specs!r}）")


def test_compile_spec_accepts_good_rows() -> None:
    print("\n编译：合规的行出一条规格，五种 kind/mode 组合都认")
    rows = [
        {"id": "F1", "inject": "http timeout", "target": "billing.internal", "expect": "x"},
        {"id": "F2", "inject": "http status_500", "target": "billing.internal", "expect": "x"},
        {"id": "F3", "inject": "http reset", "target": "billing.internal", "expect": "x"},
        {"id": "F4", "inject": "db connect_refused", "target": "5432", "expect": "x"},
        {"id": "F5", "inject": "db query_failed", "target": "5432", "expect": "x"},
        {"id": "F6", "inject": "file write_failed", "target": "/var/lib/app/state", "expect": "x"},
    ]
    specs, errors = compile_spec(rows)
    expect(not errors, f"没有报红（实际 {errors!r}）")
    expect([s.id for s in specs] == [f"F{i}" for i in range(1, 7)],
           f"六条规格都在（实际 {[s.id for s in specs]}）")
    if len(specs) == 6:
        expect((specs[0].kind, specs[0].mode) == ("http", "timeout"),
               f"kind/mode 拆对了（实际 {specs[0].kind} {specs[0].mode}）")
        expect(specs[0].target == "billing.internal", "target 原样保留")
        expect(specs[0].after == 0, "after 默认 0")


# ---------------------------------------------------------------- 规格 JSON


def test_dump_spec_pins_the_shape() -> None:
    print("\n规格 JSON：包装形状必须是 {\"faults\":[…]}，条目五键 —— 补丁按它读")
    specs = [FaultSpec(id="F1", kind="http", mode="timeout",
                       target="billing.internal", after=0)]
    data = json.loads(dump_spec(specs))
    expect(list(data.keys()) == ["faults"], f"顶层只有 faults（实际 {list(data.keys())}）")
    expect(isinstance(data.get("faults"), list) and len(data["faults"]) == 1,
           f"faults 是一条（实际 {data.get('faults')!r}）")
    entry = data["faults"][0] if data.get("faults") else {}
    expect(sorted(entry.keys()) == ["after", "id", "kind", "mode", "target"],
           f"条目五个键（实际 {sorted(entry.keys())}）")
    expect(entry == {"id": "F1", "kind": "http", "mode": "timeout",
                     "target": "billing.internal", "after": 0},
           f"条目内容对（实际 {entry}）")


def test_dump_spec_round_trips_through_compile() -> None:
    print("\n规格 JSON：dump 出来的内容能读回同一条规格（键名不会漂）")
    specs, errors = compile_spec([{"id": "F1", "inject": "http timeout",
                                    "target": "billing.internal", "expect": "x"}])
    expect(not errors, f"编译没报红（实际 {errors!r}）")
    data = json.loads(dump_spec(specs))
    entry = data["faults"][0]
    expect(FaultSpec(**entry) == specs[0],
           f"读回来的规格与原来一致（实际 {entry}）")


# ---------------------------------------------------------------- 日志解析


def test_parse_log_classifies_events() -> None:
    print("\n日志：四类事件分对")
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "fault.log"
        _write_log(path, [
            json.dumps({"event": "injected", "fault_id": "F1", "kind": "http",
                        "mode": "timeout", "target": "billing.internal"}),
            json.dumps({"event": "asserted", "fault_id": "F1",
                        "by": "src/auth/refresh.test.ts"}),
            json.dumps({"event": "unsupported", "fault_id": "F2",
                        "reason": "该依赖未被拦截：第三方 HTTP 客户端版本不匹配"}),
            json.dumps({"event": "error", "fault_id": "F3", "message": "补丁内部异常"}),
        ])
        log = parse_log(path)
    expect(log.injected == {"F1"}, f"injected == {{F1}}（实际 {log.injected}）")
    expect(log.asserted == {"F1"}, f"asserted == {{F1}}（实际 {log.asserted}）")
    expect(log.unsupported.get("F2"), f"unsupported[F2] 非空（实际 {log.unsupported}）")
    expect(log.errors.get("F3"), f"errors[F3] 非空（实际 {log.errors}）")
    expect("F1" not in log.unsupported and "F1" not in log.errors,
           "injected/asserted 不落进 unsupported/errors")


def test_parse_log_missing_file_returns_empty() -> None:
    print("\n日志：文件不存在 ⇒ 四个字段全空")
    with tempfile.TemporaryDirectory() as td:
        log = parse_log(Path(td) / "nope.log")
    expect(log.injected == set(), f"injected 空（实际 {log.injected}）")
    expect(log.asserted == set(), f"asserted 空（实际 {log.asserted}）")
    expect(log.unsupported == {}, f"unsupported 空（实际 {log.unsupported}）")
    expect(log.errors == {}, f"errors 空（实际 {log.errors}）")


def test_parse_log_tolerates_truncated_line() -> None:
    print("\n日志：最后一行写了一半 ⇒ 不抛异常，已解析的事件保留")
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "fault.log"
        good = json.dumps({"event": "injected", "fault_id": "F1"})
        path.write_text(good + "\n" + '{"event":"injected","fault_id":"F2"',
                        encoding="utf-8")
        log = parse_log(path)
    expect(log.injected == {"F1"}, f"截断行被跳过，好行还在（实际 {log.injected}）")


def test_parse_log_ignores_unknown_events() -> None:
    print("\n日志：不认识的事件类型与坏 JSON 一律忽略")
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "fault.log"
        _write_log(path, [
            json.dumps({"event": "injected", "fault_id": "F1"}),
            json.dumps({"event": "heartbeat", "fault_id": "F2"}),
            "{not json",
            json.dumps(["not", "an", "object"]),
            "",
            json.dumps({"event": "asserted", "fault_id": "F3"}),
        ])
        log = parse_log(path)
    expect(log.injected == {"F1"}, f"只有 injected 进集合（实际 {log.injected}）")
    expect(log.asserted == {"F3"}, f"asserted 也认（实际 {log.asserted}）")
    expect(log.unsupported == {} and log.errors == {},
           f"别的类型不进另外两张表（实际 {log.unsupported} / {log.errors}）")


def test_parse_log_many_events_from_concurrent_writers() -> None:
    print("\n并发写：8 个线程各写 200 条事件，事件不许丢")
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "fault.log"
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            def writer(t: int) -> None:
                for i in range(200):
                    line = json.dumps({"event": "injected",
                                       "fault_id": f"T{t}-{i}"}) + "\n"
                    os.write(fd, line.encode("utf-8"))
            threads = [threading.Thread(target=writer, args=(t,)) for t in range(8)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
        finally:
            os.close(fd)
        log = parse_log(path)
    expect(len(log.injected) == 1600, f"1600 条都在（实际 {len(log.injected)}）")


# ---------------------------------------------------------------- 常量与模型


def test_constants_and_models() -> None:
    print("\n常量与数据模型：与简报一致")
    expect(ENV_SPEC == "ATTEST_FAULT_SPEC", f"ENV_SPEC（实际 {ENV_SPEC}）")
    expect(ENV_LOG == "ATTEST_FAULT_LOG", f"ENV_LOG（实际 {ENV_LOG}）")
    expect(KINDS == ("http", "db", "file"), f"KINDS（实际 {KINDS}）")
    expect(MODES == {"http": ("timeout", "status_500", "reset"),
                     "db": ("connect_refused", "query_failed"),
                     "file": ("write_failed",)}, f"MODES（实际 {MODES}）")
    expect(EVENTS == ("injected", "asserted", "unsupported", "error"),
           f"EVENTS（实际 {EVENTS}）")
    log = FaultLog()
    expect((log.injected, log.asserted, log.unsupported, log.errors)
           == (set(), set(), {}, {}), "FaultLog 四个字段默认全空")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    test_validate_target_rejects_wildcard()
    test_validate_target_edges()
    test_compile_spec_reports_duplicate_id()
    test_compile_spec_rejects_unknown_mode()
    test_compile_spec_rejects_unknown_kind()
    test_compile_spec_reports_empty_columns()
    test_compile_spec_rejects_bad_target()
    test_compile_spec_accepts_good_rows()
    test_dump_spec_pins_the_shape()
    test_dump_spec_round_trips_through_compile()
    test_parse_log_classifies_events()
    test_parse_log_missing_file_returns_empty()
    test_parse_log_tolerates_truncated_line()
    test_parse_log_ignores_unknown_events()
    test_parse_log_many_events_from_concurrent_writers()
    test_constants_and_models()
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
