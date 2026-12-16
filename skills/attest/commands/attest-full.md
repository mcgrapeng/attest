---
name: attest-full
description: "全开档交付就绪度判定 —— --repeat 3 --mutation-check --fault-lane 一起开，25 条判据全跑（约 2.5 秒）。用法：/attest-full <模块路径> [--repo <仓库根>] [--plan <计划文件>]"
argument-hint: "<模块路径> [--repo <仓库根>] [--plan <计划文件>]"
---

# /attest-full

**全开档**的交付就绪度判定：可复现性、测试强度、故障容忍三条最贵的判据一起跑。

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/readiness.py" <模块路径> --repo <仓库根> \
  --plan <计划文件> --repeat 3 --mutation-check --fault-lane \
  --snapshot --compare
```

约 2.5 秒（在小仓库上实测；大仓库按测试套件耗时线性放大）。

**`--snapshot --compare` 是自动化的部分**：跑完把这次的机器可读结果存成
`.attest/<模块路径>.json`，并跟**上一次**存的那份比 —— 于是每次 `/attest-full`
都会告诉你「这次改动让哪些判据变好、变差」。快照按模块路径分开（`src/auth` 与
`src/orders` 各存各的），第一次跑没有快照可比（会明说「没有可比的上次」，
不报错）。

> 快照是**写进你仓库**的一个文件（`.attest/`）—— 建议加进 `.gitignore`。
> 不想要快照就去掉 `--snapshot --compare`。

## 为什么这三个开关值得开

默认档里，**13/25 条判据常年判「未实测」** —— 不是测不了，是没开开关：

| 开关 | 换回的判据 | 缺了会怎样 |
| --- | --- | --- |
| `--repeat 3` | 测试结果可复现 | 只跑一次 ⇒ 「判不了结果是否可复现」 |
| `--mutation-check` | 测试能发现缺陷 | 「改坏源码再跑测试」没做 ⇒ 判不了测试杀不杀得死缺陷 |
| `--fault-lane` | 故障可容忍 / 故障有断言 / 无半成品状态 | 故障三判据判「未实测」 |

**多花 1 秒，换回 10 条实测判据。** 这是提交前最划算的一档。

## 前提

- `--fault-lane` 需要计划里有「故障策略」节（声明要注入哪些故障点）。没有这一节，
  它会报「计划里没有故障策略节」而不是失败 —— 那是提示你去补计划，不是 bug。
- `--mutation-check` 会复制工作区再多次跑测试 —— 不写你的仓库，但确实贵。

## 读报告

- **「未实测」那一节** —— 写清缺什么。**未实测不是通过。**
- **故障车道子块** —— 每个故障点一行，标注入方式（进程内拦截的**假故障**，与真实
  断网/停容器不等价）。基线红 ⇒ 注入后的结果无法归因，判据不成立。
- **静态信号** —— 永远不能单独支撑「通过」。

## 相关命令

- `/attest-readiness` —— 默认档（~1 秒）
- `/attest-verify` —— 反向验证：证明这套判据抓得住缺陷
- `/attest-drift` —— 只看跨存储对账
