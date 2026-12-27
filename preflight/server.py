"""本机网页界面：只监听 127.0.0.1；打开页面要用终端里带口令的链接，写操作另需页面内的令牌。"""
from __future__ import annotations

import json
import secrets
import socket
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from . import actions, report
from .context import Project


def serve(load: Callable[[], Project], port: int = 8765, open_browser: bool = True):
    """load 每次请求都重新读配置与论文，避免网页开着时 PDF 被替换而仍显示旧结论。"""
    for port in range(port, port + 20):              # 端口被占用时顺延
        with socket.socket() as t:
            if t.connect_ex(("127.0.0.1", port)):
                break
    token, key = secrets.token_urlsafe(24), secrets.token_urlsafe(16)
    lock = threading.Lock()                          # MuPDF 与台账写入都要求串行
    cache: dict[str, dict] = {}

    def pages(prj):
        rep = report.load(prj)
        k = f"{(rep or {}).get('sha')}|{prj.paper.sha256}"
        if k not in cache:
            cache.clear()
            cache[k] = report.page_images(prj, rep) if (rep or {}).get("inputs", {}).get("pdf") == prj.paper.sha256 else {}
        return cache[k]
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class H(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype):
            b = body.encode()
            self.send_response(code)
            for k, v in (("Content-Type", ctype + "; charset=utf-8"), ("Content-Length", str(len(b))), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                         ("X-Frame-Options", "DENY"), ("Referrer-Policy", "no-referrer"),
                         ("Content-Security-Policy", "default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.headers.get("Host") not in hosts:           # 防 DNS 重绑定
                return self._send(403, "forbidden", "text/plain")
            u = urlsplit(self.path)
            if u.path != "/":
                return self._send(404, "not found", "text/plain")
            if not secrets.compare_digest(parse_qs(u.query).get("k", [""])[0].encode(), key.encode()):
                return self._send(403, "请使用终端里打印的完整链接打开", "text/plain")
            try:
                with lock:
                    prj = load()
                    page = report.html(report.view(prj, True, token, pages(prj)))
            except Exception as e:
                return self._send(500, f"无法读取项目：{e}", "text/plain")
            self._send(200, page, "text/html")

        def do_POST(self):
            if self.headers.get("Host") not in hosts or not secrets.compare_digest(self.headers.get("X-Preflight-Token", "").encode("utf-8", "replace"), token.encode()):
                return self._send(403, json.dumps({"error": "令牌无效，请刷新页面"}), "application/json")
            n = int(self.headers.get("Content-Length", 0))
            if n > 3_000_000:
                return self._send(413, json.dumps({"error": "内容过大"}), "application/json")
            try:
                b = json.loads(self.rfile.read(n))
                with lock:
                    prj = load()
                    name = self.path.removeprefix("/api/")
                    kw = {"actor": str(b.get("actor", "")).strip(), "ssh_key": b.get("ssh_key") or None}
                    if name == "answer":
                        actions.answer(prj, b.get("answers"), b.get("tier"), b.get("ai_stages"), b.get("ai_note"), **kw)
                    elif name == "explain":
                        actions.explain(prj, b["fingerprint"], b["text"], **kw)
                    elif name == "waive":
                        actions.waive(prj, b["fingerprint"], b["text"], role=b.get("role", "advisor"), **kw)
                    elif name == "sign":
                        actions.sign(prj, b["role"], image=b.get("image", ""), **kw)
                    else:
                        return self._send(404, json.dumps({"error": "未知操作"}), "application/json")
                    report.write(prj)
                    v = report.view(prj, True, token, pages(prj))
                self._send(200, json.dumps(v, ensure_ascii=False), "application/json")
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}, ensure_ascii=False), "application/json")

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    load()                                           # 配置有错就在这里报，不要等到打开网页
    url = f"http://127.0.0.1:{port}/?k={key}"
    print(f"审核界面（链接含本次口令，请勿转发；Ctrl-C 退出）：\n  {url}\n", flush=True)
    if open_browser:
        threading.Timer(0.4, webbrowser.open, (url,)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
