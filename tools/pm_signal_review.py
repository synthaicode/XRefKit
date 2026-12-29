"""Offline signal review. Callbacks are trusted Python, their reports are data.

Use audit with coordinator-supplied execution rows for provider coverage.
Discovery keeps unresolved calls in inventory. Structured report grades check
claims and citation metadata only, and do not establish execution behavior.
"""

import ast
import re
from copy import deepcopy
from types import MappingProxyType


RULES = """対象は外部の結果や状態を受けて判定または変更する処理。該当しなければ理由を1行記して終了する。
1. 信号と意味を分ける。戻り値、状態、通知、エラー、無応答ごとにコードが期待する意味と提供元が保証する意味を並べる。
2. 保証の根拠は対象版の資料またはコードの該当箇所に限る。名前、一般的な使い方、既有知識から推測しない。根拠がなければ「保証なし」。実測は反例または発生確認として別欄に書く。
3. 実行結果（成功・失敗・未確定）と受領可否（可・不可・未確定）を分ける。観測不能、期限切れ、想定外の値は失敗の根拠がなければ実行未確定。一時的な照会不能で不可を確定しない。
4. 取り消せない操作（削除、上書き、送信、台帳閉鎖などの内部確定も含む）ごとに実行条件と結果の確定条件を値の組合せで列挙し、必要な前提が未確定のまま操作できないか調べる。
5. 観測から操作までに遅延、中断、失敗、重複、期限切れ、他者による変更が起きた場合の結果を書く。「保証なし」には結果を判別できる試験を付ける。
6. 成立する違反は不合格、発生未確認の防御上の指摘、根拠や方針が不足する評価不可を分け、問題がなければ合格。コードの挙動は試験へ、要件・方針は人へ回し、推測で埋めない。
コードの挙動は、読解だけで確定しない。実行結果を添えられなければ、未確認とする。"""

_FIELDS = frozenset("""
    signal expectation guarantee citation observations execution admissibility
    unknown guards orders tests action
""".split())
_WAIT = set("sleep wait wait_for wait_until join poll backoff".split())
_EFFECT = set("""
    rm remove unlink delete rmdir rmtree replace overwrite rename truncate write
    send sendall post put publish submit commit finish finalize finalise close
    seal settle decide accept reject confirm record terminate kill stop
""".split())
_COMPLETION = {"done", "retry", "mark_complete", "acknowledge", "requeue"}
_SQL_CALLS = {"execute", "executemany", "executescript"}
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
    if name in _COMPLETION or _EFFECT.intersection(name.split("_")):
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

    if name in _SQL_CALLS and call.args:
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


def _may_skip_write(call):
    sql = call.args[0]
    if not isinstance(sql, ast.Constant) or not isinstance(sql.value, str):
        return False
    # Ignore keywords inside SQL string literals and comments.
    statement = re.sub(r"'(?:''|[^'])*'|--[^\n]*|/\*.*?\*/", " ", sql.value, flags=re.S)
    statement = " ".join(statement.upper().split())
    if statement.startswith("INSERT "):
        return statement.startswith("INSERT OR IGNORE ") or bool(
            re.search(r"\bON CONFLICT\b.*\bDO NOTHING\b", statement)
        )
    return bool(re.match(r"(?:UPDATE|DELETE) .*\bWHERE\b", statement))


def _success_paths(body, calls, success=False):
    """Collect calls followed by literal success on every normal continuation."""
    for node in reversed(body):
        if isinstance(node, ast.Return):
            success = isinstance(node.value, ast.Constant) and node.value.value is True
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            success = _success_paths(node.body, calls, success)
        elif isinstance(node, ast.If):
            if isinstance(node.test, ast.Constant):
                branch = node.body if node.test.value else node.orelse
                success = _success_paths(branch, calls, success)
            else:
                left = _success_paths(node.body, calls, success)
                right = _success_paths(node.orelse, calls, success)
                success = left and right
        elif isinstance(node, (ast.Raise, ast.Break, ast.Continue, ast.For, ast.AsyncFor,
                               ast.While, ast.Try, ast.Match)):
            success = False
        elif success and isinstance(node, (ast.Expr, ast.Assign, ast.AnnAssign)):
            value = node.value
            if isinstance(value, ast.Await):
                value = value.value
            if isinstance(value, ast.Call):
                calls.add(value)
    return success


# Unknown calls belong in inventory. Only recognized observations seed flow.
_OBSERVATIONS = set("""
    podman inspect run call check_call check_output popen system communicate
    authorize allowed lookup execute fetchone fetchall fetchmany read read_text read_bytes
    recv receive request urlopen exists stat monotonic time
""".split())


def _decision(node):
    if not isinstance(node, (ast.Assign, ast.AnnAssign)):
        return False
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    def terminal(value):
        if isinstance(value, ast.IfExp):
            return terminal(value.body) or terminal(value.orelse)
        return (isinstance(value, ast.Constant) and isinstance(value.value, str)
                and value.value.lower() in ("closed", "accepted", "rejected", "finalized"))

    for target in targets:
        if isinstance(target, ast.Attribute):
            field = target.attr
        elif isinstance(target, ast.Subscript):
            field = getattr(target.slice, "value", None)
        else:
            continue
        if terminal(node.value) or field in ("decision", "accepted", "rejected", "finalized"):
            return True
    return False


class _MethodName(str):
    """Preserve bound method provenance through the existing alias map."""


class _Flow:
    """Track possible observation dependencies within one lexical scope."""

    def __init__(self, filename, inventory, selected, aliases, unclassified=None):
        self.filename = filename
        self.inventory = inventory
        self.selected = selected
        self.unclassified = unclassified
        self.aliases = aliases.copy()
        self.before_success = set()

    def site(self, node, kind, dependent=False):
        if kind:
            site = self.filename, node.lineno, kind
            self.inventory.add(site)
            if dependent and kind == "irreversible":
                self.selected.add(site)

    def name(self, node):
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id)
        if self.unclassified is not None and isinstance(node, ast.Attribute):
            return _MethodName(node.attr)
        return getattr(node, "attr", "")

    def bind(self, target, names, dependent):
        if isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self.bind(item, names, dependent)
        elif isinstance(target, ast.Starred):
            self.bind(target.value, names, dependent)
        elif isinstance(target, (ast.Name, ast.Attribute, ast.Subscript)):
            key = ast.unparse(target)
            if isinstance(target, ast.Name):
                self.aliases.pop(key, None)
            if dependent:
                names.add(key)
            else:
                names.discard(key)

    def expr(self, node, names, guard):
        if node is None or isinstance(node, ast.Lambda):
            return False
        if isinstance(node, ast.Name):
            return node.id in names
        if isinstance(node, ast.IfExp):
            self.site(node, "state")
            test = self.expr(node.test, names, guard)
            left = self.expr(node.body, names, guard or test)
            right = self.expr(node.orelse, names, guard or test)
            return test or left or right
        if isinstance(node, ast.BoolOp):
            dependent = False
            for value in node.values:
                dependent |= self.expr(value, names, guard or dependent)
            return dependent
        if isinstance(node, ast.NamedExpr):
            dependent = self.expr(node.value, names, guard)
            self.bind(node.target, names, guard or dependent)
            return dependent
        if isinstance(node, ast.Await):
            self.site(node, "wait")

        # Visit every child even after a dependent argument (nested effects).
        dependent = False
        argument = False
        for child in ast.iter_child_nodes(node):
            observed = self.expr(child, names, guard)
            dependent |= observed
            if isinstance(node, ast.Call) and child is not node.func:
                argument |= observed
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            dependent |= ast.unparse(node) in names
        if isinstance(node, ast.Call):
            kind = _call_kind(node, self.aliases)
            target = self.name(node.func)
            name = target.lower().strip("_")
            silent = (node in self.before_success and name in _SQL_CALLS
                      and kind == "irreversible" and _may_skip_write(node))
            self.site(node, kind, guard or dependent or silent)
            # A submission is an effect, and its response can drive later effects.
            if name == "submit" or (kind == "external" and name in _OBSERVATIONS):
                return True
            if kind == "wait" or name in ("print", "debug", "info", "warning", "log"):
                return False
            if (self.unclassified is not None and kind == "external" and (guard or argument)
                    and isinstance(target, _MethodName) and target not in _PURE
                    and name not in ("warn", "error", "exception", "critical", "fatal")):
                self.unclassified.add((self.filename, node.lineno, "unclassified"))
        return dependent

    def branches(self, node, branch, names, guard):
        """Evaluate alternatives with the same incoming callable aliases."""
        incoming = self.aliases.copy()
        left = self.block(node.body, branch, guard)
        aliases = self.aliases
        self.aliases = incoming
        right = self.block(node.orelse, names.copy(), guard)
        if right is None:
            self.aliases = aliases
        elif left is not None:
            self.aliases = {key: value for key, value in aliases.items()
                            if self.aliases.get(key) == value}
        return left, right

    def block(self, body, names, guard=False):
        """Return live names and residual control dependency, or None on exit."""
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for item in node.names:
                    self.aliases[item.asname or item.name] = item.name
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scope = _Flow(self.filename, self.inventory, self.selected, self.aliases,
                              self.unclassified)
                _success_paths(node.body, scope.before_success)
                scope.block(node.body, set())
            elif isinstance(node, (ast.If, ast.While, ast.For, ast.AsyncFor)):
                if isinstance(node, (ast.If, ast.While)):
                    self.site(node, "state")
                    if isinstance(node, ast.If) and isinstance(node.test, ast.Constant):
                        branch = node.body if node.test.value else node.orelse
                        result = self.block(branch, names, guard)
                        if not result:
                            return None
                        names, guard = result
                        continue
                    test = self.expr(node.test, names, guard)
                else:
                    test = self.expr(node.iter, names, guard)
                branch = names.copy()
                if isinstance(node, (ast.For, ast.AsyncFor)):
                    self.bind(node.target, branch, guard or test)
                left, right = self.branches(node, branch, names, guard or test)
                if left is None and right is None:
                    return None
                if left is None or right is None:
                    names, guard = left or right
                else:
                    names = left[0] | right[0]
                    if not test:
                        guard |= left[1] or right[1]
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                dependent = self.expr(node.value, names, guard)
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                alias = self.name(node.value) if isinstance(node, ast.Assign) else ""
                for target in targets:
                    if isinstance(node, ast.AugAssign):
                        dependent |= self.expr(target, names, guard)
                    if _decision(node):
                        address = self.expr(target, names, guard)
                        self.site(node, "irreversible", guard or dependent or address)
                    self.bind(target, names, guard or dependent)
                    if alias and isinstance(target, ast.Name):
                        self.aliases[target.id] = alias
            elif isinstance(node, ast.Delete):
                self.site(node, "irreversible", self.expr(node, names, guard) or guard)
            elif isinstance(node, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
                self.expr(node, names, guard)
                return None
            elif isinstance(node, ast.Match):
                self.site(node, "state")
                subject = self.expr(node.subject, names, guard)
                for case in node.cases:
                    condition = self.expr(case.guard, names, guard or subject)
                    result = self.block(case.body, names.copy(), guard or subject or condition)
                    if result:
                        names |= result[0]
            elif isinstance(node, ast.Try):
                live = self.block(node.body, names.copy(), guard)
                if live:
                    live = self.block(node.orelse, *live)
                paths = [live]
                for handler in node.handlers:
                    self.site(handler, "state")
                    paths.append(self.block(handler.body, names.copy(), guard))
                names = set().union(*(path[0] for path in paths if path))
                guard |= any(path[1] for path in paths if path)
                final = self.block(node.finalbody, names, guard)
                if not final or not any(paths):
                    return None
                names, guard = final
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    value = self.expr(item.context_expr, names, guard)
                    self.bind(item.optional_vars, names, guard or value)
                result = self.block(node.body, names, guard)
                if not result:
                    return None
                names, guard = result
            else:
                self.expr(node, names, guard)
        return names, guard


def classify(sources):
    """Parse filename -> Python text into sorted inventory and dependent effects."""
    inventory, selected = set(), set()
    for filename, source in sources.items():
        tree = ast.parse(source, filename=filename)
        _Flow(filename, inventory, selected, {}).block(tree.body, set())
    return tuple(sorted(inventory)), tuple(sorted(selected))


def unclassified(sources):
    """Return observation-dependent unknown methods without selecting review sites."""
    sites = set()
    for filename, source in sources.items():
        tree = ast.parse(source, filename=filename)
        _Flow(filename, set(), set(), {}, sites).block(tree.body, set())
    return tuple(sorted(sites))


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (tuple, list)):
        return tuple(map(_freeze, value))
    return value


def audit(sources, *, target_version, docs, matrix, reviewers):
    """Supply version-specific docs and matrix(selected) JSON rows to one reviewer.

    Reviewers propose tests for missing provider inputs and expected handling.
    Without rows, two independent callbacks receive None and their tests are
    combined. verified indicates execution evidence availability only.
    """
    _, sites = classify(sources)
    if not sites:
        return dict(tests=[], verified=False)
    rows = matrix(sites)
    if isinstance(rows, dict):
        rows = rows.get("rows")
    actual = _freeze(tuple(rows or ())) or None
    provider = _freeze(docs)
    count = 1 if actual else 2
    if len(reviewers) < count:
        raise ValueError(f"Expected {count} reviewer callbacks")
    tests = set()
    for reviewer in reviewers[:count]:
        tests.update(reviewer(sites, provider, actual, RULES))
    return dict(tests=sorted(tests), verified=bool(actual))


def single_review(sources, *, target_version, explore):
    """Return a single independent free-form response, or a one-line skip reason."""
    _, sites = classify(sources)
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
    """Grade reports only for effects dependent on observations."""
    _, sites = classify(sources)
    return review_selected(sources, sites, target_version=target_version, explore=explore,
                           supplement=supplement, knowledge=knowledge)


def review_selected(sources, sites, *, target_version, explore, supplement=None, knowledge=()):
    """Grade explicit sites, filling only absent fields. Grades assess report structure."""
    sites = tuple(sites)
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
