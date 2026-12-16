---
name: attest-plan
description: "需求测试计划的全流程 —— 生成骨架 → 派生不变式 → 升级到判定点粒度 → 认领判定点 → 生成测试骨架 → 核对每个钉。用法：/attest-plan <需求名> [--repo <仓库根>] [--module <子路径>]"
argument-hint: "<需求名> [--repo <仓库根>] [--module <子路径>]"
---

# /attest-plan

一条需求从零到一份可核对的测试计划，走完整条链。

## 流程

### 1. 生成骨架

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/req_plan.py" new <需求名> \
  --repo <仓库根> --module <子路径>
```

骨架已经扫好了：存储清单、已有 helper、测试车道、判定点。**先读这些**。

### 2. 派生不变式（这一步没有工具能替你做）

读需求，抽出「这条需求必须永远成立的性质」—— 每句「必须 / 不得 / 应该」、每个
「如果…就…」落一条。每条不变式钉到**真实存在的用例**（`文件::用例名`）。

同时填覆盖矩阵（边界 / 错误 / 并发 / 重试 / 降级 / 隔离各一行）和「确认」节
（谁确认过、什么时候、依据是什么——模型的确认也是一条可追溯的记录）。

### 3. 升级到判定点粒度

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/req_plan.py" upgrade <计划文件> --repo <仓库根>
```

维度表换成判定点表。归属留空 —— 哪个判定点归哪条不变式是判断，工具不代劳。

### 4. 认领判定点

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

# 先拉清单
python3 "$SKILL_DIR/scripts/req_plan.py" assign <计划文件> --repo <仓库根>
# 逐条判归属或写豁免理由，然后写回
python3 "$SKILL_DIR/scripts/req_plan.py" assign <计划文件> --repo <仓库根> --apply
```

高危判定点（空指针 / 越界 / 资源泄漏 / 并发竞争 / 事务边界）必须有归属或豁免理由。

### 5. 生成测试骨架

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/req_plan.py" scaffold <计划文件> --repo <仓库根>
```

**断言留 TODO** —— 期望值只有读过需求的人知道。生成完把断言填掉。

跨存储的模块另跑：

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/req_plan.py" reconcile <计划文件> --repo <仓库根>
python3 "$SKILL_DIR/scripts/req_plan.py" baseline  <计划文件> --repo <仓库根>
```

### 6. 核对每一个钉

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/req_plan.py" check <计划文件> --repo <仓库根>
```

红的都是真的：钉错了、落点不存在、维度没答。**不要改钉来骗过检查**。

### 7. 跑判定

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/readiness.py" <子路径> --repo <仓库根> --plan <计划文件>
```

## 相关命令

- `/attest-new` —— 只生成骨架
- `/attest-scaffold` —— 只生成测试骨架
- `/attest-check` —— 只核对钉
