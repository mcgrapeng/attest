---
name: attest-verify
description: "反向验证 —— 往副本里注入一个已知缺陷，证明这套判据真的会翻红。一个只输出绿色的判定工具，用户只能相信它的绿。用法：/attest-verify <模块路径> [--repo <仓库根>] [--with-deps]"
argument-hint: "<模块路径> [--repo <仓库根>] [--with-deps]"
---

# /attest-verify

**证明这套判据抓得住东西。**

一个只输出绿色的判定工具，用户只能相信它的绿。这条命令往**副本**里注入一个已知
缺陷，再跑一遍判据，看它翻不翻红。

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/selfcheck.py" <模块路径> --repo <仓库根> [--with-deps]
```

或者走 readiness 的开关：

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/readiness.py" <模块路径> --repo <仓库根> --self-check
```

## 它注入什么

| 注入 | 期望翻红的判据 |
| --- | --- |
| 删掉测试用例 | 导出的逻辑都有测试 |
| 插入固定等待 | 测试卫生 |
| 剥掉可观测性调用 | 错误处理缺可观测性 |
| 删掉错误用例 | 错误路径从未被测试触达 |

**全部发生在临时副本里** —— 你的仓库一个字节都不动。

## `--with-deps`

默认**不带**依赖目录 ⇒ 副本里跑不动测试 ⇒ 这次翻红的是**静态判据**（导出引用 /
测试卫生），不依赖真跑测试。

带上它（把 `node_modules` / `.venv` 软链进副本）⇒ 副本里能真跑测试 ⇒ 反向验证
能覆盖**实测类**判据。代价是副本里的测试会连到真实依赖。

## 结论怎么读

- **「反向验证通过」** ⇒ 每个注入都让对应的判据翻了红。
- **「反向验证未通过」** ⇒ 故障注入了，但判据没翻红 —— **这套判据抓不住注入的缺陷**。
  这是要修的（判据太松）。
- **「没有可注入的故障目标」** ⇒ 找不到能注入的地方 —— 这是「没法证明」，**不是**
  「证明没问题」。

## 相关命令

- `/attest-readiness` —— 日常判定
- `/attest-full` —— 全开档
