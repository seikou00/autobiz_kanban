# -*- coding: utf-8 -*-
"""**真实场景验收**：按用户实测的前端仓库形态跑一次 proxy 端口检查。

不是「单测全绿就算」—— 这里造一个**结构与用户实测一致**的前端仓库
（``config/proxy.ts`` + ``nginx.conf``，13 条 target：1 条本后端 8080、
若干网关 443、若干别的应用 80），真跑 ``check_launch_port_alignment``，
看它到底报不报、判定依据写没写进产物。

跑法::

    py -3 scripts/verify_proxy_alignment.py
"""

import io
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import preflight  # noqa: E402

# **用户实测的前端代理配置**（13 条 target 里只有 1 条是本后端）。
PROXY_TS = u"""export default {
  server: {
    proxy: {
      '/focusone': { target: 'http://127.0.0.1:8080', changeOrigin: true },
      '/focusone/auth': { target: 'https://gateway.example.com' },
      '/assistantui': { target: 'https://gateway.example.com' },
      '/wpcui': { target: 'https://gateway.example.com' },
      '/wmlogproxyui': { target: 'http://127.0.0.1:80' },
      '/wmpcnewui': { target: 'http://127.0.0.1:80' },
      '/accadmin': { target: 'http://127.0.0.1:80' },
      '/accreport': { target: 'http://127.0.0.1:80' },
      '/psz.ks3': { target: 'http://127.0.0.1:80' },
    },
  },
};
"""

NGINX_CONF = u"""server {
  listen 443;
  location /focusone/auth { proxy_pass https://gateway.example.com; }
  location /assistantui { proxy_pass https://gateway.example.com; }
  location /wmlogproxyui { proxy_pass http://127.0.0.1:80; }
  location /accadmin { proxy_pass http://127.0.0.1:80; }
}
"""


def _write(path, text):
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    handle = io.open(path, "w", encoding="utf-8", newline="\n")
    try:
        handle.write(text)
    finally:
        handle.close()


def _write_json(path, payload):
    _write(path, json.dumps(payload, ensure_ascii=False, indent=2))


def main():
    root = tempfile.mkdtemp(prefix="proxy-verify-")
    feature_dir = os.path.join(root, "feature")
    review = os.path.join(feature_dir, "review")
    frontend = os.path.join(root, "frontend")
    os.makedirs(review)
    os.makedirs(os.path.join(frontend, "config"))

    _write(os.path.join(frontend, "config", "proxy.ts"), PROXY_TS)
    _write(os.path.join(frontend, "nginx.conf"), NGINX_CONF)
    _write_json(os.path.join(review, "test-targets.json"), {
        "backend": {"path": os.path.join(root, "backend"),
                    "launch": "mvn spring-boot:run",
                    "baseUrl": "http://127.0.0.1:8080/focusone"},
        "frontend": {"path": frontend, "launch": "npm run dev",
                     "baseUrl": "http://127.0.0.1:15173"},
    })

    print("=" * 70)
    print("场景：后端 8080/focusone；前端有网关 443 与别的应用 80 的代理")
    print("=" * 70)
    problems = preflight.check_launch_port_alignment(feature_dir)
    errors = [item for item in problems if item.get("level") == preflight.ERROR]
    print("报出的 ERROR 条数：%d" % len(errors))
    for item in errors:
        print("  - %s" % item["message"])

    record_path = os.path.join(review, "evidence", "proxy-port-alignment.json")
    if not os.path.isfile(record_path):
        print("!! 没落判定依据产物：%s" % record_path)
        shutil.rmtree(root, ignore_errors=True)
        return 1
    handle = io.open(record_path, "r", encoding="utf-8")
    try:
        record = json.load(handle)
    finally:
        handle.close()

    print("")
    print("判定依据（scannerFacts）：")
    for fact in record["scannerFacts"]:
        print("  %-14s %s:%s  target=%s"
              % (fact["verdict"], fact["file"], fact["line"], fact["target"]))
        print("      %s" % fact["reason"])
    print("")
    print("摘要：%s" % record["summary"])

    shutil.rmtree(root, ignore_errors=True)
    if errors:
        print("")
        print("!! 仍有 %d 条误报 —— 不符合预期" % len(errors))
        return 1
    print("")
    print("OK —— 网关与别的应用的 proxy 不再被当成端口冲突。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
