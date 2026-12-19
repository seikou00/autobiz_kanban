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


HARNESS = r"""
<script>
(function(){
 function check(value, name){if(!value)throw Error(name)}
 try{
  check(document.documentElement.scrollWidth<=window.innerWidth,"overflow");
  if(location.hash!=="#again"){
   $("graph").children[1].click();
   check($("detail").textContent.includes("findOrCreate"),"diff");
   check($("detail").querySelector(".hit").textContent.includes("findOrCreate"),"highlight");
   $("detail").querySelectorAll("button")[2].click();
   $("unread").click();
   check($("list").querySelectorAll("button").length===2,"unread");
   $("unread").click();
   $("detail").querySelector("textarea").value="please-check";
   Object.defineProperty(navigator,"clipboard",{value:null});
   $("detail").querySelector(".primary").click();
   check($("detail").querySelector("textarea[readonly]").value.includes("please-check"),"copy");
   location.hash="again";location.reload();
  }else{
   check($("progress").textContent.includes("1 / 3"),"restore");
   $("fresh").click();check($("layout").hidden,"fresh");
   $("fresh").click();$("detail").querySelectorAll("button")[1].click();
   check($("detail").textContent.includes("findOrCreate"),"next");
   document.body.setAttribute("data-test","passed");
  }
 }catch(err){document.body.setAttribute("data-test","error-"+err.message)}
})();
</script>
"""


@unittest.skipUnless(os.environ.get("REVIEW_TEST_BROWSER"), "set REVIEW_TEST_BROWSER for real browser smoke tests")
class BrowserTest(unittest.TestCase):
    def test_offline_page(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            page = root / "index.html"
            page.write_text(html_page(sample()).replace("</body>", HARNESS+"</body>"), encoding="utf-8")
            for width in (1320, 400):
                with self.subTest(width=width):
                    out = subprocess.run([os.environ["REVIEW_TEST_BROWSER"], "--headless",
                                          "--user-data-dir="+str(root / str(width)), "--disable-extensions",
                                          "--no-first-run", "--disable-background-networking", "--disable-sync",
                                          "--window-size="+str(width)+",900", "--virtual-time-budget=3000",
                                          "--dump-dom", page.as_uri()], capture_output=True, timeout=40)
                    self.assertIn(b'<body data-test="passed"', out.stdout,
                                  out.stdout.split(b"<body", 1)[-1][:180] or out.stderr[-300:])
