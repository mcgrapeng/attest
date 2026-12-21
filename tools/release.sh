#!/usr/bin/env bash
# 发一个版本：打 tag、推 tag、更新浮动 major tag、发 GitHub release。
#
# 用法：
#   ./tools/release.sh <版本号>        # 例如 ./tools/release.sh v2.1.0
#
# 它做四件事：
#
#   1. 打版本 tag（基于当前 master 的 HEAD）
#   2. 推版本 tag
#   3. **更新浮动 major tag**（v2 → 这个版本）—— `.github/workflows/action-tag-check.yml`
#      里 `uses: mcgrapeng/attest@v2` 指向它，所以这一步不能漏
#   4. 创建 GitHub release（notes 取 CHANGELOG 里对应版本的那一节）
#
# **为什么第 3 步不能漏**：`uses:` 里不能用任何 context（实测：inputs / env /
# matrix 全部报 `Unrecognized named-value`）⇒ 引用必须是字面量 ⇒ 想让发版
# 不用改 workflow 文件，只能靠一个**浮动的 major tag**。它指向哪个版本，
# 只有这个脚本知道 —— 手工打 tag 忘了更新它，tag 验证就会验到旧版本。
#
# 幂等性：重复跑同一个版本号不会出错（tag 已存在时跳过并提示）。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

VERSION="${1:-}"
if [ -z "$VERSION" ]; then
  echo "用法: $0 <版本号>（例如 v2.1.0）" >&2
  exit 2
fi
if ! printf '%s' "$VERSION" | grep -qE '^v[0-9]+\.[0-9]+\.[0-9]+$'; then
  echo "版本号格式不对: $VERSION（要 vX.Y.Z）" >&2
  exit 2
fi

MAJOR="v${VERSION#v}"; MAJOR="${MAJOR%%.*}"

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [ "$BRANCH" != "master" ]; then
  echo "当前分支是 $BRANCH，不是 master —— 所有 tag 都基于 master 打" >&2
  exit 2
fi
if [ -n "$(git status --porcelain)" ]; then
  echo "工作区不干净，先提交或 stash" >&2
  exit 2
fi

# ── 版本号要跟 CHANGELOG 对得上 ──────────────────────────────────────
if ! grep -qE "^## \[${VERSION#v}\] " CHANGELOG.md; then
  echo "CHANGELOG.md 里没有 [${VERSION#v}] 这一节 —— 先写好再发" >&2
  exit 2
fi

# ── 1. 版本 tag ──────────────────────────────────────────────────────
if git rev-parse -q --verify "refs/tags/$VERSION" >/dev/null; then
  echo "tag $VERSION 已存在，跳过打 tag"
else
  git tag -a "$VERSION" -m "$VERSION —— $(grep -A1 -E "^## \[${VERSION#v}\] " CHANGELOG.md | tail -1 | sed 's/^\*\*//; s/\*\*$//')"
  echo "已打 tag $VERSION"
fi

# ── 2. 推版本 tag ────────────────────────────────────────────────────
git push origin "refs/tags/$VERSION"

# ── 3. 更新浮动 major tag ────────────────────────────────────────────
# 用 -f（强制移动）：浮动 tag 的**目的**就是指向最新版本，
# 它不是「保护」对象（保护的是版本 tag，那条线不动）。
git tag -f "$MAJOR" "$VERSION"
git push --force origin "refs/tags/$MAJOR"
echo "浮动 tag $MAJOR → $VERSION"

# ── 4. GitHub release ────────────────────────────────────────────────
NOTES="$(mktemp)"
trap 'rm -f "$NOTES"' EXIT
python3 - "$VERSION" "$NOTES" <<'PY'
import re, sys, pathlib
version, out = sys.argv[1], sys.argv[2]
# CHANGELOG 里的节标题是 `## [2.0.2] - 2026-12-22` —— **不带 v**。
# tag 名带 v（v2.0.2）。两边要对齐，否则找不到节。
version = version[1:] if version.startswith("v") else version
text = pathlib.Path("CHANGELOG.md").read_text()
m = re.search(rf"## \[{re.escape(version)}\].*?(?=\n## \[|\Z)", text, re.S)
if not m:
    sys.exit(f"CHANGELOG.md 里找不到 [{version}] 这一节")
body = m.group(0).split("\n", 1)[1].strip()
pathlib.Path(out).write_text(body)
PY

if gh release view "$VERSION" >/dev/null 2>&1; then
  echo "release $VERSION 已存在，只更新 notes"
  gh release edit "$VERSION" --notes-file "$NOTES"
else
  gh release create "$VERSION" --title "$VERSION" --notes-file "$NOTES"
  echo "已创建 release $VERSION"
fi

echo
echo "完成："
echo "  tag        $VERSION → $(git rev-parse --short "$VERSION^{commit}")"
echo "  浮动 tag   $MAJOR → $VERSION"
echo "  release    https://github.com/mcgrapeng/attest/releases/tag/$VERSION"
echo
echo "下一步：手动触发 tag 验证（push 触发会解析失败，2026-12-22 实测）"
echo "  gh workflow run action-tag-check.yml --ref master -f tag=$VERSION"
