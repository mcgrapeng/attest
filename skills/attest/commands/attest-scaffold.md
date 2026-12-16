---
name: attest-scaffold
description: "从需求测试计划生成测试骨架 —— 按覆盖矩阵与不变式产出测试文件与用例名，断言留 TODO（期望值只有读过需求的人知道）。用法：/attest-scaffold <计划文件> [--repo <仓库根>] [--out-dir <生成根>]"
argument-hint: "<计划文件> [--repo <仓库根>] [--out-dir <生成根>]"
---

# /attest-scaffold

从计划生成**测试工具包骨架**：按覆盖矩阵的每一行、每条不变式的落点，产出测试文件
与用例名。

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/req_plan.py" scaffold <计划文件> \
  --repo <仓库根> [--out-dir <生成根>] [--framework node:test|vitest|jest|mocha]
```

`--out-dir` 缺省是仓库根。**写入范围被限制在 `--out-dir` 与仓库根之内** —— 钉里
带 `..` 或绝对路径会被拒绝并报红，不写盘。

## 生成什么

- 每个覆盖矩阵的维度一行 ⇒ 一个测试文件
- 每条不变式的落点 ⇒ 对应的用例名
- **断言是 TODO** —— 期望值只有读过需求的人（或 agent）知道

## 生成完必须做的一件事

**把断言填掉。** 骨架里的 `assert actual == expected` 是占位。填的时候记住这条：

> 期望值必须**独立于**被测对象 —— 取自接口约定、库里的权威值或手写的常量。
> 拿被测对象自己的输出当期望值，是恒真的同义反复（同义反复 ⇒ 测试再多也不产生信息）。

## 骨架的写法约定

- **文件头写清「这里钉了哪些不变量」** —— 后来的人才知道它为什么存在。
- **一个文件一个维度** —— 每个文件独立跑、独立判定。
- **结构雷同的用例要参数化** —— 参数化能让你一眼看出「这个维度我只覆盖了 3 个值」。
- **测试里的助手别和仓库已有导出重名** —— 先复用，别重造。

## 相关命令

- `/attest-plan` —— 计划的完整流程
- `/attest-check` —— 核对每个钉
