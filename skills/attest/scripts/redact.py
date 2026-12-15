"""报告层凭据脱敏 —— 一份实现，报告与 JSON 两处共用。

**为什么需要**：attest 把**失败用例的完整报错文本**放进报告的 `evidence`
（`readiness.py` 的 `check_tests_green` / `check_failure_diagnostics`）。
而 GitHub Action 会把整份报告贴成 **PR 评论**（默认开启）—— 那是一个
**会被持久化、被 GitHub 索引、可能公开**的载体。目标仓库的测试里写死的
`API_KEY` / 连接串 / `.env` 内容就这样以明文落进了公开评论。

设计上有两条**互相拉扯**的要求：

1. **失败详情要能看** —— `failure-diagnostics` 判据靠「期望值与实际值」判定，
   报告还得让人看出坏在哪。脱敏太狠，这条判据就废了。
2. **凭据不能外泄** —— 报告要给人看，但不该把凭据原样搬进会被持久化的载体。

所以脱敏**只针对凭据形态**，不针对普通文本：断言里的 `expected 99 got 1`
原样保留，`sk-live-XXXX`、`ghp_XXXX`、`AKIAXXXX`、`xoxb-XXXX`、私钥块、
`password=...` 这些换成 `<redacted:kind>`。

**脱敏发生在报告层**（`evidence` / `detail` 拼装处），不在
`readiness._failed_tests_detail` 内部 —— 后者的返回值还被
`check_failure_diagnostics` 用来判断「有没有带上期望值与实际值」，
那里要靠 `expected` / `actual` / `got` 这些词判定，脱敏不能碰它们。

**误伤的处理**：宁可漏脱（漏一个密钥只是报告里有明文），不可错脱
（把 `expected 99 got 1` 变成 `expected <redacted>` ⇒ 判据失真）。
所以只用**高置信度**的形态，不用「高熵串」那种启发式 —— 后者会把
普通的长标识符（模块名、路径）也吃掉，报告就没法读了。
`high_entropy` 那一档是**默认关的**，要显式开。
"""
from __future__ import annotations

import re

#: 脱敏后的占位符形态：`<redacted:kind>` —— 让人知道「这里原来是凭据」
#: 而不是「这里原来是空」，也让人知道是哪一类。
PLACEHOLDER = "<redacted:{kind}>"


#: 凭据形态 —— 每条是 (kind, 正则)。
#: 顺序有意义：先匹配更具体的（带前缀的），再退回通用的 `key=value`。
#: 每条都要求**明确的凭据标记**，不靠「看起来像随机串」来判断。
_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    # 私钥块 —— 整个块换掉（含 BEGIN/END 两行）
    ("private-key", re.compile(
        r"-----BEGIN[ A-Z0-9]*PRIVATE KEY-----.*?"
        r"-----END[ A-Z0-9]*PRIVATE KEY-----", re.S)),
    # OpenAI / Anthropic 风格的 key
    ("api-key", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b")),
    ("api-key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{16,}\b")),
    # GitHub token / PAT
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github-token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    # AWS access key id
    ("aws-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    # Slack token
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b")),
    # Google API key
    ("google-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35,}\b")),
    # Stripe key
    ("stripe-key", re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    # npm token
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{30,}\b")),
    # 带口令的连接串（postgres / mysql / redis / mongodb …）—— 整条换掉
    ("connection-string", re.compile(
        r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://"
        r"[^\s:@/]+:[^\s@/]+@[^\s/]+[^\s]*", re.I)),
    # 显式的「键 = 值」形态 —— 只认明确的凭据键名。
    # 值那一段**要求长得像凭据**（带引号，或含数字/分隔符）——
    # 否则「token: pending」「secret: expected」这类诊断用语会被吃掉，
    # 报告就没法看了。宁可漏脱，不可错脱。
    ("credential", re.compile(
        r"(?i)\b((?:password|passwd|pwd|secret|token|api[_-]?key|"
        r"access[_-]?key|auth[_-]?token|client[_-]?secret|"
        r"private[_-]?key|passphrase)\s*[:=]\s*)"
        r"(\"[^\"\n]{4,}\"|'[^'\n]{4,}'|"
        r"[^\s,;)\]}\"']{6,}(?=[.,;)\]}\s]|$))")),
    # 赋值形态：`const SECRET = "..."` / `API_KEY = '...'` —— 测试文件里
    # 写死凭据最常见的写法（值是带引号的字面量）。
    ("credential", re.compile(
        r"(?i)\b([A-Za-z_][A-Za-z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|"
        r"CREDENTIAL|API_?KEY|ACCESS_?KEY)[A-Za-z0-9_]*\s*[:=]\s*)"
        r"(\"[^\"\n]{4,}\"|'[^'\n]{4,}')")),
    # 形如 `Bearer <token>` / `Basic <base64>`
    ("bearer-token", re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._\-+/=]{12,}\b")),
)

#: **名字里就写着凭据字样**的标识符 —— 不管它出现在什么上下文里。
#:
#: 为什么单独一条：断言消息里最常见的写法是**内插**出来的裸值 ——
#: `assert.equal(a, 99, \`expected 99 got ${SECRET}\`)` ⇒ 报错文本里
#: 只有 `SUPER_SECRET_TOKEN_abc123` 这一个词，**没有 `key=` 的上下文**，
#: 「键 = 值」那条形态抓不到它。但它的**名字**（`SUPER_SECRET_TOKEN_…`）
#: 自己就写着 SECRET/TOKEN —— 这已经是高置信度的凭据信号。
#:
#: 门槛：长度 ≥ 12（短的像普通单词）、含分隔符或数字（像标识符不像单词）。
_CRED_NAME = re.compile(
    r"\b(?=[A-Za-z0-9_]{12,}\b)"
    r"(?=[A-Za-z0-9_]*\d)(?=[A-Za-z0-9_]*[_])"
    r"[A-Za-z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|"
    r"ACCESS_?KEY|PRIVATE_?KEY)[A-Za-z0-9_]*\b", re.I)

#: 不含数字、也不含分隔符的**纯单词**值不算凭据 —— 「secret: pending」不是凭据。
_PLAIN_WORD = re.compile(r"^[A-Za-z_][A-Za-z_ ]*$")


def redact(text: str, *, high_entropy: bool = False) -> str:
    """把一段文本里的凭据换成 `<redacted:kind>`。

    `high_entropy` 默认**关**：靠「随机串」猜的启发式会误伤普通的长标识符
    （模块名、绝对路径、base64 资源），报告就没法读了。要开它得显式开。
    """
    if not text:
        return text
    out = text
    for kind, rx in _PATTERNS:
        if kind == "credential":
            # 这一条要保留键名（那是诊断信息的一部分），只换值
            out = rx.sub(lambda m: _sub_credential(m), out)
        else:
            out = rx.sub(PLACEHOLDER.format(kind=kind), out)
    # 名字里写着凭据字样的标识符 —— 单独一条（它不需要「键 = 值」上下文）
    out = _CRED_NAME.sub(PLACEHOLDER.format(kind="credential"), out)
    if high_entropy:
        out = _redact_high_entropy(out)
    return out


def _sub_credential(m: re.Match) -> str:
    """换掉「键 = 值」里的值 —— 但纯单词的值不算凭据，放过。"""
    value = m.group(2)
    if not (value.startswith('"') or value.startswith("'")) \
            and _PLAIN_WORD.match(value):
        return m.group(0)
    return m.group(1) + PLACEHOLDER.format(kind="credential")


def _redact_high_entropy(text: str) -> str:
    """高熵串兜底（**默认关**）—— 长度够长且字符集够杂的 token 段。

    阈值故意定得高（≥32 字符 + 字符集基数 ≥ 14）：宁可漏，不可把
    `node_modules/@scope/some-long-package-name` 这类路径吃掉。
    """
    rx = re.compile(r"[A-Za-z0-9+/=_\-]{32,}")

    def sub(m: re.Match) -> str:
        s = m.group(0)
        if len(set(s)) < 14:
            return s
        if s.count("-") > 2 or s.count("_") > 2:
            return s          # 像包名/路径，不像 token
        return PLACEHOLDER.format(kind="high-entropy")

    return rx.sub(sub, text)


def redact_all(items: list[str], *, high_entropy: bool = False) -> list[str]:
    """逐条脱敏一组文本（报告的 evidence 列表）。"""
    return [redact(x, high_entropy=high_entropy) for x in items]


def count_redactions(before: str, after: str) -> int:
    """脱敏了几处 —— 报告头部要写明「已脱敏 N 处凭据」。

    靠占位符的出现次数算：脱敏前的文本里没有 `<redacted:`，脱敏后有。
    """
    return after.count("<redacted:") - before.count("<redacted:")
