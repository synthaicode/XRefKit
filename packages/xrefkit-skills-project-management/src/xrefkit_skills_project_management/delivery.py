"""Shared PM planning decisions. Caller supplies trusted capability bindings, never executable text."""

import re
from . import package_root
from .schedule import _require, _hash, _bytes


def approach(current_known, goal_known):
    name, reason = {
        (False, False): ("問題探索", "問題と関係者を特定する"),
        (False, True): ("現状把握", "現状と目標との差分を調査する"),
        (True, False): ("設計合意", "選択肢と評価基準を整理する"),
        (True, True): ("手順実行", "確認した手順と条件で進める"),
    }[bool(current_known), bool(goal_known)]
    return dict(
        name=name,
        reason=reason,
        current_known=bool(current_known),
        goal_known=bool(goal_known),
    )


def assess(text, evidence=False):
    unknown = re.search(
        "原因不明|現状不明|未調査|調査|不具合|差分|既存|実装状況|調べ", text
    )
    vague = re.search("目的未定|ゴール未定|どうすべき|決まっていない|要望未確定", text)
    target = re.search(
        "作成|設計|調査|確認|文書|追加|修正|実装|検証|解消|特定|直して|対応して", text
    )
    known = evidence or re.search("現状は|確認済み|再現済み|現在は|草案|文書作成", text)
    return approach(known and not unknown, target and not vague)


def installed():
    # These adapters can only produce records within the declared procedure.
    root = package_root()
    capabilities = {
        "要求分析・検証条件の導出": "requirements_discovery_coordination",
        "変更影響と作業状況の整理": "work_progress_coordination",
        "判断事項の整理": "pm_decision_coordination",
        "進捗規則の整理": "progress_rules_setup",
    }
    result = {}
    for ability, skill in capabilities.items():
        definition = root / "skills/packs/project-management" / skill / "SKILL.v1.md"
        governance = root / "governance/skills" / (skill + ".json")
        if definition.is_file() and governance.is_file():
            result[ability] = (skill, _hash(definition.read_bytes()))
    return result


def capability(label):
    if re.search(
        "検証資料|試験設計|設計資料|テスト設計|検証条件|要求|要件|設計・検証|品質条件",
        label,
    ):
        return "要求分析・検証条件の導出"
    if re.search("判断事項|意思決定|合意事項", label):
        return "判断事項の整理"
    if re.search("進捗規則", label):
        return "進捗規則の整理"
    if re.search("コード変更|実装する|実装作業|^実装$|プログラム修正|処理の修正", label):
        return "ソース実装"
    if re.search("試験実施|試験実行|テスト再?実行|回帰テスト|実機検証|^試験$", label):
        return "試験実行"
    if re.search("既存調査|ソース調査|ソース解析|原因調査|現状調査|^調査$", label):
        return "ソース解析"
    if re.search("進捗|進行|作業状況|影響整理|引継|実績|進め方|変更影響", label):
        return "変更影響と作業状況の整理"
    if re.search("設計", label):
        return "設計"
    if re.search("依存(?:関係|パッケージ).*解消", label):
        return "依存関係の管理"
    if re.search("承認反映.*確認", label):
        return "変更影響と作業状況の整理"
    if re.search("品質確認|品質審査", label):
        return "品質審査"
    if re.search("公開|配信|デプロイ|PR作成(?:$|を実施)", label):
        return "公開"
    return "文書作成"


def layers(rows):
    waiting = {r["id"]: set(r["inputs"]) for r in rows}
    _require(len(waiting) == len(rows) and waiting, "工程ID重複または工程なし")
    done = set()
    order = []
    while waiting:
        ready = [k for k, v in waiting.items() if v <= done]
        _require(ready, "参照先がないか、工程の依存関係が循環しています")
        order.append(ready)
        for key in ready:
            done.add(key)
            del waiting[key]
    return order


def affected(tasks, changed):
    impacted = set(changed)
    while True:
        outputs = {k for t in tasks if t["id"] in impacted for k in t["outputs"]}
        more = {t["id"] for t in tasks if outputs.intersection(t["inputs"])}
        if more <= impacted:
            return impacted
        impacted.update(more)


def references(sections, count):
    """Bind tests only when a numeric sequence and the referenced case rows actually exist."""
    rows = {}
    cases = {}
    for section in sections:
        for line in section.splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if not line.startswith("|") or len(cells) < 2:
                continue
            if cells[0].isdecimal() and 1 <= int(cells[0]) <= count:
                rows.setdefault(int(cells[0]), []).append(line)
            key = re.match(r"([A-Z]+\d{2,4})\b", cells[0])
            if key:
                cases[key[1]] = line
    result = {}
    for i, lines in rows.items():
        for line in lines:
            ids = []
            for prefix, start, end in re.findall(
                r"\b([A-Z]+)(\d{2,4})(?:[〜～–-](?:\1)?(\d{2,4}))?", line
            ):
                if not any(k.rstrip("0123456789") == prefix for k in cases):
                    continue
                ids.extend(
                    f"{prefix}{j:0{len(start)}d}"
                    for j in range(int(start), int(end or start) + 1)
                )
            if ids and any(k in cases for k in ids):
                _require(all(k in cases for k in ids), "参照試験が資料にありません")
                result.setdefault(i, []).extend(dict.fromkeys(ids))
    return result


def assign(steps, schedule, registry, refs):
    result = []
    sequence = bool(re.search("この順|の順|順番|順に|順序|直列", schedule))
    for idx, step in enumerate(steps, 1):
        deps = step.get(
            "inputs", ["work" + str(idx - 1)] if sequence and idx > 1 else []
        )
        ability = step.get("capability") or capability(step["title"])
        if ability not in registry:
            raise ValueError(
                "担当割当待ち："
                + ability
                + "（"
                + step["title"]
                + "）。PM担当者が登録と権限を確認してください。"
            )
        skill, pin = registry[ability]
        condition = step["acceptance"]
        if refs.get(idx):
            condition += (
                "\n対象試験 "
                + "、".join(refs[idx])
                + " の検証方法と期待結果を識別子ごとに記載。未実施の結果は断定しない。"
            )
        result.append(
            dict(
                step,
                id=step.get("id", "work" + str(idx)),
                inputs=deps,
                capability=ability,
                skill=skill,
                version=pin,
                acceptance=condition,
            )
        )
    return result, layers(result)


from contextlib import contextmanager, closing
import sqlite3


@contextmanager
def permission_order(root):
    """Short per-project transaction, shared by intake reservation, permit and start."""
    file = root / ".pm-permits.sqlite"
    _require(file.resolve() == file, "redirected permit history")
    with closing(sqlite3.connect(file, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS sequence(n INTEGER PRIMARY KEY, event TEXT, ref TEXT, created TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')))"
        )
        yield lambda event, ref: db.execute(
            "INSERT INTO sequence(event,ref) VALUES(?,?)", (event, ref)
        )


def eligible(task, registry):
    entry = registry.get(task["capability"])
    return bool(entry and entry == (task["skill"], task["skill_version"]))


def revised_structure(folder, current, reason, registry):
    """Reconcile a separately approved detail schedule with the current master.

    Never infer approval of an inserted task from the requested change.
    An approved schedule only enables a proposal, not a dispatch.
    """
    from copy import deepcopy
    from . import schedule, process

    history = schedule.read_history(folder)
    changed = [
        d
        for d in current["detail_plans"]
        if history["approved"].get(d["source"].rsplit("/",1)[0]) != d["source"]
    ]
    if not changed:
        return None
    plan = deepcopy(current)
    _require(
        len(plan["detail_plans"])
        == len(plan["work_groups"])
        == len(plan["milestones"])
        == 1,
        "複数日程の依存関係を計画担当者が確認してください",
    )
    detail = plan["detail_plans"][0]
    source = history["approved"][detail["source"].rsplit("/",1)[0]]
    entry = next(e for e in history["entries"] if e["source"] == source)
    _require(entry["approval"]["status"] == "approved", "改訂日程の承認待ち")
    spec = process._read(folder / source)["plan"]
    old = {t["id"]: t for t in plan["work_groups"][0]["tasks"]}
    requirements = {r["id"]: r for r in plan["requirements"]}
    _require(
        all(
            t["outputs"] == [k] and t["requirement_ids"] == [k] for k, t in old.items()
        ),
        "複合作業の成果対応を確認してください",
    )
    tasks = []
    updated = []
    for row in spec["tasks"]:
        key = row["id"]
        title = row["label"]
        _require(
            all(e["type"] == "FS" for e in row["depends_on"]),
            "開始条件の精査が必要です",
        )
        inputs = [e["task"] for e in row["depends_on"]]
        if key in old:
            t = old[key]
            _require(t["purpose"] == title, "既存作業の目的変更を確認してください")
            req = requirements[key]
            t["inputs"] = inputs
        else:
            ability = capability(title)
            _require(ability in registry, "担当割当待ち：" + ability)
            skill, pin = registry[ability]
            criteria = title + "。変更要求に対する根拠と成果を提示する。"
            if ability=="判断事項の整理":
                criteria += "判断者、選択肢、影響、判断時点を区別し、未決事項を決定済みにしない。"
            t = dict(
                id=key,
                purpose=title,
                goal=title,
                completion=criteria,
                verification=criteria,
                capability=ability,
                skill=skill,
                skill_version=pin,
                inputs=inputs,
                outputs=[key],
                detail_plan=detail["id"],
                requirement_ids=[key],
            )
            req = dict(
                id=key,
                kind="deliverable",
                text=title,
                acceptance=criteria,
                source_ref=source,
                basis=[s["id"] for s in plan["analysis_sources"]],
                characteristics=list(plan["quality_model"]["characteristics"]),
            )
        tasks.append(t)
        updated.append(req)
    order = layers(tasks)
    ids = [t["id"] for t in tasks]
    detail.update(source=source, plan_hash=entry["plan_hash"])
    plan["work_groups"][0]["tasks"] = tasks
    plan["requirements"] = updated
    _require(
        len(plan["policies"]) == 1
        and set(plan["policies"][0]["requirements"]) == set(old),
        "方針の適用範囲を確認してください",
    )
    plan["policies"][0]["requirements"] = ids
    plan["milestones"][0].update(
        requirements=ids,
        artifacts=ids,
        criteria=[t["purpose"] + "を受領" for t in tasks],
    )
    plan["execution_order"] = [
        [dict(detail_plan=detail["id"], task=k) for k in batch] for batch in order
    ]
    plan["change_reason"] = (
        reason
        + "\n詳細日程 "
        + source
        + " 追加 "
        + ",".join(sorted(set(ids) - set(old)))
        + " 廃止 "
        + ",".join(sorted(set(old) - set(ids)))
    )
    return plan


def prerequisites(goal, evidence):
    """A request to compare implementations needs a versioned baseline."""
    if not re.search(r"現行|既存|現状",goal) or not re.search(r"差分|比較|対比",goal):
        return []
    if re.search(r"比較方法のみ|比較手順のみ|比較は対象外",goal):
        return []
    needed = {"比較対象の経路":r"経路|アダプター|adapter",
              "基準版":r"(?:/blob/|/commit/|main |HEAD )[\da-f]{7,40}\b|(?:基準版|HEAD|版番号)[：: ]+[\w.-]+",
              "現行動作の根拠":r"既存実装|現行の資産|実装状況[：:]|観測結果[：:]|稼働実績[：:]"}
    if "K契約" in goal:
        needed["K契約の版"] = r"(?:K契約|Knowledge.*仕様|契約版|K\d\d仕様)[^\n]{0,65}(?:v\d+\.\d+|[：:]\s*[\da-f]{7,40})"
    return [name for name,pattern in needed.items() if not re.search(pattern,evidence)]


def assessment(plan, state):
    tasks = {}
    requests = [row["text"] for row in state.get("requests",[])]
    first = requests[0] if requests else ""
    boundaries = [line.strip() for line in re.split("[。\\n]",first)
                  if re.search("対象外|含みません|行いません|実施しません|公開はしません",line)]
    for group in plan["work_groups"]:
        for task in group["tasks"]:
            tasks[task["id"]] = dict(method=assess(task["goal"],True),
                capability=task.get("capability"),skill=task["skill"],version=task.get("skill_version"),
                verification=task["verification"],condition=task["completion"],inputs=task["inputs"],
                readiness="条件付き" if task["inputs"] else "実行可能")
    return dict(purpose=plan["goal"],tasks=tasks, exclusions=boundaries,
                deliverables=[r["text"] for r in plan["requirements"]],
                approach=state.get("approach"),sources=[d["sha256"] for d in state["sources"]],
                evidence_digest=_hash(_bytes([s["sections"] for s in state["sources"]])))


def admission(state, revision, task, extra=()):
    """Recheck approved evidence before reserving any author attempt."""
    record = state.get("assessments",{}).get(revision)
    if not record:
        return
    if record.get("sources") != [d["sha256"] for d in state["sources"]]:
        return "資料の版が異なります。PMが承認時の入力と照合してください。"
    if record.get("evidence_digest") and record["evidence_digest"] != _hash(
            _bytes([s["sections"] for s in state["sources"]])):
        return "資料の内容が異なります。PMが承認時の入力と照合してください。"
    sections = [s for doc in state["sources"] for s in doc["sections"]]
    evidence = sections or [r["text"] for r in state["requests"]]
    missing = prerequisites(task["goal"]+" "+task["completion"],"\n".join([*evidence,*extra]))
    if missing:
        return "資料補完待ち：PM・資料提供担当が確認する項目　"+"、".join(missing)
