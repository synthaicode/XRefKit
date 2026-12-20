"""Opt-in Desktop question selection. No operation or dispatch authority."""
from copy import copy
import hmac
import json

from .dashboard_pm import _unique_object, pm_project_scopes


class ManagementResume:
    """The host supplies the PM-to-Desktop mapping and readiness context."""

    def __init__(self, intake, projects, scope, operation):
        self.intake = intake
        self.projects = dict(projects)
        self.scope = scope
        self.operation = operation

    def snapshot(self, pm_project):
        project = self.projects.get(pm_project)
        if not project:
            return ()
        # DesktopIntake.readiness caches an operation ticket on the instance.
        # Share live host/store data without changing the caller's ticket.
        reader = copy(self.intake)
        return tuple(
            (ref, goal, reader.readiness(ref, self.scope, reader.host.current_policy, self.operation))
            for ref, goal in reader.resume_choices(project)
        )

    def confirm(self, pm_project, selected):
        project = self.projects.get(pm_project)
        if not project or selected is None:
            return {"status": "unavailable"}
        return self.intake.confirm_resume("再開", project, selected=selected)


def _resolve(handler, key):
    """Resolve once per request. Never cache an intake or identity on the server."""
    server = handler.server
    if not hasattr(server, "resume_authenticate"):
        adapter = getattr(server, "management_resume", None)
        return adapter, server.csrf_token if adapter is not None else ""
    try:
        identity = server.resume_authenticate(handler)
        if not isinstance(identity, tuple) or len(identity) != 3:
            return None, ""
        principal, session, adapter = identity
        if not isinstance(adapter, ManagementResume):
            return None, ""
        project = adapter.projects[key]
        context = adapter.intake.host.context
        fields = (principal, session, str(server.root), str(context.repository),
                  context.workspace, context.copy, context.caller, context.session,
                  key, project, adapter.scope, adapter.operation)
        if not all(isinstance(value, str) and value.strip() for value in fields):
            return None, ""
        binding = json.dumps(fields, ensure_ascii=False).encode("utf-8")
        token = hmac.digest(server.resume_secret, binding, "sha256").hex()
        return adapter, token
    except Exception:
        # Authentication failures and missing mappings grant no access.
        return None, ""


def resume_form(handler, query):
    if query.get("scope") != ["request"] or "request_id" not in query:
        return None, ""
    keys = query.get("pm_project")
    if keys is None:
        # Match the view's implicit selection for a single-project repository.
        try:
            keys = list(pm_project_scopes(handler.server.root))
        except Exception:
            return None, ""
    if len(keys) != 1:
        return None, ""
    return _resolve(handler, keys[0])


def _selection(handler):
    headers = handler.headers
    length = headers.get("Content-Length", "")
    if ("Transfer-Encoding" in headers or not length.isascii() or not length.isdecimal()
            or not 0 < int(length) <= 65536 or headers.get_content_type() != "application/json"):
        raise ValueError
    raw = handler.rfile.read(int(length))
    if len(raw) != int(length):
        raise ValueError
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    if (not isinstance(data, dict) or data.keys() != {"pm_project", "question", "version"}
            or type(data["version"]) is not int or data["version"] < 1
            or not all(isinstance(data[k], str) and data[k].strip() for k in ("pm_project", "question"))):
        raise ValueError
    return data["pm_project"], (data["question"], data["version"])


def submit(handler):
    """Check the form token after local transport checks and strict selection parsing."""
    from .management_views import _INVALID, _project

    unavailable = {"status": "unavailable"}
    headers = handler.headers
    if (not headers.get("Origin") or headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
            or any(len(headers.get_all(name, [])) > 1 for name in (
                "Host", "Origin", "Sec-Fetch-Site", "X-XRefKit-CSRF", "Content-Length", "Content-Type"))):
        return 403, unavailable
    try:
        key, selected = _selection(handler)
    except (ValueError, RecursionError, OSError):
        return 400, unavailable
    adapter, token = _resolve(handler, key)
    if adapter is None:
        return 404, unavailable
    if not token or not hmac.compare_digest(headers.get("X-XRefKit-CSRF", ""), token):
        return 403, unavailable
    root = handler.server.root
    try:
        projects = pm_project_scopes(root)
        _project(root, key, *projects[key])
    except (ImportError, *_INVALID):
        return 404, unavailable
    try:
        # Desktop heads may include questions not yet projected into PM.
        if (not any(ref == selected for ref, _, _ in adapter.snapshot(key))
                or pm_project_scopes(root) != projects):
            return 409, unavailable
        result = adapter.confirm(key, selected)
        if result == {"status": "resumed", "ref": selected}:
            return 200, result
        return 409, unavailable
    except Exception:
        # Never expose host errors or retry an uncertain confirmation.
        return 503, unavailable
