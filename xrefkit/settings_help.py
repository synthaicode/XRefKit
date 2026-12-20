"""Offline settings reference for people and machine clients."""

from __future__ import annotations

import json
import sys

from .settings_topics import TOPICS


_LABELS = {
    "location": "設定先",
    "default": "既定値",
    "requires": "利用条件",
    "set": "設定手順",
    "verify": "確認方法",
    "reset": "元に戻す手順",
    "caution": "注意事項",
}
_USAGE = "usage: xrefkit help [topic] [--json]"


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    args = [arg for arg in argv if arg != "--json"]
    if args in (["--help"], ["-h"]):
        args = []
    if argv.count("--json") > 1 or len(args) > 1 or (args and args[0] not in TOPICS):
        print(f"{_USAGE}\nAvailable topics: {', '.join(TOPICS)}", file=sys.stderr)
        return 2

    if as_json:
        result = {"schema_version": 1}
        if args:
            result.update(id=args[0], **TOPICS[args[0]])
        else:
            result["topics"] = [
                {"id": key, "title": data["title"], "command": f"xrefkit help {key} --json"}
                for key, data in TOPICS.items()
            ]
        print(json.dumps(result, ensure_ascii=True))
        return 0

    # Windows pipes may default to a code page that cannot encode Japanese.
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args:
        topic = TOPICS[args[0]]
        print(topic["title"])
        for field, label in _LABELS.items():
            print(f"\n【{label}】\n{topic[field]}")
    else:
        print(f"{_USAGE}\n\n機能別の設定方法")
        for key, data in TOPICS.items():
            print(f"  xrefkit help {key:<12}  {data['title']}")
        print("\n一覧や各項目を JSON で取得するには --json を付けてください。")
    return 0
