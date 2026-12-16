---
name: attest-new
description: "生成需求测试计划骨架 —— 扫目标模块的存储清单、已有 helper、测试车道、判定点，产出一份待填的计划。用法：/attest-new <需求名> [--repo <仓库根>] [--module <子路径>]"
argument-hint: "<需求名> [--repo <仓库根>] [--module <子路径>]"
---

# /attest-new

为一条需求生成**测试计划骨架**：扫目标模块，产出待填的计划文件。

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/req_plan.py" new <需求名> \
  --repo <仓库根> --module <子路径> [--out <输出路径>]
```

默认写到 `<仓库根>/docs/<需求名>-test-plan.md`。

## 骨架里有什么

工具已经替你扫好了，**先读这些再动手填**：

- **存储清单** —— 这个模块碰了哪些存储（PG / 派生层 / 对象存储…）。跨存储才需要写
  「数据一致性」节。
- **已有 helper** —— 模块里已经导出了什么。**先复用，别新建。**
- **测试车道** —— 仓库里已经有哪些测试脚本、跑的是哪条命令。
- **判定点** —— 从源码反推出的高危判定点（机器推导）。

## 接下来

骨架里带 `<待填>` 的地方是**要你判断的部分**，工具替不了：

1. **派生不变式** —— 从需求里抽出「这条需求必须永远成立的性质」。这一步**没有工具
   能替你做**，只能读需求。
2. **每条不变式钉到真实存在的用例**（`文件::用例名`）。
3. **覆盖矩阵** —— 边界 / 错误 / 并发 / 重试 / 降级 / 隔离各一行。
4. **「确认」节** —— 谁确认过、什么时候、依据是什么（模型的确认也是一条可追溯记录）。

然后：

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

# 把维度表换成判定点粒度
python3 "$SKILL_DIR/scripts/req_plan.py" upgrade <计划文件> --repo <仓库根>

# 批量认领判定点
python3 "$SKILL_DIR/scripts/req_plan.py" assign <计划文件> --repo <仓库根>

# 生成测试骨架（断言留 TODO —— 期望值只有读过需求的人知道）
python3 "$SKILL_DIR/scripts/req_plan.py" scaffold <计划文件> --repo <仓库根>

# 核对每一个钉
python3 "$SKILL_DIR/scripts/req_plan.py" check <计划文件> --repo <仓库根>
```

或直接用 `/attest-plan` 走完这条链。

## 相关命令

- `/attest-plan` —— 计划的全流程
- `/attest-scaffold` —— 只生成测试骨架
- `/attest-check` —— 只核对钉
