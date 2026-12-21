# 外部31本の移管台帳

外部PMの直接・条件付き参照17本、適用6本、修正と検証5本、Brownfield 3本。呼出しの存在を稼働実績に数えない。下表の確認試験に加え、全行でG21の旧配置非依存を確認してから廃止を判断する。関連機能の存在は完全代替を意味しない。

| # | ファイル | 観測した機能 | 移管先と不足分 | 検証 |
|---|---|---|---|---|
| 1 | server.py | start_work、本文と委任元、承認優先 | Desktop入口で単一受付へ | A17 |
| 2 | document_host.py | 文書の台帳、承認証拠、監視 | PM desktop_documentsと会話連携を接続 | D03、G19、G21、D10 |
| 3 | project_route.py | 候補と継続判定 | PM desktop_continuityへID対応を集約 | G01 |
| 4 | project_plan.py | 計画履歴・実行中照合 | PMのactive・finishへ旧委任を対応付け | G19 |
| 5 | routine_permission.py | 通常作業の許可取消・候補反映 | PM権限とCore許可、適用前照合を分離 | D08 |
| 6 | runner.py | キューの排他取得・担当振分け | Controlと実行先を接続 | G14 |
| 7 | intake.py | 分類と引渡し | Desktop原入力とPM分類を結ぶ | A17 |
| 8 | engine.py | 受付改訂・重複排除 | 入力記録とControlの実行記録に分ける | G14 |
| 9 | integration.py | GatewayからPM Skill Runと証明 | Core GatewayとPM公開Skill結合 | G02 |
| 10 | pm_dispatch.py | 常設規則・割当 | PM計画とControlに接続。規則は永続領域へ | G19 |
| 11 | pm_gate.py | 受付完了と委任の突合 | 受付証明と許可を別検査 | G13 |
| 12 | pm_registry.py | 案件・段階・証拠・版 | PMで世代と巻戻し防止を保持 | G19 |
| 13 | code_work.py | 試験選定・文字置換・再修正 | Brownfieldの4 Roleと隔離試験へ | G10 |
| 14 | investigation.py | 読取専用Git構造調査 | 調査Runner。対象範囲と無書込みを検査 | G21 |
| 15 | w0_assignment.py | 固定案件専用の隔離調査 | 調査・試験・報告に分解。固定IDを除く | G19 |
| 16 | desktop_hook.py | イベントと停止通知、発火未確認 | 任意入口。MCPと同一操作として照合 | G14 |
| 17 | work_guard.py | pretoolで引数・許可消費、通常経路未確認 | Controlと実行直前の引数再照合 | G13 |
| 18 | apply_monitor.py | 進捗監視反映 | plan_monitor等の配布検査へ | G21 |
| 19 | apply_monitor_config.py | ポート検査 | 設定の拒否・再起動試験へ | G21 |
| 20 | apply_labels.py | 案件表示名 | dashboardラベル回帰へ | G22 |
| 21 | apply_order.py | 更新順 | dashboard並び順回帰へ | G22 |
| 22 | apply_datetime.py | 日時表示 | 日時・欠損時回帰へ | G22 |
| 23 | apply_project_status.py | 状態表示 | 案件状態の回帰へ | G22 |
| 24 | monitor_rework.py | ポート再利用修正 | 履歴と競合再現条件を保持 | G21 |
| 25 | monitor_acceptance.py | 接続・期限切れ | 受入試験に移す | G21 |
| 26 | label_rework.py | 実データでのラベル修正 | 合成案件の表示試験へ | G22 |
| 27 | order_verification.py | 新しい順と空案件 | 境界試験へ | G22 |
| 28 | verify_datetime.py | 日時と改行差 | Windows実機の確認へ | G22 |
| 29 | brownfield_codex_role.py | 担当制限とGit入力 | tools版を再利用、担当別の読取制限を追加 | G05 |
| 30 | brownfield_test_integrity.py | 保護範囲とPR承認 | tools版とCIを維持 | G20 |
| 31 | brownfield_codex_chat.py | dispatch、候補、期限、記録 | CLIアダプターへ移しMCP公開と分離 | G18 |

## Brownfieldの出所

29・30は基準版toolsとLF化後に一致。実機は各259・148か所のCRLF差。31は調査した別ブランチの3ceb09a5654d7b2ec7d05cce3c1ef28a784d0b4eと完全一致（7,737 B）。基準版の祖先ではなく公開先で参照できるかは未確認。同コミットのAGENTS変更は自動採用しない。code_workはMCPを経由せずdispatchを直接importする。どちらの入口でも同じ実行許可を要求する。
