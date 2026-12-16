---
name: attest-compare
description: "与上次对比 —— 哪些判据变好、变差、新暴露、信号丢了。判据是静态的，趋势才是日常要的东西。用法：/attest-compare <模块路径> [--repo <仓库根>] [--snapshot <快照文件>]"
argument-hint: "<模块路径> [--repo <仓库根>] [--snapshot <快照文件>]"
---

# /attest-compare

**这次改动，是让这个模块变好了还是变差了？**

一次运行的报告答不了这个 —— 它只说「现在怎么样」，不说「比上次」。这条命令
把两次运行摆在一起。

## 做什么

1. 定位 skill 目录：

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }
```

2. 跑对比。快照文件默认取 `<仓库根>/.attest/last.json`：

```bash
SNAP="${1:?用法：/attest-compare <模块路径> [--repo <仓库根>] [--snapshot <快照文件>]}"
REPO="."
while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO="$2"; shift 2 ;;
    --snapshot) SNAP="$2"; shift 2 ;;
    *) MODULE="$1"; shift ;;
  esac
done

python3 "$SKILL_DIR/scripts/readiness.py" "$MODULE" --repo "$REPO" \
  --compare "$SNAP"
```

3. **读「变差」那一栏 —— 那里才是要看的地方。**
   - `阻塞 → 未实测`：**问题还在，只是不再被看见**。看着像进步，实际是你不再看它了。
   - `静态信号 → 未实测`：这次没测到了（多半是这次没带 `--plan`，或依赖没装）。

4. **读「新暴露」那一栏** —— 那不是变差，是**测量开始工作了**。
   上次没给 `--plan`，这次给了，然后查出了问题 ⇒ 该做的是去修那个问题，
   不是去改代码。

5. **把这次的快照存下来**（下次对比要用）：

```bash
python3 "$SKILL_DIR/scripts/readiness.py" "$MODULE" --repo "$REPO" \
  --json > "$SNAP"
```

## 快照从哪来

`readiness.py --json` 的输出 —— 顶层 `checks` 数组，每条带 `key` / `status` /
`evidence_kind`。**不需要新增任何输出格式**，那个 JSON 本来就是每次都产出的。

快照文件读不了（不是合法 JSON、没有 `checks` 数组、文件不存在）⇒ 退出码 2，
错误信息会说是哪一步不对。

## 参数

- `<模块路径>` —— 必填，相对仓库根。
- `--repo <仓库根>` —— 可选，缺省当前目录。
- `--snapshot <快照文件>` —— 可选，缺省 `<仓库根>/.attest/last.json`。

## 相关命令

- `/attest-readiness` —— 单次判定
- `/attest-full` —— 全开档（判定 + 对比一起做更好）
