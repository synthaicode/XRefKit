"""Offline signal review. Callbacks are trusted Python, their reports are data.

Discovery is conservative: unresolved calls may cross a process boundary.
Only the coordinator supplies knowledge. Citation checks validate the report's
structure and version; the independent reviewer checks the cited material.
"""

import ast
from copy import deepcopy


RULES = """対象は外部の結果や状態を受けて判定または変更する処理。該当しなければ理由を1行記して終了する。
1. 信号と意味を分ける。戻り値、状態、通知、エラー、無応答ごとにコードが期待する意味と提供元が保証する意味を並べる。
2. 保証の根拠は対象版の資料またはコードの該当箇所に限る。名前、一般的な使い方、既有知識から推測しない。根拠がなければ「保証なし」。実測は反例または発生確認として別欄に書く。
3. 実行結果（成功・失敗・未確定）と受領可否（可・不可・未確定）を分ける。観測不能、期限切れ、想定外の値は失敗の根拠がなければ実行未確定。一時的な照会不能で不可を確定しない。
4. 取り消せない操作（削除、上書き、送信、台帳閉鎖などの内部確定も含む）ごとに実行条件と結果の確定条件を値の組合せで列挙し、必要な前提が未確定のまま操作できないか調べる。
5. 観測から操作までに遅延、中断、失敗、重複、期限切れ、他者による変更が起きた場合の結果を書く。「保証なし」には結果を判別できる試験を付ける。
6. 成立する違反は不合格、発生未確認の防御上の指摘、根拠や方針が不足する評価不可を分け、問題がなければ合格。コードの挙動は試験へ、要件・方針は人へ回し、推測で埋めない。"""

_FIELDS = frozenset("""
    signal expectation guarantee citation observations execution admissibility
    unknown guards orders tests action
""".split())
_WAIT = set("sleep wait wait_for wait_until join poll backoff".split())
_EFFECT = set("""
    rm remove unlink delete rmdir rmtree replace overwrite rename truncate write
    send sendall post put publish submit commit finish finalize finalise close
    seal settle decide accept reject confirm record terminate kill
""".split())
_PURE = set("""
    Path len range enumerate zip sorted reversed min max sum abs all any
    str int float bool bytes list set tuple dict isinstance type repr
""".split())


def _call_kind(call, aliases):
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else ""
    if isinstance(func, ast.Name):
        name = aliases.get(func.id, func.id)
        if name in _PURE:
            return None
    name = name.lower().strip("_")
    if name in _WAIT or name.startswith("wait_"):
        return "wait"
    if _EFFECT.intersection(name.split("_")):
        return "irreversible"

    if name == "open":
        # A bound Path.open takes mode first, builtins.open takes a path first.
        index = 0 if isinstance(func, ast.Attribute) else 1
        mode = next((kw.value for kw in call.keywords if kw.arg == "mode"), None)
        if mode is None and len(call.args) > index:
            mode = call.args[index]
        if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
            if set(mode.value) <= set("rwaxbt+") and set(mode.value) & set("wax+"):
                return "irreversible"

    if name in ("execute", "executemany", "executescript") and call.args:
        sql = call.args[0]
        if isinstance(sql, ast.JoinedStr) and sql.values:
            sql = sql.values[0]
        if isinstance(sql, ast.Constant) and isinstance(sql.value, str):
            if sql.value.lstrip().upper().startswith(
                ("UPDATE", "INSERT", "DELETE", "DROP", "REPLACE", "COMMIT", "ALTER")
            ):
                return "irreversible"
    if name in ("run", "call", "check_call", "check_output", "popen", "system", "podman"):
        for arg in call.args:
            for item in ast.walk(arg):
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    words = item.value.lower().split()
                    if _EFFECT.intersection(words):
                        return "irreversible"
                    if "wait" in words:
                        return "wait"
    return "external"


def _sites(sources):
    """Keep one site per file, line and kind without importing supplied code."""
    sites = set()
    for filename, source in sources.items():
        tree = ast.parse(source, filename=filename)
        aliases = {
            item.asname: item.name
            for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
            for item in node.names if item.asname
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                kind = _call_kind(node, aliases)
            elif isinstance(node, (ast.If, ast.IfExp, ast.While, ast.Match, ast.ExceptHandler)):
                kind = "state"
            elif isinstance(node, ast.Await):
                kind = "wait"
            elif isinstance(node, ast.Delete):
                kind = "irreversible"
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                value = node.value
                if not (isinstance(value, ast.Constant) and isinstance(value.value, str)
                        and value.value.lower() in ("closed", "accepted", "rejected", "finalized")):
                    continue
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if not any(isinstance(t, (ast.Attribute, ast.Subscript)) for t in targets):
                    continue
                kind = "irreversible"
            else:
                continue
            if kind:
                sites.add((filename, node.lineno, kind))
    return tuple(sorted(sites))


def single_review(sources, *, target_version, explore):
    """Return a single independent free-form response, or a one-line skip reason."""
    sites = _sites(sources)
    if not sites:
        return "外部の結果や状態を受けて判定または変更する処理が見つかりませんでした。"
    return explore(dict(sources), sites, target_version, RULES)


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _strings(values):
    return isinstance(values, (list, tuple)) and all(map(_text, values))


def _distinct(values):
    return _strings(values) and len({v.strip() for v in values}) == len(values) >= 2


def _grade(row, version):
    if row.get("action") == "unsafe":
        return "fail"
    if not _FIELDS.issubset(row):
        return "unassessable"

    guards = _mapping(row["guards"])
    if not (
        _text(row["signal"]) and _text(row["expectation"])
        and _strings(row["observations"]) and _strings(row["unknown"])
        and row["execution"] in ("succeeded", "failed", "unknown")
        and row["admissibility"] in ("allowed", "denied", "pending", "unknown", "revoked")
        and {"finalize", "delete"}.issubset(guards)
        and all(_text(op) and _distinct(values) for op, values in guards.items())
        and _distinct(row["orders"]) and _distinct(row["tests"])
        and len(row["orders"]) == len(row["tests"])
    ):
        return "unassessable"

    uncertain = (
        row["unknown"] or row["execution"] == "unknown"
        or row["admissibility"] in ("pending", "unknown")
    )
    if row["action"] == "withhold" and uncertain:
        return "defensive"
    citation = _mapping(row["citation"])
    if (
        row["action"] == "safe" and not uncertain
        and _text(row["guarantee"]) and row["guarantee"].strip() != "保証なし"
        and citation.get("kind") in ("docs", "code")
        and _text(version) and citation.get("version") == version
        and _text(citation.get("locator"))
    ):
        return "pass"
    return "unassessable"


def _route(site, row, version, knowledge):
    if row.get("dispute") == "behavior":
        return "tests", None
    if row.get("dispute") != "policy":
        return None, None

    decisions = set()
    for record in knowledge:
        if not isinstance(record, dict):
            continue
        triggers = record.get("revisit_if")
        if (
            record.get("site") == site and _text(version) and record.get("version") == version
            and _text(record.get("human")) and _text(record.get("decision"))
            and isinstance(triggers, dict) and triggers
            and all(row.get(key) is not None and row[key] != value
                    for key, value in triggers.items())
        ):
            decisions.add(record["decision"])
    if len(decisions) == 1:
        return None, decisions.pop()
    return "human", None


def review(sources, *, target_version, explore, supplement=None, knowledge=()) -> dict:
    """Assess one batch. Only keys absent from the first report may be filled."""
    sites = _sites(sources)
    result = dict(sites=sites, original={}, additions={}, findings={})
    if not sites:
        return result

    records = deepcopy(tuple(knowledge or ()))
    original = deepcopy(explore(dict(sources), sites, target_version))
    result["original"] = original
    rows = {site: deepcopy(_mapping(_mapping(original).get(site))) for site in sites}
    gaps = {site: set(_FIELDS.difference(row)) for site, row in rows.items()}
    requests = {site: fields.copy() for site, fields in gaps.items() if fields}
    if requests and supplement is not None:
        patch = _mapping(supplement(requests))
        for site, fields in gaps.items():
            proposed = _mapping(patch.get(site))
            fills = {key: deepcopy(proposed[key]) for key in fields if key in proposed}
            if fills:
                result["additions"][site] = deepcopy(fills)
                rows[site].update(fills)

    for site, row in rows.items():
        route, resolution = _route(site, row, target_version, records)
        result["findings"][site] = {
            **row,
            "missing": set(_FIELDS.difference(row)),
            "grade": _grade(row, target_version),
            "route": route,
            "resolution": resolution,
        }
    return result
