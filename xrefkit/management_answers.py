"""Optional plain-text replies. A trusted management_answer callback must
authorize the writer, verify project and current request revision, compare
the live report digest and store only the text in one transaction. Return
True only on commit. A reply never grants permission or changes policy.
"""
from hashlib import sha256
from html import escape
import json

from .dashboard_pm import _unique_object, pm_project_scopes


def report_digest(project, ref):
    rid, revision = ref
    reports = project.roles.get(ref, {}).get("reports")
    if not reports or any(k == rid and v > revision for k, v in project.versions):
        return None
    payload = [project.scope["project"], rid, revision, reports]
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()


def editor(project, ref, token):
    digest = report_digest(project, ref)
    if not digest:
        return ""
    return f"""<section id="answer-editor" data-csrf="{escape(token)}" data-report-digest="{digest}"
        data-project="{escape(project.scope['project'])}" data-request="{escape(ref[0])}" data-revision="{ref[1]}">
      <h3>第一報への回答</h3>
      <p>回答は文章のみです。方針の決定や実行の許可にはなりません。</p>
      <label>回答の下書き<textarea id="answer" autocomplete="off" rows="4"></textarea></label>
      <div id="changed" hidden>
        <p data-state="changed">第一報が改訂されました。旧報告への下書きを保持しています。</p>
        <button type="button" id="review">改訂後の第一報と下書きを確認しました</button>
      </div>
      <button type="button" id="send-answer" disabled>回答を登録</button>
      <p id="answer-status" role="status"></p>
    </section>"""


def _payload(handler):
    headers = handler.headers
    length = headers.get("Content-Length", "")
    if ("Transfer-Encoding" in headers or not length.isascii() or not length.isdecimal()
            or not 0 < int(length) <= 65536 or headers.get_content_type() != "application/json"):
        raise ValueError
    raw = handler.rfile.read(int(length))
    if len(raw) != int(length):
        raise ValueError
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    fields = {"pm_project", "request_id", "report_digest", "text"}
    if (not isinstance(data, dict) or data.keys() != fields | {"revision"}
            or type(data["revision"]) is not int or data["revision"] < 1
            or not all(isinstance(data[k], str) and data[k].strip() for k in fields)):
        raise ValueError
    data["text"].encode("utf-8")
    return data


def submit(handler):
    """Called only after DashboardHandler checks local host, peer, Origin and CSRF."""
    from .management_views import _INVALID, _project

    callback = getattr(handler.server, "management_answer", None)
    if not callable(callback):
        return 404
    headers = handler.headers
    if (headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
            or any(len(headers.get_all(name, [])) > 1 for name in (
                "Host", "Origin", "Sec-Fetch-Site", "X-XRefKit-CSRF", "Content-Length", "Content-Type"))):
        return 403
    try:
        data = _payload(handler)
    except (ValueError, RecursionError, OSError):
        return 400
    root = handler.server.root
    key = data["pm_project"]
    ref = data["request_id"], data["revision"]
    try:
        projects = pm_project_scopes(root)
        project = _project(root, key, *projects[key])
        digest = report_digest(project, ref)
        if pm_project_scopes(root) != projects or digest != data["report_digest"]:
            return 409
    except (ImportError, *_INVALID):
        return 404
    try:
        return 200 if callback(key, *ref, digest, data["text"]) is True else 409
    except Exception:
        # Do not disclose host errors or retry an uncertain write.
        return 503
