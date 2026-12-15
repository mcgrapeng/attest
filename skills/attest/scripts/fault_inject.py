#!/usr/bin/env python3
"""故障规格的编译与观测日志的解析 —— 故障注入的基础层。

两件事：

1. **编译规格**：计划里「故障策略」节的一行 ⇒ 一条 `FaultSpec`。
   target 在编译时严格校验（空、通配符、形态不对一律报红）—— 严格 target
   是环境变量注入方案的安全前提：补丁会被 npm、vitest 这些宿主加载，只有
   精确匹配才注入，否则会误伤宿主自己的网络请求。

2. **解析观测日志**：补丁把事件以 JSONL 追加写到 `ATTEST_FAULT_LOG`，
   这里读回来分成四类：`injected` / `asserted` / `unsupported` / `error`。
   坏行跳过、半行跳过 —— 进程被杀留下的半行不该让整份日志读不出来。

**钉死的形状**（后续任务按这个形状读；两边不一致的后果是补丁读不到规格、
全部注入静默失效）：

- 规格 JSON：`{"faults": [{"id", "kind", "mode", "target", "after"}, ...]}`
- 事件键名：`event`、`fault_id`、`reason`、`message`
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

#: 规格 JSON 写进哪个环境变量
ENV_SPEC = "ATTEST_FAULT_SPEC"
#: 观测日志（JSONL）写进哪个环境变量
ENV_LOG = "ATTEST_FAULT_LOG"

#: 故障种类全集
KINDS: tuple[str, ...] = ("http", "db", "file")

#: 每种 kind 允许的注入方式
MODES: dict[str, tuple[str, ...]] = {
    "http": ("timeout", "status_500", "reset"),
    "db": ("connect_refused", "query_failed"),
    "file": ("write_failed",),
}

#: 事件类型全集 —— 其他类型一律忽略
EVENTS: tuple[str, ...] = ("injected", "asserted", "unsupported", "error")

#: Node 注入补丁的文件名（与本模块同目录）
NODE_PATCH_NAME = "fault_patch_node.js"

#: Python 注入补丁的文件名（与本模块同目录）
PYTHON_PATCH_NAME = "fault_patch_python.py"

#: http 的 target 形态：字母、数字、点、连字符
_HOST_RE = re.compile(r"[A-Za-z0-9.-]+")
#: db 的 target 形态：纯 ASCII 数字
_PORT_RE = re.compile(r"[0-9]+")


@dataclass
class FaultSpec:
    """一个故障点。字段名就是规格 JSON 的键名。"""

    id: str
    kind: str
    mode: str
    target: str
    after: int = 0


@dataclass
class FaultLog:
    """一份观测日志的解析结果。

    `unsupported` / `errors` 的键是故障点 id；补丁自身出错而没有故障点 id
    时，键是空串（事件不会被丢，只是不归属到任何故障点）。
    """

    injected: set[str] = field(default_factory=set)
    asserted: set[str] = field(default_factory=set)
    unsupported: dict[str, str] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)


def node_patch_path() -> Path:
    """Node 注入补丁文件的绝对路径。

    调用方拿它拼 `NODE_OPTIONS=--require <path>` 挂进目标仓库的测试进程。
    """
    return Path(__file__).resolve().parent / NODE_PATCH_NAME


def python_patch_path() -> Path:
    """Python 注入补丁文件的绝对路径。

    调用方把它**复制**成临时目录里的 `sitecustomize.py`，再把该临时目录排在
    `PYTHONPATH` **最前面** —— 排在后面的话，目标仓库自己的 `sitecustomize.py`
    会把它盖掉，补丁静默失效。
    """
    return Path(__file__).resolve().parent / PYTHON_PATCH_NAME


def validate_target(kind: str, target: str) -> str | None:
    """target 合规返回 `None`，不合规返回一句中文错误。

    规则：空串报红；含 `*` 或 `?` 报红；`db` 必须是 1–65535 的端口号；
    `file` 必须是绝对路径；`http` 必须像主机名（只含字母、数字、点、连字符，
    且至少有一个点）。
    """
    if not target:
        return "target 为空"
    if "*" in target or "?" in target:
        return "target 含通配符（* 或 ?）"
    if kind == "db":
        if not _PORT_RE.fullmatch(target):
            return "target 不是端口号"
        if not 1 <= int(target) <= 65535:
            return "端口不在 1-65535 之间"
        return None
    if kind == "file":
        if not target.startswith("/"):
            return "target 不是绝对路径"
        # **文件系统根要报红** —— 前缀匹配下 `/` 命中**每一个**绝对路径
        # （`/etc/passwd`.startswith("/") 为真）⇒ 整条故障车道变成
        # 「任何写都失败」，判据全部失真。`//`、`/.` 规范化后也是根。
        if not os.path.normpath(target).rstrip("/"):
            return "target 是文件系统根（会匹配每一个绝对路径）"
        return None
    if kind == "http":
        if not _HOST_RE.fullmatch(target) or "." not in target:
            return "target 不是主机名形态"
        return None
    return f"未知的 kind：{kind}"


def compile_spec(rows: list[dict]) -> tuple[list[FaultSpec], list[str]]:
    """计划里的故障策略行 ⇒ (规格列表, 报红列表)。

    报红的行不进规格列表 —— 不合规的规格绝不交给注入器。报红文案写清
    是哪个故障点的哪一列。
    """
    specs: list[FaultSpec] = []
    errors: list[str] = []
    seen: set[str] = set()
    for i, row in enumerate(rows):
        fid = str(row.get("id") or "").strip()
        label = f"故障点 {fid}" if fid else f"第 {i + 1} 行"
        ok = True
        if not fid:
            errors.append(f"{label}：id 列为空")
            ok = False
        elif fid in seen:
            errors.append(f"{label}：id 与前面的故障点重复")
            ok = False
        seen.add(fid)

        raw_inject = str(row.get("inject") or "").strip()
        if raw_inject and len(raw_inject.split()) > 2:
            errors.append(f"{label}：inject 列只能有 kind 与 mode 两段"
                          f"（实际 {len(raw_inject.split())} 段）")
            ok = False
        kind, mode = _split_inject(row)
        if not kind:
            errors.append(f"{label}：inject 列为空（写法如 \"http timeout\"）")
            ok = False
        elif kind not in KINDS:
            errors.append(f"{label}：inject 列的 kind {kind!r} 不认识"
                          f"（可用：{'、'.join(KINDS)}）")
            ok = False
        elif mode not in MODES[kind]:
            errors.append(f"{label}：inject 列的 mode {mode!r} 不认识"
                          f"（{kind} 可用：{'、'.join(MODES[kind])}）")
            ok = False

        target = str(row.get("target") or "").strip()
        if not target:
            errors.append(f"{label}：target 列为空")
            ok = False
        elif kind in KINDS:
            bad = validate_target(kind, target)
            if bad:
                errors.append(f"{label}：target 列不合法 —— {bad}")
                ok = False

        if not str(row.get("expect") or "").strip():
            errors.append(f"{label}：expect 列为空（写不出期望就不是一条判据）")
            ok = False

        raw_after = row.get("after", 0)
        if raw_after is None or raw_after == "":
            after = 0
        else:
            try:
                after = int(raw_after)
            except (TypeError, ValueError):
                after = -1
        if after < 0:
            errors.append(f"{label}：after 列必须是非负整数")
            ok = False

        if ok:
            specs.append(FaultSpec(id=fid, kind=kind, mode=mode,
                                    target=target, after=after))
    return specs, errors


def dump_spec(specs: list[FaultSpec]) -> str:
    """规格列表 ⇒ `ATTEST_FAULT_SPEC` 的 JSON 文本。

    包装形状固定 `{"faults": [...]}`，条目固定五个键 —— 补丁按这个形状读。
    """
    return json.dumps({"faults": [asdict(s) for s in specs]}, ensure_ascii=False)


def parse_log(path: Path) -> FaultLog:
    """读观测日志（JSONL）⇒ 四类事件。文件不存在 ⇒ 全空。

    坏行与半行跳过（不抛异常）：进程被杀留下的半行不该让整份日志读不出来，
    已解析的事件要保留。
    """
    log = FaultLog()
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return log
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get("event") or "")
        if kind not in EVENTS:
            continue
        fid = str(ev.get("fault_id") or "")
        if kind == "injected":
            log.injected.add(fid)
        elif kind == "asserted":
            log.asserted.add(fid)
        elif kind == "unsupported":
            log.unsupported[fid] = str(ev.get("reason") or "")
        else:
            log.errors[fid] = str(ev.get("message") or "")
    return log


def _split_inject(row: dict) -> tuple[str, str]:
    """inject 列 ⇒ (kind, mode)。

    也接受已经拆开的 `kind` / `mode` 两列 —— 调用方（计划解析那层）手里
    可能是任一种形状，两边都收下比猜错强。
    """
    raw = str(row.get("inject") or "").strip()
    if raw:
        parts = raw.split()
        return (parts[0] if parts else ""), (parts[1] if len(parts) > 1 else "")
    return (str(row.get("kind") or "").strip(),
            str(row.get("mode") or "").strip())
