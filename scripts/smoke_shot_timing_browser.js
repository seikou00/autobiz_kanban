// -*- coding: utf-8 -*-
/**
 * **真跑一遍截图时机** —— 用真实浏览器验证「组件没渲染完就截图」这个坑。
 *
 * **为什么要有这个脚本**：本轮的失败图是「日历面板敞着压住主体 + 表格还是
 * 骨架屏」—— 单测与静态校验都看不出来，**只有真跑浏览器**才知道
 * 旧写法拍成什么样、新写法拍成什么样。
 *
 * 造一个最小页面：
 * - 点「查询」后，表格**延迟 1.2 秒**才出数据，延迟期间显示骨架屏；
 * - 点开日历面板后**不点格子**，面板一直开着（像 antd 点到禁用格那样）。
 *
 * 跑两份脚本（同一个浏览器、同一个页面）：
 *   A —— **旧写法**（不等加载就拍 + 浮层不关）→ 拍到半成品；
 *   B —— **新写法**（等骨架屏消失 + 关浮层）→ 拍到完整画面。
 *
 * **结论不靠肉眼看图**，靠**页面里的事实**（几行数据、有没有骨架屏、
 * 浮层开没开）。
 *
 * **跑法**（插件根目录）：
 *
 *     npm install playwright@1.65.2 --no-save
 *     node scripts/smoke_shot_timing_browser.js
 *
 * **用本机 Edge**（不额外下载浏览器）—— 改成 chrome 通道同理。
 * 依赖装不上时**跳过即可** —— 这个脚本是补充证据，不是唯一把关。
 */
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const http = require('http');

const OUT = __dirname;
const PORT = 8731;

const PAGE = `<!doctype html>
<html><head><meta charset="utf-8"><style>
body { margin: 0; font-family: "Microsoft YaHei", sans-serif; }
table { border-collapse: collapse; width: 900px; }
td, th { border: 1px solid #ccc; padding: 6px 10px; }
.skeleton { background: #eee; height: 18px; }
.picker { position: absolute; left: 300px; top: 120px; background: #fff;
  border: 1px solid #999; padding: 8px; z-index: 10; width: 180px; }
</style></head><body>
<h2>存量及增量</h2>
<div><label>统计日期 <input id="date" readonly value=""></label></div>
<button id="query">查询</button>
<table><thead><tr><th>支行名称</th><th>存量</th></tr></thead>
<tbody id="rows"></tbody></table>
<div id="picker" class="picker" style="display:none">2026年11月<br>29日
  <button id="closePicker">关闭</button></div>
<script>
document.getElementById('query').onclick = function () {
  var rows = document.getElementById('rows');
  rows.innerHTML = '<tr><td class="skeleton"></td><td class="skeleton"></td></tr>';
  setTimeout(function () {
    rows.innerHTML = '<tr><td>深圳高新园科创支行</td><td>995054</td></tr>' +
                     '<tr><td>深圳蛇口支行</td><td>916774</td></tr>';
  }, 1200);
};
document.getElementById('date').onclick = function () {
  document.getElementById('picker').style.display = 'block';
};
// **像 antd 一样**：日历面板只有关掉按钮/点外部才收，ESC 不管用
// —— 这是**实测过的页面行为之一**（也有页面 ESC 一下就收起）。
// 所以模板里的 closeOverlays() 按完 ESC 还要**断言浮层没了**，
// 收不掉就明确报出来，不能拍一张浮层压着主体的图当「通过」的证据。
document.getElementById('closePicker').onclick = function () {
  document.getElementById('picker').style.display = 'none';
};
</script></body></html>`;

function serve() {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(PAGE);
    });
    server.listen(PORT, '127.0.0.1', () => resolve(server));
  });
}

async function facts(page) {
  return await page.evaluate(() => ({
    rows: document.querySelectorAll('#rows tr').length,
    skeleton: document.querySelectorAll('.skeleton').length,
    pickerVisible: (function () {
      const p = document.getElementById('picker');
      return !!p && p.style.display !== 'none';
    })(),
  }));
}

(async () => {
  const server = await serve();
  const browser = await chromium.launch({ channel: 'msedge' });
  const results = {};

  // ── A：旧写法 —— 不等加载就拍，浮层也不关 ──────────────────────────
  {
    const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
    await page.goto('http://127.0.0.1:' + PORT + '/', { waitUntil: 'domcontentloaded' });
    await page.click('#query');
    await page.click('#date');            // 日历面板开着
    await page.waitForTimeout(300);       // 骨架屏还在
    await page.screenshot({ path: path.join(OUT, 'shot-old.png') });
    results.old = await facts(page);
    await page.close();
  }

  // ── B：新写法 —— 等骨架屏消失 + 关浮层 ─────────────────────────────
  {
    const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
    await page.goto('http://127.0.0.1:' + PORT + '/', { waitUntil: 'domcontentloaded' });
    await page.click('#query');
    await page.click('#date');
    await page.locator('.skeleton').first().waitFor({ state: 'hidden', timeout: 8000 });
    await page.keyboard.press('Escape');
    // **ESC 关不掉日历面板** —— 像 antd 一样，得点关闭按钮
    await page.click('#closePicker');
    await page.locator('#picker').first().waitFor({ state: 'hidden', timeout: 5000 });
    await page.screenshot({ path: path.join(OUT, 'shot-new.png') });
    results.new = await facts(page);
    await page.close();
  }

  await browser.close();
  server.close();

  console.log('旧写法截图时：rows=' + results.old.rows
              + ' skeleton=' + results.old.skeleton
              + ' 浮层开着=' + results.old.pickerVisible);
  console.log('新写法截图时：rows=' + results.new.rows
              + ' skeleton=' + results.new.skeleton
              + ' 浮层开着=' + results.new.pickerVisible);
  console.log('shot-old.png=' + fs.statSync(path.join(OUT, 'shot-old.png')).size + ' 字节'
            + '  shot-new.png=' + fs.statSync(path.join(OUT, 'shot-new.png')).size + ' 字节');

  // ── 判定 ──────────────────────────────────────────────────────────
  const ok = results.old.skeleton > 0 && results.old.pickerVisible
             && results.new.rows >= 2 && results.new.skeleton === 0
             && !results.new.pickerVisible;
  console.log(ok ? 'PASS：旧写法拍到半成品，新写法拍到完整画面'
                 : 'FAIL：与预期不符');
  process.exit(ok ? 0 : 1);
})();
