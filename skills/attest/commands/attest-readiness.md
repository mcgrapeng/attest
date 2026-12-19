---
name: attest-readiness
description: "交付就绪度判定 —— 跑目标仓库自己的测试车道、覆盖率闸门、对账脚本，逐条判据给出证据或「未实测（缺什么）」。用法：/attest-readiness <模块路径> [--repo <仓库根>] [--plan <计划文件>]"
argument-hint: "<模块路径> [--repo <仓库根>] [--plan <计划文件>]"
---

# /attest-readiness

对一个模块跑**交付就绪度判定**：25 条判据，每一条给出「实测证据」/「静态信号」/
「未实测（缺什么条件）」/「本工具不判定」。

**这个工具不给结论，只给证据。** 报告末尾固定列出它拒绝判断的八项（需求是否被正确
理解、产品行为、性能、安全、可用性、运维就绪、并发正确性、容量与规模行为）——
决定权在跑它的人手里。

## 做什么

1. 定位 skill 目录（下面 `SKILL_DIR` 的取法）。
2. 跑判定：

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/readiness.py" <模块路径> --repo <仓库根> \
  [--plan <计划文件>] [--json]
```

3. **读报告，重点看两处**：
   - **「未实测」那一节** —— 那里写清缺什么前置条件（没装依赖？模块路径给错了？
     没给 `--plan`？）。**未实测不是通过。**
   - **「静态信号」那一节** —— 静态信号永远不能单独支撑「通过」。
4. **按报告点名的行动项逐条修**，修完再跑一遍。

## 建议的日常档位

| 什么时候 | 加什么 | 耗时 |
| --- | --- | --- |
| 随手看一眼 | 无 | ~1s |
| 提交前 | `--repeat 3 --mutation-check` | ~2s |
| 提 PR 前 | 再加 `--fault-lane --include-itest` | 分钟级 |

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

# 提交前（推荐 —— 多花 1 秒换回 10 条实测判据）
python3 "$SKILL_DIR/scripts/readiness.py" <模块路径> --repo <仓库根> \
  --plan <计划文件> --repeat 3 --mutation-check
```

`--repeat 3` 判「测试结果可复现」（只跑一次判不了）；`--mutation-check` 判
「这套测试杀不杀得死改坏的源码」—— 两者默认都不跑，不开就永远是「未实测」。

## 参数

- `<模块路径>` —— 必填，相对仓库根（如 `src/auth`）。指向仓库外会被拒绝。
- `--repo <仓库根>` —— 可选，缺省当前目录。
- `--plan <计划文件>` —— 可选，但**强烈建议给**：给了才有 5 条计划相关的判据。
- `--json` —— 机器可读输出（顶层含 `checks` / `conclusion` / `decision_points`）。

## 相关命令

- `/attest-check` —— 只核对计划里的钉（0.08 秒）

## 判据规范

25 条判据的**语言中立定义**（测量方法、证据类别、未实测条件）见
`references/criteria-spec.md`。那一份是实现的依据，也是别的语言实现者的依据 ——
判据 ID 与分类是契约，名字不是。
