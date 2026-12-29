<!-- xid: F9B65FD8B767 -->
<a id="xid-F9B65FD8B767"></a>

# 実機・配布物の比較記録

調査時点のWindows上のディスクを比較した。実行中プロセスのメモリや過去の全実行に遡る保証はない。利用者固有のパス、原文、台帳、認証情報は公開しない。

## PM 0.1.15の由来

[CI実行 50203813159](https://github.com/synthaicode/XRefKit/actions/runs/50203813159) のジョブ154831976081、コミット4688b9e2。保存wheelのSHA-256は `a5c2bd933ae5d6e135c4697fd9dde9390e45993bbded6a30546f68138397dc70`。CIと一致。導入メタデータの58件のハッシュ一致は現在の実ファイル一致を意味しない。専用環境名に残る旧版番号は導入版を示さない。

| 比較 | 結果 |
|---|---|
| リリースGitとwheelのPM Python | 24本一致 |
| wheelから専用PMへ | 7本変更、10本追加、計34本 |
| 専用PMから基準版35本へ | 28本一致、6本差分、基準版だけにruntime_bridge.py |
| 個別変更17本の内訳 | 13本一致。desktop_detailは末尾LF 1バイト、processはエラー文言。pm_codexとtask_runnerはCLI探索・事前検査等の挙動差 |
| 差分6本のうち残る2本 | confirmation_interpreterは管理呼出しへの接続、domain_agreementsはKnowledge参照が基準版に追加 |

専用環境はCore 0.7.21、PM 0.1.15、Brownfield 0.1.6。専用環境内でOpenAI Runtimeの導入を確認できなかった。基準版PMと専用Coreの一時的な読込みでxrefkit.knowledge_portsの欠落を確認。基準版同士では読込み可。外部intake、server、document_hostのchecked呼出しは基準版で必須のstageがない。document_hostのavailable呼出しも互換性がない。後二者は静的判定で、稼働中の置換試験は行っていない。

## その他の差分

- 実機のdashboard、dashboard_pm、plan_monitor、contribution_returns、contribution_adoptionのPythonは基準版Gitと一致。pm_progress_view.htmlは実機54,740 B、基準54,504 B。実機は連携コードで表示対象を再選別し、コードなしなら非表示、記録なしなら連携設定、案件・計画・委任・実行変更時は展開状態を再判定。基準側にもサーバーでの抽出があり、混入の実発生は未証明。G22で追試する。
- 外部設定にMCP入口、Hook、作業領域の常設規則とGateway資料が存在。資料の追記テンプレート2件は基準版とJSON一致。未追跡のガバナンス8件のうち同名4件で定義ハッシュ等に差。design_flowはtrialとstableが混在。どれが実採用されたかは未確認。
- [移行時](07-migration.md#xid-0B13F2E313DF)に対象の全ファイル一覧を再取得する。調査対象パッケージの比較をPC上の全Pythonの検証へ拡張解釈しない。
