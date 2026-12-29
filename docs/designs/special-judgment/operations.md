<!-- xid: 8BC05BAD1909 -->
<a id="xid-8BC05BAD1909"></a>

# 合議を使うホストと審査担当の操作

この機能はリポジトリ内で呼び出す Python の窓口を提供する。通常起動で自動的に有効にはならない。実環境への導入には、認証済みの呼出元と管理対象の定義、通知・再開・予算の接続が必要になる。端末で任意の利用者名を入力して承認する経路は設けない。

## 1. ホストを用意する

同じ権限で共有できる範囲ごとに、他の主体が変更できないディレクトリとSQLiteファイルを割り当てる。ローカル時刻はUTCのUnix秒を使う。既存の KnowledgeReader に現行の検証入力を渡し、KnowledgeUpdater に別途認証・承認・ゲート証拠を設定する。テストの資格情報発行機能は登録しない。

```python
from tools.pm_mechanism import aggregate_verified
from xrefkit.special_host import SpecialHost
from xrefkit.special_judgment import SpecialJudgment
from xrefkit.decision_handoff import special_review, pm_restart

host = SpecialHost(reader=reader, updater=updater, services=services,
                   runner_args=runner_args, materials=materials, clock=clock)
service = SpecialJudgment(private_db, host, clock=clock, lease=60, rounds=1)
summary = aggregate_verified(expected, receipts, trial, revision, judgment=service)
for row in summary["judgments"]:
    print(row["request_id"], row["status"], row["reason"], row["decision_id"])
```

上の変数は接続先が渡す。具体的な一時環境は tests/test_special_host.py の Trial を参照する。既存レビューの verdict、missing、actions を先に検査し、影響する処理は個別の判断結果でも止める。ordinary と reused は既存の許可条件の下で次の処理へ渡す。resumed は再配送しない。それ以外は自動で実行しない。

- services.items が試行・版に紐づく管理項目をすべて供給する。request_id は再送で固定し、別の要求と共有しない。knowledge_key は組織・規則の系列ごとに固定する。別系列には別のキーを割り当てる。互換性を判定できない版は別に扱う。
- services.authorize は認証済みセッションから read、respond、cancel を検証し、権限があれば主体識別子を返す。操作対象、判断ID、版、要約値、引数と権限を照合する。AIが生成した文字列を本人確認に使わない。
- services.current は要求単位で現時点の情報と active、permitted、deadline を返す。services.restart は配送IDの重複を防ぎ、実行直前に再検証する。既存の決定引渡しに接続する場合、pm_restart に root、journal、parent_log、pm_log、source_log、current、assessment を渡した戻り値を使う。PM側 current はPMの最新状態、assessment は解消した不明点と影響の証拠を提供する。承認対象の版・担当・決定内容・再開条件が合わなければ停止する。
- services.notify はイベントIDを保存して受領済みの二重通知を防ぐ。通知先にも同じ閲覧範囲を要求する。services.resolve は呼出しIDに対応した保存済み回答か、不明なら None を返す。確認できない呼出しを新規投入しない。
- materials は許可された版付き参照から検証済みのバイト列を返す。資料本文に他役の回答や個別案件の秘密が混じらないことは配布前に確認する。runner_args の model、cli_dir、output、auth は実行管理側に限定する。実行器は Linux の Rootless Podman を想定する。資格情報を審査票に入れない。

## 2. 人が審査する

```python
for card in special_review(service, "list"):
    print(card["summary"])
view = special_review(service, "detail", decision_id=selected_id)
# 担当者が詳細と根拠を確認し、その版を指定して操作した時だけ呼ぶ
result = special_review(service, "respond", decision_id=view["decision_id"],
                        version=view["version"], digest=view["digest"],
                        action=chosen_action, reason=human_reason, **chosen_fields)
```

|操作|追加する引数と確認事項|
|---|---|
|approve|提示版を承認する。別途正式登録の承認と読戻しが必要になる。|
|revise|proposal に rule を含む修正案を指定する。履歴に元案を保持し、新しい版を再度承認する。適用条件が変われば元の承認を使わず、ホストで別要求として再評価する。|
|once|request_ids に対象要求だけを列挙する。一般登録を行わない。|
|return|proposal の roles に調査対象役を列挙する。reason に不足資料と再開条件を書く。|
|reject|reason に却下理由、禁止条件、代替指示を書く。反対案は承認されない。|
|reopen|却下後、権限がある人が再審の理由を明示する。|

## 3. 監査と復旧

初回起動時に専用DBに sj_requests と sj_decisions を作成する。既存のKnowledgeカタログの形式は変更しない。pm_restart は PM の引渡しジャーナルに special_restart を追加する。初回の導入前にバックアップを取り、旧版に戻す時は新規受付と配送を止め、未完了効果を照合してから judgment 引数を外す。登録済み規則を取り消す場合は既存の正式な手順を使う。

起動時、応答後、定期監視時に service.recover() を呼ぶ。所有期限の初期値は60秒で、長い呼出しでは処理上限に合わせて調整する。期限切れだけで再投入しない。サービス停止後は判断台帳、PM履歴、通知受領記録、登録ジャーナルを一緒に照合する。台帳の削除によるやり直しを避ける。公開が途中なら同じ効果IDの /stage、/gate、/activate の状態を順に照合する。審査中の版と異なる規則が見つかった場合は人に戻す。

detail の history、opinions、delivery、request_ids と service.metrics() を照合する。連絡先が失敗したら同じイベントIDで復旧する。取消は service.cancel(request_id) で要求単位に行う。すでに外部へ配送した処理の強制停止は別途実行側で行う。検索不能や資料不足を未登録と数えない。未測定値は null のまま扱う。
