<!-- xid: 2FAD591BF725 -->
<a id="xid-2FAD591BF725"></a>

# 出典の記録方法

原本を取り込んだら、`knowledge/` の各ページの末尾に出典を記録します。取り込みから参照までの手順は[資料の取り込み・参照・更新](004_overall_flow_for_humans.md#xid-E01E6695A30A)にあります。

## 資料の種類と記録する項目

PDF や Excel では、原本のパスと該当するページ番号またはシート名を記録します。Web ページでは、元の URL、保存したファイルのパス、保存日を記録します。

## PDF の記入例

```md
## 出典

- source_type: pdf
- source_path: ../sources/vendor/product/spec-2026-01.pdf
- source_locator: page=12-14
- extracted_at: 2026-01-31
```

## Web ページの記入例

```md
## 出典

- source_type: web
- source_url: https://example.com/docs/feature
- captured_path: ../sources/web/example.com/feature-2026-01-31.html
- captured_at: 2026-01-31
```
