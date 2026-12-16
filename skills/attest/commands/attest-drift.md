---
name: attest-drift
description: "跨存储数据一致性 —— 生成对账/基线对拍脚本骨架，或跑已有的对账脚本看有没有漂移。PG 与向量库/对象存储之间的漂移是静默的。用法：/attest-drift <计划文件|模块路径> [--repo <仓库根>]"
argument-hint: "<计划文件|模块路径> [--repo <仓库根>]"
---

# /attest-drift

**跨存储的数据漂移是静默的** —— PG 少了几条、向量库多了几条，没有任何东西会报错，
但检索结果已经偏了。这条命令处理它。

## 两种用法

### A. 生成对账脚本骨架（计划里有「数据一致性」节时）

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/req_plan.py" reconcile <计划文件> --repo <仓库根>
python3 "$SKILL_DIR/scripts/req_plan.py" baseline  <计划文件> --repo <仓库根>
```

生成的对账脚本里有 `<待填>` 的地方（PG 表名、集合名、正文列……）—— **填完之前它
拒绝运行**（退出码 1，宁可红，不可静默绿）。

填完之后：

1. 在 `package.json` 里加一条车道，让 readiness 能认出并真跑：
   - 对账：`"reconcile": "tsx scripts/reconcile-memory.ts"`
   - 基线对拍：`"eval:baseline:check:memory": "tsx scripts/baseline-memory.ts"`
2. 跑判定，它会自动认出这两条车道并真跑。

### B. 直接看有没有漂移（仓库里已有对账脚本时）

```bash
# 找到 skill 目录（skills CLI 装到项目里，install.py 装到 home）
SKILL_DIR="$(ls -d ~/.agents/skills/attest .agents/skills/attest \
  ~/.claude/skills/attest ~/.codex/skills/attest 2>/dev/null | head -1)"
[ -n "$SKILL_DIR" ] || { echo "找不到 attest skill —— 先装：npx skills add mcgrapeng/attest"; exit 1; }

python3 "$SKILL_DIR/scripts/readiness.py" <模块路径> --repo <仓库根> \
  --test-tenant <测试租户名> --database-url postgres://...
```

## 判读

- **生产租户漂移** ⇒ 阻塞项 —— 权威源与派生层不一致，交付不能过。
- **测试租户漂移** ⇒ 提醒，不阻塞（测试租户的状态是夹具，不是缺陷）。
  用 `--test-tenant <名字>` 声明哪些是测试租户（可重复）。
- **跑不起来**（连不上库）⇒ 判「未实测」，并点名缺什么前置条件。

## 对账脚本怎么写

- **权威源只有一个** —— 说清哪个是权威、哪个是镜像。
- **正文列要选对** —— 比「存在性」强；比整个正文弱的是「ID 集合」。
- **租户要分清** —— 生产租户的漂移才阻塞。

## 相关命令

- `/attest-readiness` —— 全量判定（对账是其中一条判据）
- `/attest-plan` —— 计划的完整流程
