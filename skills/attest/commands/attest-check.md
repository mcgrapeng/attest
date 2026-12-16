---
name: attest-check
description: "核对需求测试计划里的每一个钉 —— 钉指的文件在不在、用例名对不对、维度答没答。纯静态核对，不跑测试（0.08 秒）。用法：/attest-check <计划文件> [--repo <仓库根>]"
argument-hint: "<计划文件> [--repo <仓库根>]"
---

# /attest-check

核对需求测试计划里的**每一个钉**。纯静态 —— 不跑测试、不动仓库，所以可以在每次
保存计划后随手跑一次。

## 做什么

1. 定位 skill 目录（下面那段 `SKILL_DIR` 的取法），确认 `scripts/req_plan.py` 在。
2. 跑 `check`：

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/req_plan.py" check <计划文件> --repo <仓库根>
```

`<仓库根>` 缺省用当前目录。

3. **把报出来的每一条红都修掉** —— 它们是真的：钉指错了文件、用例名写错了、
   维度没答、豁免没写理由。**不要改钉来骗过检查**：改钉 = 把没测到的东西说成测到了。
4. 修完再跑一遍，直到零红。

## 报错了怎么看

工具的输出分三类：

- **错误** —— 必须修（钉指向不存在的文件、用例名在测试里找不到、必填列空着）
- **提醒** —— 多数是「该豁免但没写理由」，补一句理由即可
- 每条红都写了「怎么改」—— 按它说的改

## 参数

- `<计划文件>` —— 必填。相对路径会先按当前目录找，找不到再按 `--repo` 根找。
- `--repo <仓库根>` —— 可选，缺省当前目录。

## 相关命令

- `/attest-new` —— 没有计划时先生成骨架
- `/attest-plan` —— 计划的完整流程（新建 → 填 → 升级 → 认领 → 生成骨架 → 核对）
