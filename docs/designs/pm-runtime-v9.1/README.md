<!-- xid: 77B9C03BD424 -->
<a id="xid-77B9C03BD424"></a>

# XRefKit　PM・Pythonコードレビュー統合案

2026-12-24 ｜ v9.1（作業上の呼称） ｜ 他AIレビュー用・未承認

**提案**　PMが共通の計画と受領を管理し、機械的な検査をChecker、根拠を読む審査を独立Reviewerが行う。Python固有の評価は既存の共通知識・Python知識と組み合わせる。テスト審査と製品審査は資料を開示する時点が異なる。

**現在地**　P2保留。P3のF02は旧Windows複製を読めたため不合格。P4・P5は未着手。今回行ったのは文書統合と静的調査。製品実装、環境変更、試験の合格判定、製品PRの更新、AIへの外部送信は含まない。

|読む順|資料|用途|
|---|---|---|
|1|[対応表と既存実装の調査](01-mapping.md#xid-64574358F0B1)|原案8節、11評価項目、再利用範囲と不足|
|2|[統合設計](02-design.md#xid-A0FCF11FCE06)|担当選択、審査の順序、隔離、記録、判定|
|3|[統合テスト計画](03-tests.md#xid-82B4215F6D62)|v9の115 IDを継承し、16条件を追加提案|
|4|[統合実装計画](04-plan.md#xid-5E06AB1C8C48)|P0〜P7の変更単位、前提、停止条件|
|5|[他AIへのレビュー依頼](05-review.md#xid-66AABDD6C888)|背景、対象版、反証してほしい点、回答形式|
|照合|[試験対応一覧](trace.csv)|元の115 IDを1行ずつ記載。段階、要求番号、関連するQ条件を逆引き|

## 基準資料と版

- [Python原案](06-python-source.md#xid-011FC6A701E7) は XRefKit_Python_Code_Review_Design.md の本文に参照用XIDを追加したもの。元ファイルのSHA256 47a8027a1e4bad92867bbd2d39363c3bff482859a400ace632381ea79f1760d9。
- 比較対象は main 1fc3a95a1721d0ced13ee198ddfabeb760a6f663 の docs/designs/pm-runtime-v9 全12ファイル。既存文書を直接参照する。旧レビュー依頼は経緯の参照用。
- 参照は [設計](../pm-runtime-v9/05-design.md#xid-CE765F8EFE93)、[判断](../pm-runtime-v9/10-decisions.md#xid-7A24E9A00E84)、[試験仕様](../pm-runtime-v9/06-tests.md#xid-7EE1894A6795)、[段階](../pm-runtime-v9/11-phase1.md#xid-BBA08F514150)、[実装順序](../pm-runtime-v9/12-implementation.md#xid-1921F0681E82) を優先。差分の採否が未決の場合は確定v9を維持する。
- 01〜05は統合案。確定版の置換ではない。SHA256SUMS.txt はこのディレクトリの自身を除く8ファイルのGit格納内容を対象とする。レビュー時はPR本文の対象コミットに固定する。
