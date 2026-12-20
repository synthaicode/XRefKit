"""Loopback-only console for the standalone, read-only pilot."""

import json
import re
import secrets
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import TCPServer
from threading import Lock

from xrefkit.dashboard import DashboardServer


class _PilotServer(DashboardServer):
    allow_reuse_address = False

    def server_bind(self):
        # Avoid HTTPServer's hostname lookup in the offline environment.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address

    def handle_error(self, request, client_address):
        # Never print request failures or tracebacks to the launcher console.
        pass


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


class _Handler(BaseHTTPRequestHandler):
    server: _PilotServer

    def log_message(self, format, *args):
        pass

    def _reply(self, code, data, media="application/json"):
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", media + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", (
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        ))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        # Also cover errors raised by the HTTP parser and unknown methods.
        self._reply(code, b'{}')

    def _header(self, name):
        values = self.headers.get_all(name, [])
        return values[0] if len(values) == 1 else ""

    def _allowed(self):
        host = f"127.0.0.1:{self.server.server_port}"
        # BaseHTTPRequestHandler normalizes leading double slashes.
        if (self.request_version not in ("HTTP/1.0", "HTTP/1.1")
                or self.requestline.split()[1] != self.path
                or self._header("Host") != host
                or "Transfer-Encoding" in self.headers
                or "Content-Encoding" in self.headers):
            return False
        if self.command == "GET":
            return "Content-Length" not in self.headers
        token = self._header("X-Pilot-Token")
        return (self._header("Origin") == "http://" + host
                and token.isascii()
                and secrets.compare_digest(token, self.server.csrf_token))

    def do_GET(self):
        if not self._allowed():
            return self.send_error(403)
        if self.path != "/":
            return self.send_error(404)
        self._reply(200, _PAGE, "text/html")

    def do_POST(self):
        if not self._allowed():
            return self.send_error(403)
        if self.path not in ("/submit", "/status"):
            return self.send_error(404)
        if not re.fullmatch(r'application/json(?:\s*;\s*charset=(?:utf-8|"utf-8"))?',
                            self._header("Content-Type"), re.ASCII | re.I):
            return self.send_error(415)
        length = self._header("Content-Length")
        if not re.fullmatch("[0-9]{1,4}", length) or int(length) > 8192:
            return self.send_error(400)
        try:
            raw = self.rfile.read(int(length))
            if len(raw) != int(length):
                raise ValueError
            body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
            if self.path == "/status":
                if body != {}:
                    raise ValueError
            else:
                if (not isinstance(body, dict) or set(body) != {"prompt"}
                        or not isinstance(body["prompt"], str)):
                    raise ValueError
                body["prompt"].encode("utf-8")  # Reject unpaired JSON surrogates.
        except (ValueError, RecursionError, OSError):
            return self.send_error(400)

        try:
            with self.server.pilot_lock:
                pilot = self.server.pilot
                result = pilot.status() if self.path == "/status" else pilot.submit(body["prompt"])
                data = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except Exception:
            return self._reply(500, json.dumps({
                "status": "stopped", "message": "処理を停止しました。試験担当者にご連絡ください。"
            }).encode())
        self._reply(200, data)


def make_server(pilot, repo: Path, state: Path) -> DashboardServer:
    server = _PilotServer(("127.0.0.1", 0), _Handler, root=repo,
                          sessions_dir=state, mcp_audit_log=state / "unused.jsonl")
    server.pilot = pilot
    server.pilot_lock = Lock()
    return server


_PAGE = """<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>README.md の調査 | XRefKit Console</title>
<style>
* { box-sizing:border-box }
body { margin:0; background:#f6f8fb; color:#172033;
  font:16px/1.7 "BIZ UDPGothic","Meiryo","Segoe UI",sans-serif; overflow-wrap:anywhere }
header { background:white; border-bottom:1px solid #d6deea }
nav,main { width:min(1040px,92%); margin:auto }
nav,.actions { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap }
nav { padding:18px 0; font:700 20px "Segoe UI",sans-serif }
nav b,#state { display:inline-block; border-radius:6px; padding:4px 10px;
  background:#eaf1ff; color:#174bb9; font:bold 14px/1.7 "Meiryo",sans-serif }
nav b,#state[data-value=hold] { background:#fff3db; color:#92400e }
#state[data-value=done] { background:#dcfce7; color:#166534 }
#state[data-value=stopped] { background:#ffe4e6; color:#9f1239 }
main { padding:32px 0 56px }
h1,h2,h3,p,dl { margin:0 0 12px }
h1 { font-size:clamp(24px,4vw,32px) }
h2,label { font-weight:bold; font-size:20px }
h3 { font-size:17px; margin-top:20px }
p,dt,.actions span { color:#5b6577 }
.grid { display:grid; grid-template-columns:1.7fr 1fr; gap:20px; margin:24px 0 }
section,form { background:white; border:1px solid #d6deea; border-radius:12px;
  padding:clamp(18px,3vw,28px); min-width:0; box-shadow:0 3px 10px #17203306 }
textarea { display:block; width:100%; margin:14px 0; padding:14px; font:inherit;
  border:1px solid #8796ae; border-radius:8px; resize:vertical; min-height:120px }
textarea:disabled { background:#f6f8fb; color:#5b6577 }
summary { cursor:pointer; color:#174bb9; width:fit-content }
details p { margin-top:8px; padding:12px; background:#f6f8fb }
.actions { margin-top:22px; font-size:14px }
button { background:#2563eb; border:0; border-radius:8px; padding:11px 24px;
  color:white; font:inherit; font-weight:bold; cursor:pointer }
button:hover:enabled { background:#174bb9 }
button:disabled { background:#d6deea; color:#485568; cursor:default }
:focus-visible { outline:3px solid #2563eb; outline-offset:3px }
#message { margin-top:12px; white-space:pre-wrap; color:#172033 }
#next { margin:0 }
dl { display:grid; grid-template-columns:11em 1fr }
dt,dd,li { padding:9px 0; margin:0; border-top:1px solid #e5eaf2 }
dd { font:15px/1.7 Consolas,monospace }
ul { list-style:none; padding:0 }
li { display:grid; grid-template-columns:6em 1fr; white-space:pre-wrap }
li span { color:#5b6577 }
@media(max-width:720px) {
  .grid,dl { grid-template-columns:1fr }
  dd { border:0; padding-top:0 }
  button { width:100% }
}
</style>
</head>
<body>
<header><nav>XRefKit Console <b>試験用・読取専用</b></nav></header>
<main>
<h1>README.md の調査</h1>
<p>対象は試験用リポジトリの README.md のみです。オフラインで版と構造を確認します。
ファイルや Git 履歴は変更しません。</p>
<div class="grid">
<form id="request" autocomplete="off">
<label for="prompt">調べたいこと</label>
<textarea id="prompt" rows="4" required disabled spellcheck="false"
  placeholder="依頼内容を入力してください"></textarea>
<details><summary>入力例を見る</summary><p>README.md の版と構造を調査してください。</p></details>
<div class="actions"><span>受け付ける依頼は 1 件だけです。</span>
<button id="submit" type="submit" disabled>調査を依頼</button></div>
</form>
<section role="status" aria-atomic="true">
<h2>現在の状態</h2>
<span id="state">確認中</span>
<p id="message"></p>
<h3>次の操作</h3><p id="next">状態の確認をお待ちください。</p>
</section>
</div>
<section id="report" hidden>
<h2>初回調査レポート</h2>
<p id="summary"></p>
<h3>見出しと行番号</h3>
<ul id="outline"></ul>
<p id="matches"></p>
<h3>版と照合情報</h3>
<dl id="version"></dl>
</section>
</main>
<script>
'use strict';
const el = id => document.getElementById(id);
const input = el('prompt');
const button = el('submit');
let token;
let editable = false;

function add(parent, tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  parent.append(node);
  return node;
}

function showReport(data) {
  const report = data.report;
  const file = report.files[0];
  const comparison = {identical:'版と一致', 'line-endings':'改行のみ相違', different:'版と相違'};
  el('summary').textContent = [file.path, file.lines + ' 行', comparison[file.comparison],
    '書き込みなし'].join('　·　');
  const list = el('outline');
  for (const [line, heading] of file.outline) {
    const row = add(list, 'li', '');
    add(row, 'span', line + ' 行目');
    row.append(heading);
  }
  if (!file.outline.length) add(list, 'li', '見出しなし');
  if (file.omitted) add(list, 'li', 'ほか ' + file.omitted + ' 件省略');
  if (file.symbol) {
    el('matches').textContent = file.symbol + ' の出現行（' + file.matched_lines + ' 件）'
      + file.line_numbers.join('、') + (file.omitted_matches ? '（一部省略）' : '');
  }
  for (const [label, value] of [
    ['版（Git HEAD）', report.revision], ['ファイル SHA-256', file.sha256],
    ['レポート SHA-256', data.sha256], ['案件 ID', data.project],
    ['実行 ID', report.assignment.run]
  ]) {
    if (value) {
      add(el('version'), 'dt', label);
      add(el('version'), 'dd', value);
    }
  }
  el('report').hidden = false;
}

function display(status, message) {
  const [label, next] = {
    idle:['入力待ち', '依頼内容を入力し、「調査を依頼」を押してください。'],
    hold:['保留', '案内に沿って内容を見直してください。入力例も確認できます。'],
    busy:['調査中', 'この画面で結果をお待ちください。'],
    done:['完了', '下の初回調査レポートをご確認ください。追加の依頼はできません。'],
    stopped:['停止', '試験担当者にご連絡ください。']
  }[status];
  el('state').dataset.value = status;
  el('state').textContent = label;
  el('message').textContent = message;
  el('next').textContent = next;
  editable = status === 'idle' || status === 'hold';
  input.disabled = !editable;
  button.disabled = !editable || !input.value.trim();
}

async function send(path, body) {
  try {
    const response = await fetch(path, {
      method:'POST', mode:'same-origin', credentials:'omit', redirect:'error', cache:'no-store',
      headers:{'Content-Type':'application/json', 'X-Pilot-Token':token}, body
    });
    const data = await response.json();
    if (!response.ok && data.status !== 'stopped') throw new Error();
    if (data.status === 'done') showReport(data);
    display(data.status, data.message);
  } catch {
    display('stopped', '状態を確認できませんでした。');
  }
}

input.addEventListener('input', () => {
  button.disabled = !editable || !input.value.trim();
});
el('request').addEventListener('submit', event => {
  event.preventDefault();
  if (!editable || button.disabled) return;
  const body = JSON.stringify({prompt:input.value});
  if (new TextEncoder().encode(body).length > 8192) {
    display('hold', '依頼が長すぎます。短くしてください。');
    return;
  }
  display('busy', 'README.md を確認しています。');
  send('/submit', body);
});

try {
  const fragment = location.hash.slice(1);
  if (fragment) {
    history.replaceState(null, '', '/');
    sessionStorage.setItem('pilot', fragment);
  }
  token = sessionStorage.getItem('pilot');
  if (!token) throw new Error();
  send('/status', '{}');
} catch {
  display('stopped', '専用の起動画面から開いてください。');
}
</script>
</body>
</html>
""".encode("utf-8")
