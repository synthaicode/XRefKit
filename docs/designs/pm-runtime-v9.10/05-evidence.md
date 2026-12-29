<!-- xid: 278D1F0CA971 -->
<a id="xid-278D1F0CA971"></a>

# 05　進捗の根拠と適用範囲

[現在地](README.md) ／ [テスト計画](03-tests.md)

2026年12月26日に確認した保存記録の索引。リンク先の作業領域はローカル専用で、Git管理の文書と別に保管されている。下表は過去の試験結果の再整理であり、今回の文書改訂での再実行ではない。複数版・異なる試験群の結果を合算して受入件数にしない。

|対象|根拠|読取り上の注意|
|---|---|---|
|基準|[v9の工程](../pm-runtime-v9/12-implementation.md)・[v9.9固定版](https://github.com/synthaicode/XRefKit/tree/349d40110092054ca780a74d7de03b0c88a4b007/docs/designs/pm-runtime-v9.9)・[試験対応表](trace.csv)|v9.9の「P2保留」と「最初の製品変更」は履歴。P2解除後は本版の工程表を使用|
|P2|[単一App再試験](../../../../XRefKit-P2-proof/work/p2/again-report.md)|合成PR #3。独立審査と調整台帳がそろう場合のみ受領。Draft解除後の状態はBLOCKED、別SHAで409。正しいSHAでのマージ拒否を断定しない|
|P3a|[正本と配置](../../../../XRefKit-P2-proof/work/p3a/Q21-report.md)|Actions主体の更新拒否を確認。管理者の例外権限は別問題。Q28は34本中25本を選択した比較で、全依存の解決を網羅しない|
|P3b|[独立審査・Windows・停止](../../../../XRefKit-P2-proof/work/p3check/report.md)|Q30は実行環境4件、Q32は固定ソース構成。旧経路で同世代の再使用を区別できなかった|
|P3c|[試行IDへの変更](../p3c-attempt/01-design.md)・[実行結果](../p3c-attempt/05-execution-review.md)|台帳・監督側で確認した条件。正式Runnerや外部作用を含む検証は残る|
|観点別審査|[未使用9課題](../../../../XRefKit-pm-runner-v99/work/q14/report.md)・[収集差分](../../../../XRefKit-pm-runner-v99/work/t10/mcp-fixed/report.json)・[明示実行](../../../../XRefKit-pm-runner-v99/work/t10/mcp-fixed/run.log)|T01〜T09の必須判定は4件充足、5件不足。T10は通常収集に対する欠落134件、明示実行134件成功|
|提案の有効性|[設計への引渡し](../../../../XRefKit-pm-runner-v99/work/q15/report.md)・[T06・T08の故障注入](../../../../XRefKit-pm-runner-v99/work/q16/report.md)|観点別のPodman出力を利用。設計・作成・独立審査はWindowsの別々のCLI。全工程がPodman化済みとはしない|
|方式審査|[自動選別](../../../work/autoflow/report.md)・[期待値の照合](../../../work/bounded/oracle/report.md)|旧版の観測を反例として利用。初回即受領を求める過剰な期待値は採用しない|
|実行制御|[実時間の待機](../../../work/bounded/live/report.md)・[3経路の共通化](../../../work/bounded/shared/report.md)|旧版での遅延注入と、共通化後の状態応答制御を区別|
|原因別の振り分け|[Knowledge再利用](../../../work/bounded/routing/report.md)・[11件の再評価](../../../work/bounded/axes/report.md)|旧報告の「環境確認11件」は後者で訂正。模擬の決定を正式な判断にしない|
|実モデル比較|[実証報告](../../../work/bounded/liveaxes/report.md)・[照合結果](../../../work/bounded/liveaxes/verified.log)・[障害記録](../../../work/bounded/liveaxes/pm/ticket.json)|実装版1d28663で実施。試験用の接続による画面確認は記録上の事実であり、基盤の必須条件に加えない|

## 実装の所在

- [観点の定義](../../../tools/pm_audit_views.py)、[必須条件と改善提案](../../../tools/pm_coverage.py)、[収集比較](../../../tools/pm_collection_audit.py)、[提案の引渡し](../../../tools/pm_suggestion_handoff.py)
- [方式審査](../../../tools/pm_signal_review.py)、[期待値照合](../../../tools/pm_review_oracle.py)、[3軸判定とKnowledge](../../../tools/pm_review_routing.py)
- [Podman実行器](../../../tools/pm_review_podman.py)、[試行台帳](../../../tools/pm_attempts.py)、[PMの障害管理](../../../packages/xrefkit-skills-project-management/src/xrefkit_skills_project_management/pm_incidents.py)

## 今回改訂した範囲

基準となる設計・試験・工程は本フォルダーの02〜04。v9.9のマッピング、既存のXDDP追跡、個別仕様と測定原本は固定版を引き続き参照する。trace.csv はv9.9の内容を保持した対応表であり、新しい実行結果を記入した台帳ではない。文書一覧に挙げていない試験条件は元の計画を維持する。
