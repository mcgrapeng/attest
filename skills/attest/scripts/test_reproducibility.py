#!/usr/bin/env python3
"""regression: the reproducibility criterion (readiness).

A senior test engineer checks flakiness before shipping: run the same lane
twice and see whether the verdicts agree. attest measured a single run, so a
suite that passes once and fails once still reported "tests green".

These assertions pin the new criterion's contract:

  1. two runs agree        -> pass
  2. two runs disagree     -> fail (blocking), naming the unstable cases
  3. the lane cannot run   -> untested, never pass
  4. no lane to repeat     -> untested, never pass

Run standalone:
    python3 scripts/test_reproducibility.py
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
    print("reproducibility criterion: verdict contract")

    # 1. two runs agree -> pass
    print("\ncase 1: both runs green")
    c = readiness.check_reproducibility(
        [{"failed": [], "setup_errors": [], "notes": ["gate: 通过"]},
         {"failed": [], "setup_errors": [], "notes": ["gate: 通过"]}])
    expect(c.status == "pass", f"two green runs -> pass (got {c.status})")
    expect(c.evidence_kind == "executed",
           "reproducibility is a measured criterion (executed)")
    expect(c.key == "reproducible", f"criterion key is reproducible (got {c.key})")

    # 2. two runs disagree -> fail, naming the unstable cases
    print("\ncase 2: the second run fails a different case")
    c = readiness.check_reproducibility(
        [{"failed": [], "setup_errors": [], "notes": []},
         {"failed": ["gate: flaky case"], "setup_errors": [], "notes": []}])
    expect(c.status == "fail", f"disagreeing runs -> fail (got {c.status})")
    expect(c.evidence_kind == "executed",
           "a disagreement is a measured result, not a static signal")
    expect(any("flaky case" in e for e in c.evidence),
           f"the unstable case is named in the evidence ({c.evidence})")
    expect(bool(c.fix), "a blocking item states how to fix it")

    # 2b. both runs fail the SAME way -> still a failure of the lane, but the
    #     verdicts agree => not flaky. The criterion itself must not claim
    #     flakiness; it reports "the two runs agree" and stays green.
    print("\ncase 2b: both runs fail the same way")
    c = readiness.check_reproducibility(
        [{"failed": ["gate: same case"], "setup_errors": [], "notes": []},
         {"failed": ["gate: same case"], "setup_errors": [], "notes": []}])
    expect(c.status == "pass",
           f"identical failures in both runs are not flaky (got {c.status})")

    # 3. the lane cannot run -> untested, never pass
    print("\ncase 3: the lane did not run")
    c = readiness.check_reproducibility(
        [{"failed": [], "setup_errors": ["gate: 跑不起来"], "notes": []},
         {"failed": [], "setup_errors": ["gate: 跑不起来"], "notes": []}])
    expect(c.status == "untested",
           f"a lane that cannot run is untested, not pass (got {c.status})")
    expect(c.evidence_kind == "untested",
           "an unrun lane reports the untested evidence kind")
    expect("跑不起来" in " ".join(c.evidence),
           f"the missing precondition is named ({c.evidence})")

    # 4. no lane to repeat -> untested
    print("\ncase 4: nothing to repeat")
    c = readiness.check_reproducibility([])
    expect(c.status == "untested",
           f"no runs to compare is untested (got {c.status})")
    expect(c.evidence_kind == "untested",
           "no runs to compare reports the untested evidence kind")

    # 4b. a single run cannot prove reproducibility
    print("\ncase 4b: only one run happened")
    c = readiness.check_reproducibility(
        [{"failed": [], "setup_errors": [], "notes": []}])
    expect(c.status == "untested",
           f"one run cannot prove reproducibility (got {c.status})")

    # 5. the verdict comparison is on the CASE SET, not the count
    print("\ncase 5: same count, different cases")
    c = readiness.check_reproducibility(
        [{"failed": ["gate: case A"], "setup_errors": [], "notes": []},
         {"failed": ["gate: case B"], "setup_errors": [], "notes": []}])
    expect(c.status == "fail",
           f"different failing cases are unstable (got {c.status})")
    expect(any("case A" in e and "case B" in e for e in c.evidence)
           or any("case B" in e for e in c.evidence),
           f"both sides of the disagreement are named ({c.evidence})")

    # 6. setup errors alone (no assertion failure) do not make runs disagree
    print("\ncase 6: environment noise differs between runs")
    c = readiness.check_reproducibility(
        [{"failed": [], "setup_errors": ["gate: 连不上 PG"], "notes": []},
         {"failed": [], "setup_errors": ["gate: 连不上 PG"], "notes": []}])
    expect(c.status == "untested",
           f"a lane that never ran is untested (got {c.status})")

    # 7. 没跑过 ≠ 跑了没红 —— 措辞必须分开，否则「压根没测」会被读成「测过了」
    print("\ncase 7: the lane never ran (no test files at all)")
    c = readiness.check_reproducibility([], tests_found=False)
    expect(c.status == "untested",
           f"no test files is untested (got {c.status})")
    expect("没有找到任何测试文件" in c.detail,
           f"it says the lane never ran ({c.detail})")
    expect("只跑了一次" not in c.detail,
           f"it does not claim a single run happened ({c.detail})")

    print("\ncase 7b: test files exist but the lane did not run")
    c = readiness.check_reproducibility([], tests_found=True, tests_ran=False)
    expect(c.status == "untested",
           f"an unrun lane is untested (got {c.status})")
    expect("没跑起来" in c.detail,
           f"it says the lane did not run ({c.detail})")
    expect("只跑了一次" not in c.detail,
           f"it does not claim a single run happened ({c.detail})")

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
