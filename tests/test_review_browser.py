"""Optional offline interaction smoke test. Set REVIEW_TEST_BROWSER to Chrome or Edge."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from hooks.review_render import html_page


def sample():
    units = [dict(id="T001", repo="orders", title="重复提交只生成一张订单", batch="B001", status="实现已登记",
                  checks=["生产编译通过", "重复请求尚未验证"], refs=["SCN-001"])]
    files, items = [], []
    for n, (label, source, target, question, filename, code) in enumerate([
        ("拦截重复点击", "订单页面", "订单接口", "请求还未结束时，再次点击会发送请求吗？", "OrderForm.tsx", "if (pending) return"),
        ("复用订单", "订单接口", "订单服务", "网络超时重试会写入第二张订单吗？", "OrderService.java", "return orders.findOrCreate(key);"),
        ("保存订单", "订单服务", "订单表", "并发请求能否绕过唯一约束？", "orders.sql", "CREATE UNIQUE INDEX request_id ON orders (user_id, request_id);")
    ]):
        files.append(dict(repo="orders", path="src/"+filename, kind="修改", reason="", version=str(n), units=["T001"],
                          hunks=[[[12, 12, "    // submit"], [13, 0, "    submit();"], [0, 13, "    "+code]]]))
        items.append(dict(number=n+1, file=n, key="item"+str(n), label=label, source="AI 说明",
                          question=question, level=0, before="直接提交订单", after=label, diagram="sequence",
                          scene="提交订单", line=13, side="new", order=n, relation=label,
                          **{"from": source, "to": target}))
    return dict(scope="test", feature="订单提交与重试", phase="进行中", mode="standard", revision="v1",
                files=files, items=items, units=units, warnings=[], criteria=["重复提交只生成一张订单"])


def permission_report(with_flow=False):
    data = sample()
    data.update(feature="协议报表查询（演示）", mode="lite-v1", goal="按岗位范围查询协议报表，支持筛选和分页。",
                review="按登录人的数据范围筛选协议，超出范围的请求不返回明细。", files=[], items=[],
                criteria=["超出数据范围时不返回明细。"])
    data["units"][0].update(title=".", repo="report", checks=[], batch="")
    for n in range(60):
        high = n < 40
        code = "if (!scope.contains(org)) return emptyPage();" if n == 0 else (
            '    @GetMapping("/agreements")' if n == 1 else "return reports.page(filter);" if n == 2 else
            "checkPermission();" if high else "int size = 20;")
        data["files"].append(dict(repo="report", path=f"src/reports/Report{n}.java", kind="修改", reason="",
                                  version=str(n), units=["T001"], hunks=[[[0, 13, code]]]))
        data["items"].append(dict(number=n+1, file=n, key=f"rule{n}", label="访问权限" if high else "其他改动",
                                  source="规则提示" if high else "待说明", question="请核对范围", level=0 if high else 2,
                                  diagram="flow", scene="变更阅读路线", line=13, side="new", order=n))
    if with_flow:
        for n, (idx, start, end, branch, result) in enumerate([
            (1, "查询协议报表", "校验机构范围", "提交筛选条件", "查询入口接收机构和分页条件。"),
            (0, "校验机构范围", "返回空页", "超出范围", "所选机构超出登录人范围时，直接返回空页。"),
            (2, "校验机构范围", "分页返回协议", "范围内", "按筛选条件查询协议，只返回当前页。"),
        ]):
            data["items"].append(dict(key=f"step{n}", number=61+n, file=idx, source="AI 说明",
                                      scene="协议报表查询", diagram="flow", order=n, line=13, side="new", level=1,
                                      label=end, branch=branch, before="直接按请求条件查询", after=result,
                                      question="切换机构后能否看到范围外的明细？", **{"from": start, "to": end}))
    return data


def assertions(body):
    return r"""<script>
    (async function(){
      const q=(selector,root=document)=>root.querySelector(selector);
      const action=(name,root=document)=>q('[data-action="'+name+'"]',root);
      const tick=()=>new Promise(resolve=>setTimeout(resolve,30));
      async function expand(block){block.open=true;await tick();}
      function check(test,msg){if(!test)throw Error(msg)}
      function fit(){check(document.documentElement.scrollWidth<=innerWidth,"overflow at "+innerWidth)}
      function result(status){
        document.body.dataset.test=status;
        if(parent!==window)parent.postMessage({status,width:innerWidth},"*");
      }
      try{
        fit();
        check($("navigation").open===(innerWidth>760),"responsive nav");
        """ + body + r"""
        fit();result("passed");
      }catch(err){result("error-"+err.message)}
    })();
    </script>"""


class ReviewGuideTemplateTest(unittest.TestCase):
    def test_direct_open_contract_keeps_relative_markdown_link_csp_and_mobile_layout(self):
        template = (Path(__file__).resolve().parents[1] / "hooks/review_guide.html").read_text(encoding="utf-8")
        self.assertIn('<a href="./INDEX.md">Markdown</a>', template)
        self.assertIn("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'", template)
        self.assertIn("@media(max-width:760px)", template)
        self.assertIn(".layout{grid-template-columns:minmax(0,1fr)", template)


@unittest.skipUnless(os.environ.get("REVIEW_TEST_BROWSER"), "set REVIEW_TEST_BROWSER for real browser smoke tests")
class BrowserTest(unittest.TestCase):
    def test_offline_page(self):
        self.check_page(sample(), assertions("""
          if(location.hash!=="#again"){
            check(document.querySelectorAll('[data-action="highlight"]').length===3,"three highlights");
            check($("detail").dataset.itemKey==="item0","initial decision");
            check(!$("graph")&&!$("map").open&&$("detail").contains($("map")),"lazy map");
            check(!q(".diff",action("full-diff"))&&!q(".check .check",$("detail")),"lazy detail");
            await expand($("map"));
            q('[data-action="node"][data-item-key="item1"]').click();
            check(q(".hit",$("detail")).textContent.includes("findOrCreate"),"graph highlight");
            await expand(action("full-diff"));check(!!q(".diff",action("full-diff")),"full diff");
            await expand(action("evidence"));check(action("evidence").textContent.includes("生产编译通过"),"evidence");
            action("seen").click();$("unread").click();
            check(!q('[data-item-key="item1"]',$("list")),"unread");
            $("unread").click();
            q('[data-action="highlight"][data-item-key="item1"]').click();
            q("textarea",$("detail")).value="please-check";
            Object.defineProperty(navigator,"clipboard",{value:null});
            action("copy").click();
            check(q("textarea[readonly]",$("detail")).value.includes("please-check"),"copy fallback");
            check(JSON.parse(localStorage.getItem(storeKey)).seen.join()==="item1","original key");
            location.hash="again";location.reload();return;
          }
          check($("progress").textContent.includes("1 / 3"),"restore");
          $("fresh").click();check($("layout").hidden,"fresh");
          q('[data-action="highlight"][data-item-key="item0"]').click();
          check(!$("layout").hidden&&!$("fresh").checked,"jump from empty");
          const list=$("list").firstElementChild;
          action("next").click();
          check($("detail").dataset.itemKey==="item1"&&$("list").firstElementChild===list,"next reused nav");
          action("prev").click();check($("detail").dataset.itemKey==="item0","previous");
        """))

    def test_lite_no_notes(self):
        self.check_page(permission_report(), assertions("""
          check($("highlights").hidden&&$("detail").dataset.itemKey==="rule0","risk before summary");
          check($("risks").querySelectorAll("button").length===1&&$("risks").textContent.includes("40"),"risks");
          action("summary").click();
          check(!action("seen")&&$("detail").textContent.includes("未记录验证"),"summary evidence");
          check($("detail").textContent.includes("非运行时调用链"),"static");
          action("clue").click();
          check(q(".hit",$("detail")).textContent.includes("scope"),"guard-location");
          action("risk").click();
          const select=action("locations");
          check(select.options.length===41,"all locations");
          select.value="rule39";select.dispatchEvent(new Event("change"));
          check($("detail").textContent.includes("Report39.java"),"last risk");
          action("seen").click();
          check($("risks").textContent.includes("未读 39"),"risk-count");
          const stored=JSON.parse(localStorage.getItem(storeKey));
          check(stored.seen.length===1&&stored.current.length===60&&!JSON.stringify(stored).includes("synthetic:"),"separate");
          $("unread").click();check(!action("summary"),"filters");
        """))

    def test_mixed_flow_and_risks(self):
        self.check_page(permission_report(True), assertions("""
          check($("detail").dataset.itemKey==="step0","business first");
          check(!q("#graph"),"cold graph");
          await expand($("map"));
          check($("graph").querySelectorAll(".fork button").length===2,"fork");
          q('.fork [data-item-key="step1"]').click();await tick();
          check($("detail").textContent.includes("直接返回空页"),"after");
          check($("map").open&&$("graph").textContent.includes("分页返回协议"),"scene preserved");
          action("risk").click();
          check(!$("map")&&$("detail").dataset.itemKey==="rule0","risk focus");
          action("summary").click();check($("detail").textContent.includes("非运行时调用链"),"summary");
        """))

    def test_order_only_legacy(self):
        data = sample()
        del data["units"]
        for i in data["items"]:
            i.pop("from")
            i.pop("to")
            i["diagram"] = "flow"
        self.check_page(data, assertions("""
          await expand($("map"));
          check($("graph").querySelectorAll("button").length===3,"steps");
          check(!$("graph").querySelector(".line,.edge,.arrow"),"no invented links");
        """), legacy=True)

    def test_visit_groups_and_proof(self):
        from tests.test_review_visit import build, visit_inputs
        self.check_page(build(visit_inputs()), assertions("""
          check($("counts").textContent.includes("23 个文件")&&$("counts").textContent.includes("1 个业务场景"),"counts");
          check($("verification-summary").textContent.includes("T004"),"verification gap");
          check(!q("#units .check")&&!q("#graph"),"lazy evidence and graph");
          action("more").click();check($("more").childElementCount===18,"remaining");
          action("more").click();
          await expand($("map"));check($("graph").classList.contains("steps")&&!q("#graph .line"),"fragmented");
          check(document.querySelectorAll('[data-summary-key]').length===1,"dedup");
          const shared=action("summary");
          check(shared.textContent.includes("T003、T004")&&shared.textContent.includes("12 条"),"summary units");
          shared.click();action("clue").click();
          check(q(".hit").textContent.includes("invalid"),"shared clue");
          if(!$("navigation").open)await expand($("navigation"));
          for(const [kind,n] of [["sql",8],["i18n",10]]){
            const group=q('[data-group="'+kind+'"]');
            check(!group.open&&!q("button",group),"lazy "+kind);
            await expand(group);
            check(group.querySelectorAll("button").length===n,"members "+kind);
            check(!group.textContent.includes("ownerDetails"),"isolated family");
            if(kind==="sql")check(group.textContent.includes("优先 2")&&group.textContent.includes("schema.sql"),"destructive SQL");
            fit();
          }
          q('[data-group="i18n"] button').click();
          check($("detail").textContent.includes("messages_de.properties"),"group jump");
          await expand($("proof"));
          check($("units").textContent.includes("需求依据")&&$("units").textContent.includes("决策依据"),"categories");
          const review=action("review",$("units"));await expand(review);
          check(review.textContent.includes("保留末尾说明。"),"long review");
          $("unit").value="T004";$("unit").dispatchEvent(new Event("change"));
          check(action("summary").textContent.includes("T003、T004"),"shared filter");
          action("summary").click();check($("detail").textContent.includes("无匹配的验证证据"),"separate receipts");
        """))

    def check_page(self, data, harness, legacy=False):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            page = root / "index.html"
            if legacy:
                import json
                template = (Path(__file__).resolve().parents[1] / "hooks/review_guide.html").read_text(encoding="utf-8")
                content = template.replace("/*REVIEW_DATA*/{}", json.dumps(data).replace("<", r"\u003c"), 1)
            else:
                content = html_page(data)
            page.write_text(content.replace("</body>", harness+"</body>"), encoding="utf-8")
            for width in (1320, 768, 400):
                with self.subTest(width=width):
                    out = subprocess.run([os.environ["REVIEW_TEST_BROWSER"], "--headless",
                                          "--user-data-dir="+str(root / str(width)), "--disable-extensions",
                                          "--no-first-run", "--disable-background-networking", "--disable-sync",
                                          "--window-size="+str(width)+",900", "--virtual-time-budget=3000",
                                          "--dump-dom", page.as_uri()], capture_output=True, timeout=40)
                    self.assertEqual(out.returncode, 0, out.stderr[-300:])
                    self.assertIn(b'<body data-test="passed"', out.stdout,
                                  out.stdout.split(b"<body", 1)[-1][:180] or out.stderr[-300:])
