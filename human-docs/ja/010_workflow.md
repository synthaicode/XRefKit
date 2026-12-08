<!-- xid: 7D1E1C0279F1 -->
<a id="xid-7D1E1C0279F1"></a>

# 文書リンクの保守

## XID 管理対象の文書

英語の正本で使う XID とリンクを、次の方法で管理します。日本語文書の扱いは[言語ポリシー](030_language_policy.md)を参照してください。

- Markdown ファイルは先頭付近に XID ブロックを保持する
- 他ファイル参照は `#xid-<XID>` を含むリンクで行う
- 改名/移動/分割/統合の後に `python -m xrefkit xref rewrite` を実行する
- 破綻検出は `python -m xrefkit xref check` を CI などで継続実行する
- まとめて整合を取りたい場合は `python -m xrefkit xref fix` を使う（init + rewrite + check）
- 更新時の人間レビュー用ヒントは `python -m xrefkit xref check --review` を使う（best-effort）

XID は次の形式で記録します。XID から文書の場所を調べる際には、`.xref/xid-index.json` をキャッシュとして使えます。

```md
<!-- xid: 1A2B3C4D5E6F -->
<a id="xid-1A2B3C4D5E6F"></a>
```

`xref fix` が問題を報告したら、リンクを手作業で直す前にその原因を確認してください。AI が参照した XID は作業ログに記録します。

## よくある操作

### ファイル追加

1. `docs/` または `agent/` に Markdown を追加
2. `python -m xrefkit xref init` で XID 付与
3. 必要なら `python -m xrefkit xref rewrite`

### 意味が変わる更新（新しい XID に切り替える）

「同じ XID のままでは別物になる」と判断した場合は、旧ページを消さずに後継ページ（新 XID）を作り、旧→新の関係を明示します。

```powershell
python -m xrefkit xref deprecate <OLD_XID> <NEW_XID> --note "変更理由（任意）"
python -m xrefkit xref rewrite
python -m xrefkit xref check --review
```

`python -m xrefkit xref check` と `python -m xrefkit xref fix` は、問題がある場合に終了コード `1` を返します。
