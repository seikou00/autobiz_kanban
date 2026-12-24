# -*- coding: utf-8 -*-
"""**脚本规则包与规则范围机制的单测**。

**这个文件为什么存在**：2026-12-09 规则集重做后，规则判定不再写在插件里，
而是由 ``board_core/review/hook_scripts/`` 下的 9 个规范脚本负责。这带来两个
新的回归风险，**都要被单测钉住**：

1. **适配层翻译对不对** —— 脚本命中了，插件这边是不是出了正确的
   ``checkId`` / 维度 / 行号；密钥值有没有被回显出去；
2. **规则范围机制还对不对** —— ``rules.enabled`` 清单、
   ``allRules=false``、配置写坏时兜底开全部，三条路径都要准。

**只加这一个文件**，按被测模块分 ``TestCase`` 类；后续新增场景**并入已有类**，
不新开文件（项目规则：单测别越来越多，跑一轮的时间会很长）。

**跑法**::

    py -3 -m unittest discover -s tests -v

不依赖网络、不依赖真实项目目录、不往仓库里写文件（临时目录用 ``tempfile``）。
"""

import json
import os
import sys
import tempfile
import unittest

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

from board_core.review import rules as rule_packages  # noqa: E402
from board_core.review.dimensions import DIMENSIONS  # noqa: E402

#: 期望开放的规则 id —— 与 ``board_core/review/review_config.json`` 的清单一致。
EXPECTED_RULE_IDS = [
    "plaintext-password",
    "api-spec",
    "log-spec",
    "frontend-performance",
    "redis-spec",
    "kafka-spec",
    "elasticsearch-spec",
    "tdsql-mysql-spec",
    "system-architecture-redline",
    "hardcode-secret",
    "archguard-coupling",
]


def _rule_by_id(rule_id):
    for rule in rule_packages.load_rule(scope="all"):
        if rule["id"] == rule_id:
            return rule
    return None


class RuleRegistryTest(unittest.TestCase):
    """规则注册表 —— 清单、维度归属、id 唯一。"""

    def test_registry_contains_expected_rules(self):
        loaded = {rule["id"] for rule in rule_packages.load_rule(scope="all")}
        for rule_id in EXPECTED_RULE_IDS:
            self.assertIn(rule_id, loaded)

    def test_rule_ids_are_unique(self):
        ids = [rule["id"] for rule in rule_packages.load_rule(scope="all")]
        self.assertEqual(len(ids), len(set(ids)))

    def test_id_to_module_map_covers_every_rule_package(self):
        """规则 id → 模块名 的映射不能漏 —— 漏一个，那条规则在清单模式下就永远开不出来。"""
        for module_name in rule_packages.RULE_MODULES:
            rule_ids = [rule_id for rule_id, name
                        in rule_packages.RULE_ID_TO_MODULE.items()
                        if name == module_name]
            self.assertTrue(rule_ids,
                            "规则包 %s 没有登记规则 id（清单模式下开不出来）" % module_name)
        for rule_id, module_name in rule_packages.RULE_ID_TO_MODULE.items():
            self.assertIn(module_name, rule_packages.RULE_MODULES,
                          "映射里的模块 %s 不在 RULE_MODULES 里" % module_name)

    def test_every_dimension_has_rules(self):
        """四个维度都要有规则 —— 少一个维度，报告里那一行就永远写「未检出」。"""
        by_dimension = {}
        for rule in rule_packages.load_rule(scope="all"):
            for check in rule["checks"]:
                by_dimension.setdefault(check["dimension"], set()).add(check["id"])
        for item in DIMENSIONS:
            self.assertTrue(by_dimension.get(item["id"]),
                            "维度 %s 没有规则覆盖" % item["id"])

    def test_every_rule_has_checks_and_applies(self):
        """每条规则都要有检查项，并且至少认一种文件。"""
        samples = {
            "plaintext-password": "application.yml",
            "api-spec": "Foo.java",
            "log-spec": "Foo.java",
            "frontend-performance": "app.ts",
            "redis-spec": "Foo.java",
            "kafka-spec": "Foo.java",
            "elasticsearch-spec": "Foo.java",
            "tdsql-mysql-spec": "Foo.sql",
            "system-architecture-redline": "Foo.java",
            "hardcode-secret": "Foo.java",
            "archguard-coupling": "Foo.java",
        }
        for rule in rule_packages.load_rule(scope="all"):
            self.assertTrue(rule["checks"], "规则 %s 没有检查项" % rule["id"])
            sample = samples.get(rule["id"])
            self.assertIsNotNone(sample, "规则 %s 没有登记适用文件样例" % rule["id"])
            self.assertTrue(rule["applies"](sample),
                            "规则 %s 不匹配 %s" % (rule["id"], sample))


class RuleScopeTest(unittest.TestCase):
    """规则范围 —— 清单 / allRules=false / 配置写坏时的兜底。"""

    def _write_config(self, payload):
        directory = tempfile.mkdtemp(prefix="review-scope-")
        path = os.path.join(directory, "review_config.json")
        with open(path, "w", encoding="utf-8") as handle:
            if isinstance(payload, str):
                handle.write(payload)
            else:
                json.dump(payload, handle, ensure_ascii=False)
        return path

    def test_enabled_list_limits_rules(self):
        path = self._write_config({"rules": {"enabled": ["plaintext-password"]}})
        detail = rule_packages.resolve_scope_detail(path=path)
        self.assertEqual(detail["ruleIds"], ["plaintext-password"])
        self.assertEqual([rule["id"] for rule in rule_packages.load_rule(
            scope=detail["scope"])], ["plaintext-password"])

    def test_all_rules_false_keeps_plaintext_only(self):
        path = self._write_config({"rules": {"allRules": False}})
        detail = rule_packages.resolve_scope_detail(path=path)
        self.assertEqual(detail["ruleIds"], ["plaintext-password"])

    def test_all_rules_true_keeps_every_rule(self):
        path = self._write_config({"rules": {"allRules": True}})
        detail = rule_packages.resolve_scope_detail(path=path)
        self.assertIsNone(detail["ruleIds"])
        self.assertEqual(len(rule_packages.load_rule(scope=detail["scope"])),
                         len(EXPECTED_RULE_IDS))

    def test_broken_config_falls_back_to_all(self):
        """配置写坏 → 按默认开全部，**不静默把规则关掉**。"""
        path = self._write_config("{ 这不是 JSON")
        detail = rule_packages.resolve_scope_detail(path=path)
        self.assertEqual(detail["scope"], rule_packages.SCOPE_ALL)
        self.assertTrue(detail["note"], "配置坏了要写明原因")

    def test_missing_config_falls_back_to_all(self):
        detail = rule_packages.resolve_scope_detail(
            path=os.path.join(tempfile.gettempdir(), "no-such-review-config.json"))
        self.assertEqual(detail["scope"], rule_packages.SCOPE_ALL)

    def test_explicit_scope_with_ids(self):
        """``custom:<id,id>`` —— 跨进程重渲染时只靠范围字符串也认得全。"""
        scope = "custom:plaintext-password,api-spec"
        self.assertEqual(rule_packages.scope_rule_ids(scope),
                         ["plaintext-password", "api-spec"])
        self.assertEqual(rule_packages.scope_modules(scope),
                         ["plaintext_password", "hook_api_spec"])


class HookRuleScanTest(unittest.TestCase):
    """适配层 —— 脚本命中之后，插件这边翻译得对不对。"""

    def test_api_spec_detects_path_and_field_violations(self):
        rule = _rule_by_id("api-spec")
        content = (
            "@RequestMapping(\"/User_Info\")\n"
            "public class C {\n"
            "    void m() {\n"
            "        Map<String, Object> d = new HashMap<>();\n"
            "        d.put(\"user_name\", \"x\");\n"
            "    }\n"
            "}\n"
        )
        findings = rule["scan"]("Foo.java", content, set(range(1, 10)))
        ids = {item["checkId"] for item in findings}
        self.assertIn("api-a1", ids)   # 路径含大写
        self.assertIn("api-a2", ids)   # 路径含下划线
        self.assertIn("api-a6", ids)   # 响应字段非驼峰
        for item in findings:
            self.assertTrue(item.get("line"), "命中的问题必须带行号")
        # 维度是**扫描器**在汇总时按检查项盖上去的；规则包这一层是整包归属。
        self.assertEqual(_rule_by_id("api-spec")["dimension"], "code-style")

    def test_log_spec_detects_print_stack_trace(self):
        rule = _rule_by_id("log-spec")
        content = "class C {\n    void m() {\n        try {\n        } catch (Exception e) {\n            e.printStackTrace();\n        }\n    }\n}\n"
        findings = rule["scan"]("Foo.java", content, None)
        self.assertTrue(findings)
        self.assertEqual(findings[0]["checkId"], "log-l1")

    def test_frontend_rule_detects_timer_api(self):
        rule = _rule_by_id("frontend-performance")
        content = "setInterval(() => {\n  fetch('/api/data');\n}, 1000);\n"
        findings = rule["scan"]("app.js", content, None)
        self.assertTrue(findings)
        self.assertIn("front-rule001", {item["checkId"] for item in findings})
        self.assertEqual(_rule_by_id("frontend-performance")["dimension"],
                         "architecture-complexity")

    def test_hardcode_masks_secret_value(self):
        """密钥值不回显 —— 报告与日志会被分享。"""
        rule = _rule_by_id("hardcode-secret")
        content = 'class C {\n    String password = "Abcd123456";\n}\n'
        findings = rule["scan"]("Foo.java", content, None)
        self.assertTrue(findings)
        evidence = findings[0]["evidence"]
        self.assertNotIn("Abcd123456", evidence)
        self.assertIn("已脱敏", evidence)

    def test_plaintext_password_rule_still_works(self):
        rule = _rule_by_id("plaintext-password")
        content = "spring:\n  datasource:\n    password: \"SuperSecret123\"\n"
        findings = rule["scan"]("application.yml", content, {3})
        self.assertTrue(findings)
        self.assertEqual(findings[0]["checkId"], "plaintext-added")
        self.assertEqual(_rule_by_id("plaintext-password")["dimension"],
                         "architecture-redline")

    def test_clean_file_produces_no_findings(self):
        """干净文件不该被报出来 —— 误报面是这类规则最大的成本。"""
        clean = {
            "api-spec": ("Foo.java",
                         "@RestController\n"
                         "@RequestMapping(\"/user-info\")\n"
                         "public class C {\n"
                         "    @PostMapping(\"/save\")\n"
                         "    public String save(@Valid UserDto dto) {\n"
                         "        return \"ok\";\n"
                         "    }\n"
                         "}\n"),
            "log-spec": ("Foo.java",
                         "class C {\n"
                         "    void m(Exception e) {\n"
                         "        log.error(\"出错了\", e);\n"
                         "    }\n"
                         "}\n"),
            "frontend-performance": ("app.js",
                                     "export function load() {\n"
                                     "  return fetch('/api/data');\n"
                                     "}\n"),
            "redis-spec": ("Foo.java",
                           "class C {\n"
                           "    void m() {\n"
                           "        redisClient.set(\"user:1001\", \"v\");\n"
                           "    }\n"
                           "}\n"),
            "kafka-spec": ("Foo.java",
                           "class C {\n"
                           "    void m(String bizId) {\n"
                           "        kafkaTemplate.send(\"topic\", bizId, \"msg\");\n"
                           "    }\n"
                           "}\n"),
        }
        for rule_id, (path, content) in clean.items():
            rule = _rule_by_id(rule_id)
            findings = rule["scan"](path, content, None)
            self.assertEqual([], findings,
                             "规则 %s 对干净文件报出了 %s" % (rule_id, findings))

    def test_script_missing_raises_instead_of_silent_pass(self):
        """脚本不在了要报错 —— 静默返回空会被读成"查过、没问题"。"""
        from board_core.review import hookbridge
        with self.assertRaises(hookbridge.HookScriptError):
            hookbridge.load_script("no_such_script")


class ScanScopeTest(unittest.TestCase):
    """检视范围 —— **路径基准**与"扫了 0 个文件"的诚实口径。

    **这个类为什么存在**：2026-12-10 实测发现，检视在多模块工程里
    ``repo_root`` 指向模块目录（``focusone/``）时，**一个文件都扫不到**，
    报告却写成"11 条规则全过、0 个问题"。根因是 git 输出的路径永远相对
    **工作树根**，而扫描器拿 ``repo_root`` 去拼路径 —— 两边错位，
    文件读不出来 → 内容为空 → 被静默跳过 → 假阴性。

    两条回归都要钉住：
    1. **路径基准统一** —— 仓库根与模块子目录都要扫得到；
    2. **扫了 0 个文件要说出来** —— 绝不报成"未检出问题"。
    """

    def _make_repo(self):
        """搭一个"多模块"仓库：工作树根下有 ``focusone/`` 模块。

        返回 ``(工作树根, 模块目录)``。
        """
        import subprocess

        root = tempfile.mkdtemp(prefix="review-scope-")
        module = os.path.join(root, "focusone")
        os.makedirs(os.path.join(module, "src", "main", "java", "com", "cmb"))
        java = os.path.join(module, "src", "main", "java", "com", "cmb", "C.java")
        with open(java, "w", encoding="utf-8") as handle:
            handle.write("class C {\n    void m() { }\n}\n")

        def git(*args):
            subprocess.run(["git"] + list(args), cwd=root, check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        git("init", "-q")
        git("config", "user.email", "t@t.com")
        git("config", "user.name", "t")
        git("add", "-A")
        git("commit", "-qm", "init")
        # 改一处 —— 制造"工作区未提交改动"。
        with open(java, "w", encoding="utf-8") as handle:
            handle.write("class C {\n    void m() { }\n    int x = 1;\n}\n")
        return root, module

    def test_module_subdir_scans_files(self):
        """**``repo_root`` 是模块子目录时也要扫得到** —— 回归本次根因。"""
        from board_core.review import scan

        root, module = self._make_repo()
        results, stats, _ = scan.run_rules(module)
        self.assertEqual("changed", stats.get("scope"))
        # 真正被扫到的文件（去重）必须 ≥ 1 —— 之前这里是 0。
        self.assertGreater(stats.get("scannedFileCount") or 0, 0,
                           "模块子目录作仓库根时，一个文件都没扫到")
        self.assertFalse(stats.get("scanBlocked"),
                         "扫到了文件就不该标成 scanBlocked")
        # 路径是**模块内相对路径**，不是工作树根相对路径。
        for path in stats.get("filesInScope") or []:
            self.assertFalse(path.startswith("focusone/"),
                             "路径没有换算成模块内相对路径：%s" % path)

    def test_repo_root_and_module_see_same_files(self):
        """仓库根与模块目录指向同一批文件 —— 口径不能因基准不同而分裂。"""
        from board_core.review import scan

        root, module = self._make_repo()
        root_files = scan.collect_files(root)
        module_files = scan.collect_files(module)
        self.assertEqual(1, len(root_files))
        self.assertEqual(1, len(module_files))
        self.assertEqual("src/main/java/com/cmb/C.java", module_files[0]["path"])

    def test_zero_scanned_is_reported_as_not_reviewed(self):
        """**扫了 0 个文件不能说成"未检出问题"** —— 必须显式挑出来。"""
        from board_core.review import run as review_run
        from board_core.review import scan

        root, _ = self._make_repo()
        # 模拟"文件读不出来"：把路径指到一个磁盘上不存在的地方。
        real = scan.collect_files

        def broken(repo_root, files=None):
            items = real(repo_root, files)
            for item in items:
                item["path"] = "MISSING/" + item["path"]
            return items

        scan.collect_files = broken
        try:
            results, stats, _ = scan.run_rules(root)
        finally:
            scan.collect_files = real

        self.assertTrue(stats.get("scanBlocked"), "扫了 0 个文件必须被标出来")
        self.assertEqual(0, stats.get("scannedFileCount"))
        self.assertGreater(stats.get("filesInScopeCount") or 0, 0)

        summary = review_run.build_summary(results, stats)
        self.assertEqual("unknown", summary["verdict"],
                         "扫了 0 个文件不能判成通过")
        self.assertNotIn("未检出问题", summary["headline"])
        self.assertIn("没真正扫到", summary["headline"])


if __name__ == "__main__":
    unittest.main()
