"""子进程环境白名单 —— 一份实现，四处共用。

`readiness` / `selfcheck` / `decision_points` / `mutation_check` 以前各写一份
`{k: v for k, v in os.environ.items() if ...}`。口径很快就漂了：
`readiness` 按文档去掉了 `NPM_`/`PNPM_`/`YARN_`/`PIP_`/`UV_` 前缀（它们带着
仓库凭据 —— npm token、pip index 里的密码 —— 进子进程），`mutation_check`
与 `decision_points` 却还留着 ⇒ 那两处的白名单形同虚设。

现在白名单只在这里定义一次；调用方只给**差异**（要清空的键、要追加的键），
不再各写一份筛选逻辑。
"""
from __future__ import annotations

import os

#: 精确放行 —— 与运行有关的变量，外加工具自己要的。
ALLOW_EXACT = frozenset({
    "PATH", "HOME", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TEMP", "TMP",
    "SHELL", "USER", "LOGNAME", "TERM", "SYSTEMROOT", "COMSPEC", "CI",
    "POSTGRES_URL", "DATABASE_URL", "MEMORY_ITEST",
    "MEMORY_RECONCILE_OUT_DIR", "REQ_PLAN_RECONCILE_OUT_DIR",
})

#: 前缀放行 —— **只放运行时配置，不放凭据**。
#: `NPM_`/`PNPM_`/`YARN_`/`PIP_`/`UV_` 不在这里：它们会带着仓库凭据
#: （`NPM_TOKEN`、`PIP_INDEX_URL` 里的密码、`UV_INDEX_SECRET_PASSWORD`）进子进程。
#: 仓库的 test 命令需要 npm/pip 配置时，用配置文件（.npmrc / pip.conf）而不是环境变量。
#:
#: **`NODE_` 前缀已经收窄成显式清单**（见 `NODE_ALLOW`）—— 2026-12-15 起
#: 不再按前缀放行。理由：`NODE_` 前缀下有 `NODE_OPTIONS`，而它是
#: **可执行代码的入口** —— `NODE_OPTIONS=--require <任意路径>` 会让
#: **每一个** node 子进程加载那个文件。父进程里带着它 ⇒ 目标仓库的
#: 每一个测试进程都会加载攻击者指定的代码（以 CI 权限执行）。
#: 故障车道自己会设 `NODE_OPTIONS`（追加补丁），所以它不需要继承父进程的。
ALLOW_PREFIX = ("LC_", "PYTHON")

#: `NODE_` 前缀里**逐个**放行的键 —— 不再按前缀放行。
#:
#: · `NODE_OPTIONS`：**不放行**（见上）。故障车道自己设它。
#: · `NODE_PATH`：node 的模块查找路径（运行时配置，要放行）。
#: · `NODE_ENV`：环境名（development / production / test）—— 仓库的 test
#:   命令常靠它切换行为（要放行；它不是凭据，也不能加载代码）。
#: · `NODE_NO_WARNINGS` / `NODE_DISABLE_COLORS`：输出控制（运行时配置）。
#: · `NODE_EXTRA_CA_CERTS`：自签 CA 的路径（运行时配置）—— 但它指向的
#:   文件在 HOME 下，子进程本来就能读 HOME，不算额外泄露。
#:
#: **不放行的**（除 `NODE_OPTIONS` 外）：
#: · `NODE_TLS_REJECT_UNAUTHORIZED=0` —— 它**关掉 TLS 证书校验**，
#:   继承它等于让子进程连任何服务器都不验证书（降级攻击面）。
#: · `NODE_AUTH_TOKEN` —— npm 的 registry token（拒绝名单上）。
#: · 其余一切 `NODE_*` —— 未知键一律不透传。
NODE_ALLOW = frozenset({
    "NODE_PATH", "NODE_ENV", "NODE_NO_WARNINGS", "NODE_DISABLE_COLORS",
    "NODE_EXTRA_CA_CERTS",
})

#: 命中前缀也**不**透传的凭据类变量。
#:
#: `NODE_AUTH_TOKEN`（npm 的 registry token）一直在这份拒绝名单上。
#: 现在前缀不再按前缀放行，这份名单**只剩显式放行 + 这份拒绝** ——
#: 任何 `NODE_` 开头但不在 `NODE_ALLOW` 里的键都**不透传**
#: （`NODE_SECRET_TOKEN` 这类自造凭据也就挡住了）。
DENY = frozenset({"NODE_AUTH_TOKEN"})


def child_env(extra: dict[str, str] | None = None, *,
              allow_exact=ALLOW_EXACT, allow_prefix=ALLOW_PREFIX, deny=DENY,
              node_allow=NODE_ALLOW,
              clear: tuple[str, ...] = ()) -> dict[str, str]:
    """按白名单组一份子进程环境。

    extra：追加/覆盖的键。clear：即使在白名单里也要置空的键
    （自检副本不该去连用户的库）。

    `NODE_` 前缀**不走前缀放行** —— 走 `node_allow` 这份显式清单。
    `NODE_OPTIONS` 是可执行代码的入口（`--require <路径>` ⇒ 每个 node
    子进程都加载那个文件），不能从父进程继承。
    """
    env: dict[str, str] = {}
    for k, v in os.environ.items():
        if k in deny:
            continue
        if k.startswith("NODE_"):
            if k in node_allow:
                env[k] = v
            continue
        if k in allow_exact or k.startswith(allow_prefix):
            env[k] = v
    env["PYTHONUTF8"] = "1"
    for k in clear:
        env[k] = ""
    if extra:
        for k, v in extra.items():
            if not isinstance(v, str):
                # subprocess 收到非字符串的值会抛一个看不懂的错 —— 在这儿说清
                raise TypeError(f"环境变量的值必须是字符串：{k}")
            env[k] = v
    return env
