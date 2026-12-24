# -*- coding: utf-8 -*-
"""**运行事故复现 · 最小可跑现场** —— 一轮 Test 阶段烧掉 8 小时的那批问题。

复现的是实测那轮运行里**插件自身**的毛病（用户项目与宿主环境的限制不在这里）：

1. prepare 阶段的自检按「整个仓库该有哪几类证据」判定 → 被要求补 runtime/review 的证据；
2. 探针证据 5 分钟就过期 → 排查一轮就得把「起服务→探针→检查→pipeline」整套重跑；
3. 手写的追溯候选映射每跑一次就被清空；PRD 用 ``>`` 写验收标准 → 一条都抽不出来；
4. 版本回归测试与探针对凭据头的要求互斥 → 同一份清单只能人工分阶段改写；
5. 产物守卫把 ``python -m json.tool`` 这种**只读**命令也拦下；
6. ``tried`` 写在 ``test-data.json`` 里不生效（校验读的是另一个文件）；
7. pipeline 跑失败 → 上一轮成功的证据全没了；
8. 影响分析把整个前端仓库当受影响页面（283 条噪声），刷新一次就把人工补的全冲掉。

每一条都跑**真实调用**（不是断言源码文本）—— 探针那条会**真起一个本地
HTTP 服务**、真发请求、真看证据有没有被刷新。

用法::

    python -X utf8 diagnostics/repro_runtime_issues.py
"""

import io
import json
import os
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

WORK = os.path.join(ROOT, "diagnostics", "_repro_runtime")
PROJECT = os.path.join(WORK, "proj")
FEATURE = "20261218"
FEATURE_DIR = os.path.join(PROJECT, ".autobizdevops", "features", FEATURE)
REPO = os.path.join(WORK, "repo")

RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print("%s %s%s" % ("[PASS]" if ok else "[FAIL]", name,
                       ("  -> " + detail) if detail else ""))


def write_json(path, payload):
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    with io.open(path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2))


def write_text(path, text):
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    with io.open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def set_checkpoint(checkpoint):
    write_json(os.path.join(PROJECT, ".autobizdevops", "state.json"), {
        "features": {FEATURE: {"checkpoint": checkpoint,
                               "updatedAt": "2026-12-18 10:00:00"}}})


# ── 本地 HTTP 服务（探针那条要真发请求） ───────────────────────────────────

class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ok": True, "rows": [{"orgId": "755"}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def start_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, "http://127.0.0.1:%d" % server.server_address[1]


def build_workspace(base_url):
    if os.path.isdir(WORK):
        shutil.rmtree(WORK)
    os.makedirs(WORK)
    os.makedirs(REPO)
    set_checkpoint("test_prepare_done")

    # 一个最小的后端仓库（有 pom.xml，够影响分析用）
    write_text(os.path.join(REPO, "pom.xml"), "<project></project>\n")
    write_text(os.path.join(REPO, "src", "main", "java", "Demo.java"),
               "class Demo {}\n")
    os.makedirs(os.path.join(REPO, "src", "main", "java"), exist_ok=True)
    write_text(os.path.join(REPO, "src", "main", "java", "Demo.java"),
               "class Demo {}\n")

    write_json(os.path.join(FEATURE_DIR, "review", "test-targets.json"), {
        "backend": {"path": REPO, "baseUrl": base_url},
        "frontend": {"path": "", "enabled": False},
    })
    write_json(os.path.join(FEATURE_DIR, "review", "processes.json"), {
        "services": [{
            "name": "backend", "pid": os.getpid(), "status": "running",
            "ready": True, "port": int(base_url.rsplit(":", 1)[-1]),
            "waitUrl": base_url, "startedAt": "2026-12-18 09:00:00",
        }]
    })
    write_json(os.path.join(FEATURE_DIR, "review", "ab-cases.json"), {
        "cases": [{"name": "健康检查", "method": "GET", "path": "/health",
                   "expectStatus": 200}]
    })
    write_json(os.path.join(FEATURE_DIR, "review", "evidence",
                            "skipped-tests.json"), {"blockedClasses": {}})


# ── 1. 节点推断 ────────────────────────────────────────────────────────────

def check_node_inference():
    from board_core.review import node_scope
    record("checkpoint=test_prepare_done -> 节点 test.prepare",
           node_scope.current_node(FEATURE_DIR) == "test.prepare",
           node_scope.current_node(FEATURE_DIR))
    set_checkpoint("test_e2e_in_progress")
    record("checkpoint=test_e2e_in_progress -> 节点 test.e2e",
           node_scope.current_node(FEATURE_DIR) == "test.e2e",
           node_scope.current_node(FEATURE_DIR))
    set_checkpoint("never_seen_checkpoint")
    record("认不出的 checkpoint -> 空串（退回旧口径，不猜）",
           node_scope.current_node(FEATURE_DIR) == "",
           repr(node_scope.current_node(FEATURE_DIR)))
    set_checkpoint("test_prepare_done")


# ── 2. 自检按节点分流 ──────────────────────────────────────────────────────

def check_node_scoped_selfcheck():
    from board_core.review import evcheck
    prepare = evcheck.check_evidence_classes(FEATURE_DIR, REPO, "test.prepare")
    runtime = evcheck.check_evidence_classes(FEATURE_DIR, REPO, "test.runtime")

    def errors_of(items):
        return [item.get("message") or "" for item in items
                if item.get("level") == evcheck.ERROR]

    def notes_of(items):
        return [item.get("message") or "" for item in items
                if item.get("level") == evcheck.NOTE]

    prepare_errors = errors_of(prepare)
    prepare_notes = notes_of(prepare)
    record("prepare 阶段不再报「缺 compile/unitTest 证据」",
           not any("compile" in text or "unitTest" in text
                   for text in prepare_errors),
           u"；".join(prepare_errors[:2]))
    record("prepare 阶段把别人的证据写成提醒（说明归谁）",
           any("test.runtime" in text for text in prepare_notes),
           u"；".join(prepare_notes[:1]))
    runtime_errors = errors_of(runtime)
    record("runtime 阶段自己的缺证据照报（不因为分流而漏检）",
           any("compile" in text for text in runtime_errors),
           u"；".join(runtime_errors[:2]))


# ── 3. 探针过期：自动重跑 + 只提醒 ───────────────────────────────────────

def check_probe_freshness(base_url):
    from board_core.review import probe
    integration = os.path.join(FEATURE_DIR, "review", "evidence",
                               "integration.json")
    old = time.strftime("%Y-%m-%dT%H:%M:%S",
                         time.localtime(time.time() - 7200))
    write_json(integration, {
        "checkedAt": old, "mode": "early-http-only", "baseUrl": base_url,
        "outcome": "pass", "classification": "readonly-ok", "stop": False,
        "service": {"name": "backend", "pid": os.getpid(),
                    "startedAt": "2026-12-18 09:00:00"},
        "cases": [{"method": "GET", "path": "/health", "status": 200}],
    })
    problems = probe.early_probe_gate(FEATURE_DIR)
    errors = [item for item in problems if item.get("level") == "error"]
    record("探针证据过期不再硬拦（没有 error 级问题）",
           not errors,
           u"；".join([item.get("message") or "" for item in errors][:1]))
    with io.open(integration, "r", encoding="utf-8") as handle:
        refreshed = json.load(handle)
    record("过期后自动重跑了探针（证据时间被刷新）",
           refreshed.get("checkedAt") != old,
           "checkedAt=%s" % refreshed.get("checkedAt"))
    record("自动刷新后探针结论是通过",
           refreshed.get("outcome") == "pass",
           "outcome=%s" % refreshed.get("outcome"))
    record("刷新后门禁放行（没有问题列表）",
           not problems,
           u"；".join([item.get("message") or "" for item in problems][:1]))


# ── 4. 凭据口径统一 ───────────────────────────────────────────────────────

def check_credentials():
    from board_core.review import credentials
    from board_core.review import abcompare

    os.environ["REPRO_TEST_TOKEN"] = "token-from-env"
    secret_path = os.path.join(WORK, "secret.txt")
    write_text(secret_path, "token-from-file\n")

    probe_headers, probe_missing = credentials.resolve_headers(
        {"authorization": "Bearer literal"}, allow_literal_credentials=False)
    record("探针侧：凭据头写字面值被拒（凭据不落产物）",
           not probe_headers and probe_missing,
           u"；".join(probe_missing[:1]))

    ab_headers, ab_missing = credentials.resolve_headers(
        {"authorization": "Bearer literal"}, allow_literal_credentials=True)
    record("版本回归测试侧：字面凭据可用（签名每条用例都不同）",
           ab_headers.get("authorization") == "Bearer literal" and not ab_missing,
           u"；".join(ab_missing[:1]))

    env_headers, env_missing = credentials.resolve_headers(
        {"authorization": "${REPRO_TEST_TOKEN}"}, allow_literal_credentials=False)
    record("${VAR} 引用能展开",
           env_headers.get("authorization") == "token-from-env" and not env_missing,
           u"；".join(env_missing[:1]))

    file_headers, file_missing = credentials.resolve_headers(
        {"authorization": "${FILE:%s}" % secret_path}, allow_literal_credentials=False)
    record("${FILE:/路径} 引用能展开（动态签名走这条）",
           file_headers.get("authorization") == "token-from-file" and not file_missing,
           u"；".join(file_missing[:1]))

    ab_env, ab_env_missing = abcompare._resolve_case_headers(
        {"authorization": "${REPRO_TEST_TOKEN}"})
    record("版本回归测试用同一套口径展开引用",
           ab_env.get("authorization") == "token-from-env" and not ab_env_missing,
           u"；".join(ab_env_missing[:1]))

    # 探针挑目标时跳过字面量凭据的用例
    write_json(os.path.join(FEATURE_DIR, "review", "ab-cases.json"), {
        "cases": [{"name": "带字面量凭据的用例", "method": "GET",
                   "path": "/health", "expectStatus": 200,
                   "headers": {"authorization": "Bearer literal"}}]
    })
    from board_core.review import probe
    target = probe.select_probe_target(FEATURE_DIR, "http://127.0.0.1:1")
    skipped = target.get("skipped") or []
    record("探针跳过字面量凭据的用例（而不是把整份清单判死）",
           any("字面值" in (item.get("reason") or "") for item in skipped),
           u"；".join([item.get("reason") or "" for item in skipped][:1]))
    write_json(os.path.join(FEATURE_DIR, "review", "ab-cases.json"), {
        "cases": [{"name": "健康检查", "method": "GET", "path": "/health",
                   "expectStatus": 200}]
    })


# ── 5. 守卫只读命令 ────────────────────────────────────────────────────────

def check_guard_readonly():
    sys.path.insert(0, os.path.join(ROOT, "hooks"))
    import runtime_artifact_guard as guard
    record("只读：python -m json.tool 不算改写",
           not guard._mutates("python -m json.tool runtime-state.json"))
    record("只读：python -c 读文件不算改写",
           not guard._mutates("python -c \"print(open('runtime-state.json').read())\""))
    record("写入：python -c 以 w 模式打开算改写",
           guard._mutates("python -c \"open('runtime-state.json','w').write('x')\""))
    record("写入：重定向算改写",
           guard._mutates("python -c \"print(1)\" > runtime-state.json"))


# ── 6. tried 写在任一处都算数 ──────────────────────────────────────────────

def check_tried():
    from board_core.review import preflight
    record("tried 写在 test-data.json 也算数",
           preflight._tried_of({"tried": "查过了"}, {}))
    record("tried 写在 data-probe.json 也算数",
           preflight._tried_of({}, {"tried": "查过了"}))
    record("两处都没写才算没写",
           not preflight._tried_of({}, {}))


# ── 7. 人工确认的字段不被重算冲掉 ──────────────────────────────────────────

def check_merge_human_fields():
    from board_core.review import impact
    previous = {
        "frontend": {
            "affectedPages": [{
                "page": "/report", "componentFile": "src/pages/Report/index.tsx",
                "menu": "支行分析/报告", "buttons": ["导出"],
                "displayRole": "main", "roleConfirmed": True, "source": "agent",
            }],
            "proxyGaps": [{
                "id": "frontend.proxy.unknown", "kind": "proxy-target-unknown",
                "file": "config/proxy.ts", "line": 9,
                "resolution": "https://gateway.example/focusone",
                "confirmed": True, "blocking": True,
            }],
        }
    }
    fresh = {
        "frontend": {
            "affectedPages": [{
                "page": "/report", "componentFile": "src/pages/Report/index.tsx",
                "menu": "", "buttons": [], "displayRole": "", "roleConfirmed": False,
                "source": "auto",
            }],
            "proxyGaps": [{
                "id": "frontend.proxy.unknown", "kind": "proxy-target-unknown",
                "file": "config/proxy.ts", "line": 9, "resolution": "unknown",
                "confirmed": False, "blocking": True,
            }],
        }
    }
    merged = impact.merge_human_fields(previous, fresh)
    page = merged["frontend"]["affectedPages"][0]
    gap = merged["frontend"]["proxyGaps"][0]
    record("重算后 menu / buttons / displayRole 保住",
           page.get("menu") == "支行分析/报告" and page.get("buttons") == ["导出"]
           and page.get("displayRole") == "main",
           json.dumps(page, ensure_ascii=False)[:120])
    record("重算后 source=agent 保住（不再当脚本候选）",
           page.get("source") == "agent", page.get("source"))
    record("重算后 proxyGaps 的确认结论与转发地址保住",
           gap.get("confirmed") is True and gap.get("resolution") != "unknown",
           json.dumps(gap, ensure_ascii=False)[:120])


# ── 8. 影响分析按实现范围收窄 ─────────────────────────────────────────────

def check_scope_narrowing():
    from board_core.review import impact
    write_json(os.path.join(FEATURE_DIR, "IMPLEMENTATION_SCOPE.json"), {
        "version": 1, "featureId": FEATURE,
        "implementationScope": "backend_only", "source": "user_confirmed",
    })
    record("读得到实现范围 backend_only",
           impact.implementation_scope(FEATURE_DIR) == "backend_only",
           impact.implementation_scope(FEATURE_DIR))
    frontend_repo = os.path.join(WORK, "web")
    os.makedirs(os.path.join(frontend_repo, "src", "pages", "Report"), exist_ok=True)
    write_text(os.path.join(frontend_repo, "src", "pages", "Report", "index.tsx"),
               "export default function Report() { return null; }\n")
    changed = ["src/pages/Report/index.tsx"] * 60
    pages, notes = impact.analyze_frontend(frontend_repo, changed, [],
                                           scope="backend_only")
    record("backend_only：前端改动不列成候选页面",
           not pages, u"%d 条候选" % len(pages))
    record("backend_only：说明里讲清楚为什么不列",
           any("backend_only" in note for note in notes),
           u"；".join(notes[:1]))
    pages2, notes2 = impact.analyze_frontend(frontend_repo, changed, [],
                                             scope="full_stack")
    record("改动文件过多时按「整树算成改动」处理并提示",
           not pages2 and any("没纳入 git 跟踪" in note for note in notes2),
           u"；".join(notes2[:1]))
    os.remove(os.path.join(FEATURE_DIR, "IMPLEMENTATION_SCOPE.json"))


# ── 9. 手写的追溯候选不被空结果覆盖 ────────────────────────────────────────

def check_traceability_preserved():
    from board_core.review import postverify_actions
    path = os.path.join(FEATURE_DIR, "review", "evidence",
                        "traceability-candidates.json")
    write_json(path, {"generatedAt": "2026-12-18 09:00:00",
                      "items": [{"requirement": "FR1-1", "code": "src/A.java"}]})
    write_text(os.path.join(FEATURE_DIR, "PRD.md"),
               "# PRD\n\n##### FR1: 名称\n\n###### 验收标准\n\n")
    result = postverify_actions.build_traceability_candidates(FEATURE_DIR, REPO)
    with io.open(path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    record("脚本没生成候选时，手写的候选映射不被清空",
           len(payload.get("items") or []) == 1,
           json.dumps(payload, ensure_ascii=False)[:140])


# ── 10. 服务日志里的编译痕迹也算编译证据 ───────────────────────────────────

def check_compile_from_service_log():
    from board_core.review import evidence
    log_path = os.path.join(FEATURE_DIR, "review", "logs", "service-backend.log")
    write_text(log_path,
               "[INFO] --- maven-compiler-plugin:3.8.1:compile ---\n"
               "[INFO] Compiling 45 source files to target/classes\n"
               "[INFO] BUILD SUCCESS\n")
    section = evidence.compile_from_service_log(FEATURE_DIR)
    record("认得服务日志里的编译（compile.txt 不在也能收编）",
           bool(section) and section.get("status") == "通过",
           json.dumps(section or {}, ensure_ascii=False)[:140])
    record("编译证据写明来源是服务日志（不伪装成独立编译）",
           bool(section) and section.get("source") == "service-log",
           (section or {}).get("source", ""))


# ── 11. pipeline 失败后把上一轮成功的证据放回原位 ──────────────────────────

def check_pipeline_restore():
    sys.path.insert(0, os.path.join(ROOT, "hooks"))
    import run_test_pipeline as pipeline
    evidence_dir = os.path.join(FEATURE_DIR, "review", "evidence")
    archive = os.path.join(evidence_dir, "history", "20261218-100000")
    write_json(os.path.join(archive, "unit-test.json"),
               {"outcome": "pass", "total": 4, "passed": 4, "failed": 0})
    write_json(os.path.join(archive, "differential-test.json"),
               {"outcome": "未完成", "cases": []})
    write_text(os.path.join(archive, "compile.txt"), "mvn compile\nexit_code=0\n")
    restored = pipeline._restore_archived_success(FEATURE_DIR, archive)
    record("上一轮成功的证据被放回原位",
           os.path.isfile(os.path.join(evidence_dir, "unit-test.json"))
           and os.path.isfile(os.path.join(evidence_dir, "compile.txt")),
           u"、".join(restored))
    record("上一轮失败的证据不放回（失败态不能被顶掉）",
           not os.path.isfile(os.path.join(evidence_dir, "differential-test.json")))


# ── 12. 插件给出的命令是字面绝对路径 ──────────────────────────────────────

def check_cmdline():
    from board_core.review import cmdline
    command = cmdline.script_command("post_verify.py", FEATURE_DIR, ["--http-only"])
    record("命令用字面绝对路径（宿主不拒）",
           cmdline.plugin_root().replace("\\", "/") in command
           and "$" not in command,
           command)
    record("命令带特性名与参数",
           FEATURE in command and "--http-only" in command, command)


# ── 13. 页面/库两套命名空间（数仓口径） ────────────────────────────────────

def check_namespace_split():
    from board_core.review import pageprobe
    from board_core.review import dataexec

    data_id = "D1"
    # **库里存中文枚举、页面显示另一个中文、接口传英文枚举码** —— 事故现场原样。
    item = {"id": data_id, "status": "已定位",
            "frontendFilters": [{
                "field": "cust_group_cd", "param": "custGroupCd",
                "value": "大众合计", "label": "客群",
                "pageValue": "customerGroup"}]}
    probe_record = {
        "pageRequest": {"path": "/my_page/org-group-query",
                        "params": {"custGroupCd": "customerGroup"}},
        "filterOptions": {"custGroupCd": [
            {"value": "customerGroup", "label": "客群"}]},
        "filterQuery": "select count(*) from org_business_group_cust_info_all "
                       "where cust_group_cd = '大众合计'",
        "rows": 1,
    }
    problems = pageprobe.check_item(item, probe_record, require_query=True)
    record("库层 value 与页面取值不相等时不再报错（两套命名空间）",
           not problems,
           u"；".join([one.get("message") or u"" for one in problems][:1]))

    # **没声明页面层取值时** —— 退回旧行为（用 value 比），仍要报出来。
    item_no_page = {"id": data_id, "status": "已定位",
                    "frontendFilters": [{
                        "field": "cust_group_cd", "param": "custGroupCd",
                        "value": "大众合计"}]}
    problems2 = pageprobe.check_item(item_no_page, probe_record, require_query=True)
    record("没声明页面层取值时仍会提示（不放过真问题）",
           any("不在页面实测取值里" in (one.get("message") or u"")
               for one in problems2),
           u"；".join([one.get("message") or u"" for one in problems2][:1]))

    # **库层字段与取值仍要出现在 filterQuery 里** —— 这条不放宽。
    no_db_query = dict(probe_record)
    no_db_query["filterQuery"] = "select count(*) from staff"
    problems3 = pageprobe.check_item(item, no_db_query, require_query=True)
    record("库层字段/取值没出现在 filterQuery 里仍要报错",
           any("filterQuery" in (one.get("message") or u"")
               for one in problems3),
           u"；".join([one.get("message") or u"" for one in problems3][:1]))

    # **造数引擎要认 pageValue** —— 否则归一化时这个字段会被丢掉。
    normalized = dataexec._validate_frontend_filters(item, {
        "columns": ["cust_group_cd"], "values": [["大众合计"]]})
    record("造数引擎保留 pageValue（页面层取值不丢）",
           bool(normalized) and any(
               (entry.get("pageValue") == "customerGroup")
               for entry in (normalized or [])),
           json.dumps(normalized, ensure_ascii=False)[:160])


# ── 14. 401 签名排查五步路径 ────────────────────────────────────────────────

def check_signature_guidance():
    from board_core.review import probe
    text = probe._signature_guidance()
    steps = [u"密钥从哪来", u"密文怎么解", u"payload 怎么拼",
             u"用框架现成的签名工具类", u"比对服务端日志"]
    missing = [step for step in steps if step not in text]
    record("401 给的是五步排查路径（不是一句「去核对签名」）",
           not missing, u"缺：%s" % u"、".join(missing))
    record("指引里点明「别拿测试代码里硬编码的 pk 试」",
           u"硬编码" in text)


# ── 15. query_json_fields 接受点号数组下标 ──────────────────────────────────

def check_query_json_fields():
    sys.path.insert(0, os.path.join(ROOT, "hooks"))
    import query_json_fields as qjf
    document = {"deferredIssues": [{"message": "第一条"}, {"message": "第二条"}],
                "field": {"0": "这是个键"}}
    dotted = qjf.query_fields(document, ["deferredIssues.0.message"])
    bracketed = qjf.query_fields(document, ["deferredIssues[0].message"])
    record("点号数组下标与方括号等价（a.0.b == a[0].b）",
           list(dotted.values()) == list(bracketed.values()),
           json.dumps(dotted, ensure_ascii=False))
    try:
        qjf.query_fields(document, ["deferredIssues.9.message"])
        record("越界的数组下标报错清楚（不是「字段不存在」）", False)
    except qjf.QueryError as error:
        record("越界的数组下标报错清楚（不是「字段不存在」）",
               "array index 9" in str(error), str(error))


# ── 16. evidence_check 超长只回摘要 ─────────────────────────────────────────

def check_summary_mode():
    from board_core.review import evcheck
    problems = [{"area": "证据", "level": evcheck.ERROR,
                 "message": u"很长的一条问题 %d" % index} for index in range(400)]
    result = {"problems": problems, "notes": []}
    full = evcheck.summarize(result)
    brief = evcheck.summarize(result, max_chars=2000)
    record("摘要模式比全文短很多", len(brief) <= 2000 * 1.3 and len(brief) < len(full),
           u"%d → %d 字符" % (len(full), len(brief)))
    record("摘要模式仍给出总条数", u"400 处要改" in brief, brief.splitlines()[0])
    record("摘要模式指向完整清单",
           u"selfcheck.json" in brief or u"还有" in brief,
           brief.splitlines()[-1])


def main():
    server, base_url = start_server()
    try:
        build_workspace(base_url)
        check_node_inference()
        check_node_scoped_selfcheck()
        check_probe_freshness(base_url)
        check_credentials()
        check_guard_readonly()
        check_tried()
        check_merge_human_fields()
        check_scope_narrowing()
        check_traceability_preserved()
        check_compile_from_service_log()
        check_pipeline_restore()
        check_cmdline()
        check_namespace_split()
        check_signature_guidance()
        check_query_json_fields()
        check_summary_mode()
    finally:
        server.shutdown()

    failed = [item for item in RESULTS if not item[1]]
    print("\n%d 项断言，%d 通过，%d 失败" % (
        len(RESULTS), len(RESULTS) - len(failed), len(failed)))
    if failed:
        for name, _ok, detail in failed:
            print("  [FAIL] %s  %s" % (name, detail))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
