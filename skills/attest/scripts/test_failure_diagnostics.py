#!/usr/bin/env python3
"""regression: the failure-diagnostics criterion (readiness).

A senior test engineer reads a failure report and expects to see what was
expected and what actually happened. attest printed "N cases failed" with the
case names and nothing else, so locating the defect meant reading the source.

These assertions pin the new criterion's contract:

  1. every failure carries expected vs actual -> pass
  2. some failure does not                   -> warn (advisory, not blocking)
  3. nothing failed                          -> untested, never pass

Run standalone:
    python3 scripts/test_failure_diagnostics.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import readiness  # noqa: E402

FAILURES: list[str] = []
TMPDIRS: list[Path] = []


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(p)
    return p


def main() -> int:
    print("failure-diagnostics criterion: verdict contract")

    # 1. every failure carries the difference -> pass
    print("\ncase 1: failures carry expected vs actual")
    c = readiness.check_failure_diagnostics([
        "calc.test.ts: add works | 3 == 99",
        "calc.test.ts: sub works | Expected: 1, Actual: 2",
    ])
    expect(c.status == "pass", f"detailed failures -> pass (got {c.status})")
    expect(c.evidence_kind == "executed",
           "it is a measured criterion (the failures were really observed)")

    # 1b. an error type alone is enough to locate the failure
    print("\ncase 1b: an error type names the problem")
    c = readiness.check_failure_diagnostics([
        "api.test.ts: rejects null | TypeError: cannot read property 'id' of null",
    ])
    expect(c.status == "pass", f"an error type -> pass (got {c.status})")

    # 2. some failure carries no difference -> warn, and NOT blocking
    print("\ncase 2: a failure with no detail")
    c = readiness.check_failure_diagnostics([
        "calc.test.ts: add works | 3 == 99",
        "calc.test.ts: sub works | failed",
    ])
    expect(c.status == "warn", f"a vague failure -> warn (got {c.status})")
    expect(c.evidence_kind == "executed",
           "the failure was really observed, so it is a measured advisory")
    expect(any("sub works" in e for e in c.evidence),
           f"the vague failure is named ({c.evidence})")
    expect(bool(c.fix), "the advisory says how to fix it")

    # 3. nothing failed -> untested, never pass
    print("\ncase 3: nothing failed")
    c = readiness.check_failure_diagnostics([])
    expect(c.status == "untested",
           f"no failures is untested, not pass (got {c.status})")
    expect(c.evidence_kind == "untested",
           "no failures reports the untested evidence kind")

    # 4. the case name alone is not a diagnosis
    print("\ncase 4: a case name with no detail is not a diagnosis")
    c = readiness.check_failure_diagnostics(["calc.test.ts: add works"])
    expect(c.status == "warn", f"a bare case name -> warn (got {c.status})")

    # 5. 没跑过 ≠ 跑了没红 —— 「没有失败用例」这四个字留给「真的跑了且全绿」，
    #    压根没跑的时候说它，读者会把「没测」读成「测过了没问题」。
    print("\ncase 5: the lane never ran (no test files at all)")
    c = readiness.check_failure_diagnostics([], tests_found=False)
    expect(c.status == "untested",
           f"no test files is untested (got {c.status})")
    expect("没有找到任何测试文件" in c.detail,
           f"it says the lane never ran ({c.detail})")
    expect("没有失败用例" not in c.detail,
           f"it does not claim the suite ran green ({c.detail})")

    print("\ncase 5b: test files exist but the lane did not run")
    c = readiness.check_failure_diagnostics([], tests_found=True, tests_ran=False)
    expect(c.status == "untested",
           f"an unrun lane is untested (got {c.status})")
    expect("没跑起来" in c.detail,
           f"it says the lane did not run ({c.detail})")
    expect("没有失败用例" not in c.detail,
           f"it does not claim the suite ran green ({c.detail})")

    print()
    for d in TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    if FAILURES:
        print(f"{len(FAILURES)} failed:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
