#!/usr/bin/env python3
"""三个实测出来的误报 —— 锁住它们不再回来。

每个用例都对应一次真实仓库跑出来的假红（Thinkback）：

1. 变异测试的产物副本目录（mutants/）被当成源码 ⇒
   「重复造轮子」报了几十个不存在的同名实现。
2. 认不出表头的表用「当前节」兜底 ⇒ 一份**设计文档**里
   roadmap 表 / 问题诊断表被当成不变式清单 ⇒ 一堆「这条不变式没有钉」。
3. 描述「同库同事务的 outbox」被当成「拿中间件当解法」。
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import readiness as R          # noqa: E402
import req_plan as RP          # noqa: E402
import module_names             # noqa: E402


class TestMutantDirsExcluded(unittest.TestCase):
    """误报 1：变异测试产物目录必须被排除。"""

    def _repo_with_mutants(self) -> tuple[Path, Path]:
        tmp = Path(tempfile.mkdtemp())
        src = tmp / "src" / "pkg"
        src.mkdir(parents=True)
        (src / "service.py").write_text(
            "class SharedEngine:\n"
            "    def run(self):\n"
            "        return 1\n",
            encoding="utf-8",
        )
        # 变异测试的产物副本：源码的完整拷贝，带 .meta/.spans 变异标记
        mut = tmp / "mutants" / "src" / "pkg"
        mut.mkdir(parents=True)
        (mut / "service.py").write_text(
            "class SharedEngine:\n"
            "    def run(self):\n"
            "        return 2\n",
            encoding="utf-8",
        )
        (mut / "service.py.meta").write_text("{}", encoding="utf-8")
        return tmp, src

    def test_walk_skips_mutants_dir(self):
        tmp, _src = self._repo_with_mutants()
        seen = {str(p.relative_to(tmp)) for p in R._walk(tmp, R.CODE_EXT)}
        self.assertNotIn("mutants/src/pkg/service.py", seen)
        self.assertIn("src/pkg/service.py", seen)

    def test_index_repo_does_not_collect_mutant_exports(self):
        tmp, _src = self._repo_with_mutants()
        idx = R.index_repo(tmp)
        # mutants 里的 SharedEngine 不该进 exports
        for _name, where in idx.exports.items():
            self.assertFalse(
                where.startswith("mutants/"),
                f"变异测试产物目录被扫进来了: {where}",
            )

    def test_no_wheels_does_not_report_mutant_copies(self):
        tmp, src = self._repo_with_mutants()
        idx = R.index_repo(tmp)
        m = R.Module(
            root=tmp, path="src/pkg", base=tmp / "src" / "pkg",
            sources=[src / "service.py"], lang="py",
        )
        check = R.check_no_wheels(m, idx)
        self.assertEqual(
            check.status, "pass",
            f"变异测试副本被当成重复实现: {check.detail}",
        )


class TestRoadmapTableNotInvariant(unittest.TestCase):
    """误报 2：认不出表头的表不能靠「当前节」兜底变成不变式。"""

    def _parse(self, doc: str):
        tmp = Path(tempfile.mkdtemp())
        p = tmp / "plan.md"
        p.write_text(doc, encoding="utf-8")
        return RP.parse_plan(p)

    def test_design_doc_roadmap_rows_are_not_invariants(self):
        doc = """# 某模块设计

## 行为契约

| 编号 | 行为 | 钉在哪 |
| --- | --- | --- |
| D1 | 写记忆必须幂等 | src/a.py::test_x |

### 14.3 未落地（下一个阶段）

| 事项 | 阻塞点 |
| --- | --- |
| 幂等与限流迁到共享存储 | 多副本的最后一块 |
| 引擎侧历史外置 | mem0 的 history.db 仍需挂共享卷 |
"""
        plan = self._parse(doc)
        ids = [ident for ident, _d, _p in plan.invariants]
        # 只有 D1 是不变式；roadmap 的三行都不是
        self.assertIn("D1", ids)
        for ident, desc, _pin in plan.invariants:
            self.assertNotIn(
                "迁到共享存储", desc,
                "roadmap 行被当成了不变式",
            )
            self.assertNotIn("历史外置", desc)

    def test_headerless_table_under_invariant_section_is_not_invariant(self):
        """认不出表头 + 首格不是编号 ⇒ 不是不变式表。"""
        doc = """# 计划

## 不变式清单

| 编号 | 不变式 | 钉在哪 |
| --- | --- | --- |
| I1 | 幂等 | src/a.py::test_x |

## 诊断

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 抽取塌掉 | 指令太多 | 加规则 |
"""
        plan = self._parse(doc)
        descs = [d for _i, d, _p in plan.invariants]
        self.assertTrue(any("幂等" in d for d in descs))
        self.assertFalse(any("抽取塌掉" in d for d in descs),
                         "诊断表被当成了不变式表")


class TestSameStoreOutboxNotMiddleware(unittest.TestCase):
    """误报 3：同库同事务的 outbox 不是外部中间件。"""

    def test_same_transaction_outbox_is_not_middleware(self):
        text = "- 原始事件与 outbox 行在同一 PostgreSQL 事务写入。"
        self.assertEqual(RP._middleware_used(text), [])

    def test_cross_store_outbox_is_still_middleware(self):
        text = "- 写完主库后把事件发到 Kafka，由 outbox 表异步投递。"
        found = RP._middleware_used(text)
        self.assertTrue(found, "跨库/跨服务的 outbox 应当仍被报出")
        self.assertIn("outbox", found)

    def test_queue_is_still_middleware_even_with_same_store_word(self):
        text = "- 同一事务里写库，再投递到消息队列给别的服务消费。"
        found = RP._middleware_used(text)
        self.assertIn("消息队列", found)

    def test_negated_middleware_still_ignored(self):
        text = "- 本项目不引入消息队列，用单权威 + 对账。"
        self.assertEqual(RP._middleware_used(text), [])


class TestPythonRepoWiring(unittest.TestCase):
    """Culprit 实测：Python 仓的四个真问题。

    1. `python_package_dir` 只认 `base` 本身 ⇒ 子包（app/infrastructure/auth）
       认不出包 ⇒ `--cov=` 拿不到 ⇒ 没有覆盖率报告。
       修法：往上找**最高层**祖先包（`--cov=` 要的是能覆盖整个项目的那层）。
    2. 顶层包名太泛 ⇒ 拿它做「测试归属」会把提到该包的测试全算到这个模块。
       修法：token 用**模块自己**那层（`auth`）。
    3. `tests/integration/` 混进单元测试 ⇒ 跑模块的测试时卡死。
       修法：归到 itest 车道（跟 TS 的 `.itest.` 同一口径）。
    4. 只跑模块的测试 ⇒ 全仓覆盖率必然低于仓库门槛 ⇒ pytest 退出码非 0
       ⇒ 报告误判成「测试没跑起来」。修法：模块级跑时 `--cov-fail-under=0`。
    """

    def _culprit_like(self) -> Path:
        tmp = Path(tempfile.mkdtemp())
        app = tmp / "app" / "infrastructure" / "auth"
        app.mkdir(parents=True)
        (tmp / "app" / "__init__.py").write_text("", encoding="utf-8")
        (tmp / "app" / "infrastructure" / "__init__.py").write_text("", encoding="utf-8")
        (app / "__init__.py").write_text("", encoding="utf-8")
        (app / "session.py").write_text(
            "def on_evict(fn):\n    return fn\n", encoding="utf-8")
        tdir = tmp / "tests" / "unit" / "infrastructure"
        tdir.mkdir(parents=True)
        (tdir / "test_auth_session.py").write_text(
            "from app.infrastructure.auth import session\n"
            "def test_x():\n    assert True\n", encoding="utf-8")
        idir = tmp / "tests" / "integration"
        idir.mkdir(parents=True)
        (idir / "test_auth_e2e.py").write_text(
            "def test_e2e():\n    assert True\n", encoding="utf-8")
        (tmp / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n",
                                       encoding="utf-8")
        return tmp

    def test_package_dir_finds_top_level_package(self):
        tmp = self._culprit_like()
        pkg = module_names.python_package_dir(tmp / "app" / "infrastructure" / "auth")
        self.assertIsNotNone(pkg, "子包的顶层包没认出来")
        self.assertEqual(pkg.name, "app",
                         f"--cov= 要的是顶层包，实际 {pkg}")

    def test_own_package_dir_is_the_module_itself(self):
        tmp = self._culprit_like()
        pkg = module_names.own_package_dir(tmp / "app" / "infrastructure" / "auth")
        self.assertIsNotNone(pkg)
        self.assertEqual(pkg.name, "auth",
                         "token 要用模块自己那层，不是顶层")

    def test_module_tokens_do_not_use_parent_dir_name(self):
        tmp = self._culprit_like()
        m = R.discover_module(tmp, "app/infrastructure/auth")
        toks = R._module_tokens(m)
        self.assertNotIn("infrastructure", toks,
                         "父目录名太泛 ⇒ 别的模块的测试会被算进来")
        self.assertIn("auth", toks)

    def test_integration_tests_go_to_itest_lane(self):
        tmp = self._culprit_like()
        m = R.discover_module(tmp, "app/infrastructure/auth")
        unit_names = {p.name for p in m.tests}
        itest_names = {p.name for p in m.itests}
        self.assertIn("test_auth_session.py", unit_names)
        self.assertIn("test_auth_e2e.py", itest_names)
        self.assertNotIn("test_auth_e2e.py", unit_names,
                         "integration 测试混进单元测试 ⇒ 跑模块测试时卡死")

    def test_module_level_run_disables_repo_coverage_floor(self):
        """只跑模块的测试 ⇒ 全仓门槛不适用 ⇒ 必须显式关掉。"""
        tmp = self._culprit_like()
        (tmp / ".coveragerc").write_text("[report]\nfail_under = 88\n",
                                         encoding="utf-8")
        m = R.discover_module(tmp, "app/infrastructure/auth")
        src = Path(R.__file__).read_text(encoding="utf-8")
        # 命令构造里必须有 --cov-fail-under=0
        self.assertIn("--cov-fail-under=0", src)


class TestPythonLaneDetection(unittest.TestCase):
    """Culprit 实测：Python 仓的测试车道认不出来。

    两处口径不一致：
    - `aggregate_test_command` 只认 pyproject.toml ⇒ pytest.ini / setup.cfg 声明的仓库拿不到。
    - `find_gate_scripts` 只找 `cov` 类目标 ⇒ 没有覆盖率闸的仓库一条车道都没有
      ⇒「测试全绿」判据永远说「测试命令跑不起来」。
    """

    def _py_repo(self, cfg_name: str, cfg_text: str) -> Path:
        tmp = Path(tempfile.mkdtemp())
        (tmp / "app").mkdir()
        (tmp / "app" / "svc.py").write_text(
            "def work():\n    return 1\n", encoding="utf-8")
        (tmp / cfg_name).write_text(cfg_text, encoding="utf-8")
        (tmp / "tests").mkdir()
        (tmp / "tests" / "test_svc.py").write_text(
            "def test_work():\n    assert True\n", encoding="utf-8")
        return tmp

    def test_pytest_ini_is_recognized_as_test_lane(self):
        tmp = self._py_repo("pytest.ini", "[pytest]\ntestpaths = tests\n")
        m = R.discover_module(tmp, "app")
        gates = R.find_gate_scripts(m, tmp)
        self.assertTrue(gates, "pytest.ini 声明的测试车道没被认出来")
        self.assertTrue(any("pytest" in g[2] or "pytest" in g[1] for g in gates),
                        f"车道不是 pytest: {gates}")

    def test_setup_cfg_is_recognized_as_test_lane(self):
        tmp = self._py_repo("setup.cfg", "[tool:pytest]\ntestpaths = tests\n")
        m = R.discover_module(tmp, "app")
        gates = R.find_gate_scripts(m, tmp)
        self.assertTrue(gates, "setup.cfg 声明的测试车道没被认出来")

    def test_aggregate_test_command_accepts_pytest_ini(self):
        tmp = self._py_repo("pytest.ini", "[pytest]\ntestpaths = tests\n")
        m = R.discover_module(tmp, "app")
        got = R.aggregate_test_command(m, tmp)
        self.assertIsNotNone(got, "aggregate_test_command 没认出 pytest.ini")

    def test_py_repo_without_coverage_gate_still_has_a_lane(self):
        """没有覆盖率闸的 Python 仓也要有车道（否则「测试全绿」永远判不了）。"""
        tmp = self._py_repo("pytest.ini", "[pytest]\ntestpaths = tests\n")
        m = R.discover_module(tmp, "app")
        gates = R.find_gate_scripts(m, tmp)
        self.assertTrue(gates)


if __name__ == "__main__":
    unittest.main(verbosity=2)
