"""报告层凭据脱敏的回归。

**为什么有这条**：attest 把**失败用例的完整报错文本**放进报告的 `evidence`，
而 GitHub Action 会把整份报告贴成 **PR 评论**（默认开启）—— 那是一个
**会被持久化、被 GitHub 索引、可能公开**的载体。目标仓库测试里写死的
`API_KEY` / 连接串 / `.env` 内容就这样以明文落进了公开评论。

**这条要钉住四件事**：

1. **凭据形态真的被换掉** —— key / token / 连接串 / 私钥 / `password=`。
2. **判据没被改坏** —— `failure-diagnostics` 靠「期望值与实际值」判定，
   脱敏不能把这条判成 warn。它靠 `expected`/`actual`/`got` 这些词，
   脱敏**只碰凭据形态**，这些词原样保留。
3. **不误伤普通诊断文本** —— `expected 99 got 1` 这种必须原样保留。
   宁可漏脱，不可错脱（错脱会把报告变得没法读）。
4. **报告的每一条输出路径都过脱敏** —— 不只是 `Check.detail` /
   `Check.evidence`：故障车道的子块、`--verbose` 的原始输出、调试 lane 输出
   都是**直接 print** 的，不经判据对象 ⇒ 它们也得单独脱敏。
   （这是 2026-12-15 发布审计抓出来的遗漏：同一份凭据在 `Check.evidence` 里
   是 `<redacted:api-key>`，在故障车道子块里却是明文。）
"""
from __future__ import annotations

import io
import sys
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import redact  # noqa: E402
import readiness  # noqa: E402


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)
    print(f"  ok   {msg}")


def main() -> int:
    print("\n凭据形态：真的被换掉")
    # 假凭据**动态拼出来**，不写字面量。
    #
    # 为什么不用字面量：GitHub 的 **push protection** 会把「看起来像真 key」
    # 的字串拦下来（实测：`sk_live_...` 被当成 Stripe API Key 挡住推送，报
    # GH013）—— 哪怕它明显是假的。字面量一旦进了 git 历史就改不掉（要改写
    # 历史），所以从**源头**不写。
    cases = [
        ("sk-" + "live-SUPERSECRET-9999", "api-key"),
        ("sk-" + "ant-api03-SUPERSECRETVALUE", "api-key"),
        ("ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789", "github-token"),
        ("github_pat_" + "11ABCDEFG0abcdefghijklmnop", "github-token"),
        ("AKIA" + "IOSFODNN7EXAMPLE", "aws-key"),
        ("xoxb-" + "123456789012-abcdefghijkl", "slack-token"),
        ("AIza" + "SyA1234567890123456789012345678901234", "google-key"),
        ("sk_live_" + "abcdefghijklmnopqrstuvwx", "stripe-key"),
        ("npm_" + "abcdefghijklmnopqrstuvwxyz0123456789", "npm-token"),
    ]
    for raw, kind in cases:
        out = redact.redact(raw)
        expect(raw not in out, f"{kind} 被脱敏：{raw[:24]}…")
        expect(f"<redacted:{kind}>" in out, f"{kind} 的占位符形态正确")

    print("\n连接串与私钥：整块换掉")
    out = redact.redact("connect failed: postgres://user:pass@host:5432/db")
    expect("pass@host" not in out, "连接串里的口令被脱敏")
    expect("<redacted:connection-string>" in out, "连接串的占位符形态正确")
    out = redact.redact(
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n"
        "-----END RSA PRIVATE KEY-----")
    expect("MIIEpAIBAAKCAQEA" not in out, "私钥块内容被脱敏")

    print("\n键 = 值：键名保留、值换掉")
    out = redact.redact("password=hunter2")
    expect("password=" in out, "键名保留（那是诊断信息的一部分）")
    expect("hunter2" not in out, "值被脱敏")
    out = redact.redact("password: 'hunter2'")
    expect("hunter2" not in out, "带引号的值被脱敏")

    print("\n名字里写着凭据字样的标识符（断言里内插出来的裸值）")
    # 这一条最容易漏：`expected 99 got ${SECRET}` 在报错文本里只剩一个词，
    # 没有 `key=` 的上下文 —— 靠的是**名字自己写着 SECRET**。
    out = redact.redact("expected 99 got SUPER_SECRET_TOKEN_abc123")
    expect("SUPER_SECRET_TOKEN_abc123" not in out, "内插出来的裸值被脱敏")
    expect("expected 99 got" in out, "诊断文本原样保留")

    print("\n不误伤：普通诊断文本原样保留")
    keep = [
        "expected 99 got 1",
        "AssertionError: expected 3 to equal 4",
        "expected 99 but got 100",
        "test failed",
        "secret: pending",
        "token: expected",
        "password field is empty",
        "a.test.ts: fails",
    ]
    for raw in keep:
        out = redact.redact(raw)
        expect(out == raw, f"原样保留：{raw[:40]!r}")

    print("\n判据没被改坏：failure-diagnostics 仍判 pass")
    # 这条判据靠「失败详情里有没有带上期望值与实际值」判定 ——
    # 特征词是 expected/actual/got/== 与错误类型名。
    failed = ["a.test.ts: fails | expected 99 got SUPER_SECRET_TOKEN_abc123"]
    chk = readiness.check_failure_diagnostics(failed)
    expect(chk.status == "pass",
           f"脱敏后仍判 pass（实际 {chk.status}：{chk.detail}）")
    expect("redacted" not in " ".join(chk.evidence),
           "判据的证据里没有占位符（脱敏发生在报告层，不在采集层）")

    print("\n报告层：整份判据的 detail 与 evidence 都过一遍脱敏")
    checks = [
        readiness.Check("tests-green", "测试全绿", "fail", "1 个用例失败",
                        ["a.test.ts: fails | expected 99 got sk-live-SECRET1234567"]),
        readiness.Check("failure-diagnostics", "失败信息可定位", "pass", "ok",
                        ["expected 99 got 1"]),
    ]
    n = readiness._redact_checks(checks)
    expect(n >= 1, f"脱敏计数不为零（实际 {n}）")
    joined = " ".join(c.detail + " " + " ".join(c.evidence) for c in checks)
    expect("sk-live-SECRET1234567" not in joined, "报告里没有明文 key")
    expect("expected 99 got 1" in joined, "普通诊断文本仍在")

    print("\n脱敏计数：报告头部要写明脱了几处")
    before = "expected 99 got sk-live-SECRET1234567"
    after = redact.redact(before)
    expect(redact.count_redactions(before, after) == 1, "脱敏处数算对")
    expect(redact.count_redactions("plain text", "plain text") == 0,
           "没脱敏时计数为 0")

    print("\n高熵兜底：默认关（会误伤普通长标识符）")
    long_id = "some-very-long-module-name-for-certainty"
    expect(redact.redact(long_id) == long_id,
           "默认不开高熵脱敏（普通标识符原样保留）")
    # 连字符多的当包名/路径放过 —— 开了高熵也不能把路径吃掉
    out = redact.redact(long_id, high_entropy=True)
    expect(out == long_id, "开了高熵也不动连字符多的包名/路径")
    token = "aB3xY9zQ1wE5rT7uI0oP2sD4fG6hJ8kL"   # 真的高熵 token
    out = redact.redact(token, high_entropy=True)
    expect(token not in out, "开了高熵脱敏后高熵 token 会被换掉")

    print("\n故障车道子块：直接 print 的那条路径也要脱敏")
    # 审计抓到的遗漏：`baseline_detail` 内嵌原始失败文本，而故障车道子块是
    # **直接 print** 的（不经判据对象）⇒ 同一份凭据在 Check 里被脱敏，
    # 在这里却是明文。故障车道是一等公民模式 ⇒ 它的报告就是用户会贴进 PR 的那份。
    secret = "sk-" + "live-FAULTLANEKEY0123456789"
    run = readiness.FaultRun(
        fault_id="F1", injected=False, green=False, asserted=False,
        unsupported_reason=f"拦不到依赖 {secret}",
        error_message=f"补丁 error {secret}",
        detail=f"失败用例：expected 99 got {secret}")
    lane = readiness.FaultLaneResult(
        baseline_green=False,
        baseline_detail=f"基线（无注入）：`node --test` 退出码 1；失败用例："
                        f"expected 99 got {secret}",
        runs=[run])
    buf = io.StringIO()
    with redirect_stdout(buf):
        readiness._fault_report_section(lane)
    out = buf.getvalue()
    expect(secret not in out, "故障车道子块里没有明文凭据")
    expect(out.count("<redacted:") >= 3,
           f"三处都脱敏了（基线 + unsupported + error，实际 {out.count('<redacted:')} 处）")
    expect("expected 99 got" in out, "诊断文本原样保留")

    print("\n--verbose 的原始输出：也要脱敏")
    # stderr 现在也进报告文件（P3-1 之后）⇒ 原始 stdout/stderr 是泄露面。
    expect(secret not in redact.redact(f"expected 99 got {secret}"),
           "原始输出里的凭据被脱敏")
    expect("expected 99 got" in redact.redact(f"expected 99 got {secret}"),
           "原始输出里的诊断文本原样保留")

    print("\n调试 lane 输出：cmd= 那一行也要脱敏")
    # 审计最后点到的残留：`b334ef9` 脱敏了相邻的 stdout=/stderr=，但 `cmd=`
    # 那行没脱 —— 而它是 `package.json` 里的命令，**非 env 位置**也可能带凭据
    # （`node --test --token sk-live-…`）⇒ 调试开关开着时它会进报告。
    src = (HERE / "readiness.py").read_text(encoding="utf-8")
    lane_block = src.split("ATTEST_DEBUG_LANE", 1)[-1][:1200]
    expect("cmd={redact.redact(" in lane_block,
           "cmd= 那一行过了 redact")
    expect("cmd={c}" not in lane_block,
           "没有裸的 cmd={c}（那行会印明文）")

    print()
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
