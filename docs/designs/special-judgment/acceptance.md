<!-- xid: AE846EDBEE13 -->
<a id="xid-AE846EDBEE13"></a>

# 特別判断の受入試験と判定方法

## 再現条件

隔離したWindowsのチェックアウトで Python 3.12、pytest、MCP 依存を用意する。MCP の標準入出力試験は子プロセスの環境を限定する。試験用環境の site-packages に置く .pth でこのチェックアウトの packages/xrefkit-skills-project-management/src と packages/xrefkit-skills-brownfield/src を参照させる。日常環境のパッケージを変更しない。テストの承認者と証明資料は一時カタログに限定する。

```powershell
python -B -m pytest -p no:cacheprovider -q -s tests/test_special_judgment.py tests/test_special_host.py tests/test_special_wire.py
python -B -m pytest -q -p no:cacheprovider tests/test_pm_mechanism.py tests/test_pm_mechanism_v2.py tests/test_knowledge_ports.py tests/test_contribution_returns.py tests/test_decision_handoff.py tests/test_engineering_decision.py tests/test_unknown_resolution.py tests/test_pm_review_runner.py tests/test_pm_review_evidence.py tests/test_pm_test_handoff.py tests/test_governance_entry.py packages/xrefkit-skills-project-management/tests/test_dr51.py tests/test_cli.py tests/test_mcp_package_routing.py tests/test_mcp_setup.py tests/test_mcp_skills_extension.py tests/test_mcp_skills_transport.py tests/test_mcp_subagent_startup.py tests/mcp_catalog.py tests/mcp_client_flow.py tests/mcp_server_initialize.py
```

## 判定表

|観点|主な試験名|観測する結果|
|---|---|---|
|管理項目と通常経路|receipt_boundary、routing、identity|不正な受領証を拒否。通常経路・検索停止・承認済み再利用では余分な役を起動しない。言換えと別経路を区別する。|
|独立性|minority、invalid_result、malformed_runner_response|初回の役別資料を照合し、意見を固定した後で比較する。反例と未解決を残し、不正な引用や実行失敗を審査票に変えない。|
|重複と復旧|race、inflight、serial_replay_and_measurements|別プロセスで同じ要求と別案件を競合させる。合議・票・初回通知を各1件にする。後任が前任の保存結果を照合する場合と、外部の正式判断が先着する場合の双方で遅延結果を破棄する。|
|停止点|restart、delivery_retry|予約、役の完了、審査票、通知先の受領、承認、最初の再開で停止させる。再起動を繰り返しても票・通知受領・再開が増えないことを調べる。|
|人の決定|isolation、response、competing_responses、applying|他の範囲、古い版、競合判断、権限喪失を拒否。修正、今回限り、差戻し、却下、再審を分ける。|
|MR02|mr02、review_through_fresh_catalog|Aで開始、Bが参加、審査と登録を分けてAとBを再開。新しい判断DBのCが同じ正式XIDと版を使い、操作が異なるDは別の判断となる。|
|既存基盤|unverifiable_is_not_absent、replacement_requires_fresh_gate、pm_revalidates_each_delivery|検証不能を空集合と混同しない。旧承認を使い回せない。担当変更と開始権限失効を別の遷移で検査する。|

審査結果は work/judgment/review、review2、portsreview、wirereview4 の role-result.md に残す。初版の却下理由は並行投入と再送の混同、期限切れ担当の確定検知不足、空の審査一覧で誤って合格する条件。改訂では判断IDから直接状態を読み、初回投入履歴、照合、票の不在、遅延前後の履歴を検査する。

試験中のトークン値は模擬応答の値で、実利用量に換算しない。別に work/judgment/probe.py で既存実行器の probe モードを使う。CLI の固定ハッシュ、Rootless、役ごとの別コンテナ、終了コードを確認する。認証ファイルや実モデルは使わない。これだけではモデルが判断理由を正しく説明することを確認できない。
