# XRefKit　4役UNIT側 公開インターフェース 1.0

**確定範囲**　隔離版のUNIT側、工程②。基本設計の4役UNIT共通契約 v0.2、責務境界・公開IF v0.3、変更計画案 v0.4（6-B、先行情報の分離）に基づく。計画の業務名、言語、テスト軸は固定しない。

型の正本は [契約型](../../xrefkit/four_role_unit/contract.py)。[実行口と記録](../../xrefkit/four_role_unit/runtime.py)、[内部制御](../../xrefkit/four_role_unit/control.py)、[公開IF試験](../../tests/four_role_unit/interfaces/)、UNIT本体の[実行ホストIF試験](../../tests/four_role_unit/test_host.py)・[役間IF試験](../../tests/four_role_unit/test_roles.py)と[内部制御試験](../../tests/four_role_unit/test_control.py)を参照。PMのインポート、PM起動、工程の自己承認は不要。成果物の存在と業務上の正しさ、UNIT完遂と工程完了は別の事実である。

[公開レコードのJSON Schema 1.0](unit_runtime_v1.schema.json) ／ [単体試験の判定範囲](unit_runtime_v1_verification.md)

**接続手順**　Unit(path, authority, host) に永続DBのパス、信頼された正本・認可アダプター、実行ホストを渡す。Startは計画固定の参照から組み立てる。拒否された操作の権限・前提違反はStop、入力型の不一致はValidationErrorで呼出元へ返す。起動前の正本照合不能はT01の保留とする。start_proofとauthorityには検証可能な参照だけを使い、資格情報は格納しない。

**配布と記録の境界**　Taskのpayloadは内部の役別配布で、外部の起動入力からの任意上書きはできない。指摘差し戻しのOrderは制御側で組み立てて型と権限を検証する。操作IDを保持して同じStartを照会し、参照先のホストが確定応答を返せない場合は再実行を許可しない。外部照会による待ち時間上限は承認された環境条件で定める。

## 1. 外部境界

| 接点 | UNIT側の入口・戻り | 決定権 |
|---|---|---|
| IF01・02 | Authority.resolve(Target) → Plan | 計画作成担当AI（現行はBrownfield）が業務条件を定め人間が対象版を承認。正本管理が承認と版を結合。UNITは指定版を再照会する |
| IF03 | Unit.start(Start) → Notice | PMが起動条件を判定。内部制御は承認参照、対象、開始権限、承認版の実入力、環境を照合し、許可された処理だけを実行する |
| IF04・05 | Host.prepare / execute / lookup / inspect / allowed_delta、Task → Receipt | 実行ホストは資源と観測記録を提供。実配布と基準の指紋、本人・版、環境、必須根拠、対象版を内部制御が照合 |
| IF06 | Notice の waiting / held / invalidated、権限制限した Unit.hold_detail(target, human_detail_ref) | UNITが停止地点・根拠・判断先・再開条件を記録。PMは公開状態による進行と人間への送達を管理。未着だけで指摘0件を確定しない |
| IF07 | Notice の candidate | 出力と同版の証拠を固定した候補。UNITは完了IDも適合証明も発行しない |
| IF08 | 制限された Unit.evidence(evidence_ref) と Unit.history(target) | 契約適合検証が原記録・実行ホスト・正本を照合する。UNITの記録は証明の入力。履歴・保留明細は公開進行IFに含めない |
| IF09 | Unit.control(Control) の receive → received | PMが証明と受領条件を照合して確定した受領を、当該候補に一度だけ対応付ける。UNITから人間受入や後続起動を指示しない |
| IF10 | Unit.control(Control) の hold / resume / invalidate → Notice | 権限と対象参照を照合。外部保留、根拠ある再開、失効を区別。新たな条件が必要なら計画作成担当AIへ返す |
| IF11 | 起動に先立ちPMが確定した許可入力をStart.inputsに対応付ける | 先行ID、先行完了参照、分岐、組合せ、接続、後続・失効影響先はPMが保持。UNITは受信した入力だけを照合する |

単体では外部との接続をAuthority・Hostの二つのポートで与える。製品の認可済み正本、実行基盤、検証主体、PMとの接続は今回の境界外。ABIはPythonの型とJSONの値で固定し、通信方式には依存しない。

## 2. 公開レコードと版

未知フィールドを拒否する。入力は厳密な型で検証し、JSONは各型の model_validate_json で読む。承認計画・要求と配布物の指紋は fingerprint で求める。モデルをJSON値に展開し、キー順ソート、文字列はUTF-8、空白区切りなし、NaN禁止、SHA-256の小文字16進とする。識別と同一性照合に使用し、承認権限の代用には使わない。検証に必要な原証拠は別途保全する。

| レコード | 必須情報と適用条件 |
|---|---|
| Target | project, plan, revision, unit, contract, approval, interface。interface は文字列 1.0。契約と承認は固定された参照。作業の識別は project・plan・unit。計画改訂、再通知、別起動でも修正上限は継続する |
| Start | target, plan_digest, launch, operation, inputs, resource, start_proof。明示的な改訂継続だけ continuation に失効参照を指定。Q-1は対象と操作、Q-2は入力実体、Q-3は承認資源の参照と開始証明。役別条件や修正権限の外部指定は禁止 |
| Artifact | id, version, digest, ref, format。実データは権限付き参照。入力ID、集合、版、指紋が一致し、ホストで実体を読めることを求める |
| Control | target, launch, operation, action, subject, authority。対象は現在の通知参照。resumeは当該保留ID、receiveは当該候補IDに限定する。重複操作は現在の確定状態を返し、衝突・旧通知・無権限はStopで拒否する |
| Notice | target, launch, operation, state, reference, unresolved。提出回はsubmission。候補・受領にはoutputs、business_result、evidence_refを付す。保留時はreason、decision_by、resume_conditionと保留参照を返し、詳細を人間向けに分離する。参照は対象版・状態と組み合わせて使用する |

同一承認の反復起動は有効な既存起動を返す。waiting は継続照会中。初回と同じStartの再送で記録済みタスクを照会する。実行済みか不明な操作は重複起動しない。holdは保留、invalidateは利用資格の停止、receiveは受領記録である。計画の判断が必要な保留を一般のresumeで解除できない。新版は元の履歴を失効させ、正当な継続参照と別の承認版を要求する。上限到達後に人間が追加修正を必要と判断したときは別IDのUNITを計画変更で追加する。

## 3. 承認正本のUNIT部分

| 正本 | 固定する項目 |
|---|---|
| P-1 | target、purpose、計画全体の指紋と承認記録への結合。認可元は指定版の一意性、可用性、取消し、変更範囲を検証する |
| P-2 | inputsと各担当のread。閲覧権限と版を個別に制限する。先行完了を待つだけで入力閲覧権限は生じない |
| P-3 | outputsのキーが必須集合。形式、生成・復元・再利用等の許可、審査軸を固定。各IDは1件。成果物集合を計画上の識別子に展開して事前固定する |
| P-4 | executor、各axesのchecker・reviewer、independent。担当者、Skill、版、実装指紋、実行器・方式、配布条件、証拠種別を固定。担当兼務、未割当、未定義参照を拒否 |
| P-5 | axesのID、criterion、revision、timing、scope、役別instruction。独立審査のpolicy、分類用指示、内部制御のcompletionを区別。必須範囲の未評価を合格に変換しない |
| P-6 | supplement_limit と repair_limit は別々に0または1。repair_scope は成果物IDから許可する操作IDへの対応、prohibited は禁止操作。allow_partial は混在時の許可分の分離可否 |
| P-7 | 各Assignmentのenvironment、閲覧・書込、通信、権限、Podman指定、実体・担当・実装・証拠。指定不能時は保留。ホストが別方式へ自動代替することを禁止 |
| P-8 | 当該UNITのcompletionとpublic_results。共通の必須判定は内部制御が適用する。業務固有の意味は各必須タスクが評価し、その根拠を残す。業務結果が不一致でも原記録の作成UNITが完遂できる場合がある |

## 4. 役別IFと6-B

すべての配布はTaskで識別する。id、role、axis、assignment、submission、payloadを固定し、Receiptのtask_id、delivered_digest、actual、context、started、ended、evidence、resultを照合する。方式から役を削除しない。配布予定・要求・開始・終了・結果・採用は別に追跡する。CheckerとReviewerは全必須軸の同一提出回が必要。未受領の結果は成功扱いにしない。

| 経路 | 渡すもの | 必須応答 |
|---|---|---|
| IF05-E Executor | 許可入力、目的、必須出力、業務結果の許可値。再提出時は前版と確定指示 | Submission。提出集合、出典・生成根拠、指摘ID別の対応、公開業務結果 |
| IF05-C Checker | 内部の必須集合と実測一覧、同版の許可実体、軸別検査条件 | 内部の全件照合票と指定検査のEvaluation。欠落版は全欠落を一括してIF05-Dで補完対象にする。Reviewer・独立審査は起動しない |
| IF05-R Reviewer | 担当軸の固有基準・版・対象範囲・時点・許可実体・Checkerの同軸結果 | Evaluation。判定・根拠・反証・未評価範囲・指摘。未実施、別版、担当違い、配布漏れ、未評価、証拠不足で候補を出さない |
| IF05-J 独立審査AI | 同版の全必須結果に1件以上の指摘がある場合だけ、指摘と承認済み方針・許可根拠を別文脈へ配布。成果物への直接参照なし | Classification。全指摘IDの各1分類、理由と参照。方針判断不要・必要・不明のみ。修正権限の付与、再採点、承認を受け付けない |

**6-B（T06・07）** 内部制御が修正対象、操作、禁止事項、残枠を照合する。許可分を一つの order にまとめて **Executorへ直接返す**。PMへの許可要求は発生しない。

- order は指示ID、種別、対象提出回、対象IDと版、許可操作、禁止事項、指摘一覧。各指摘はID、対象成果物、箇所、指摘内容、根拠、評価軸・基準、是正条件、元タスクと提出版に対応する。
- 方針判断が必要・不明または権限外は人間へ保留。混在は許可された分離条件が成立し対象が独立する場合だけ許可分を一括返却し、未解決分の保留を維持する。
- 指示と消費は同じトランザクションで確定。Executorは全対象指摘IDの対応を返す。ホストが実差分・禁止操作を照合し、Checkerと全必須Reviewerが新版を最初から再検査する。
- 同版全必須結果が揃い指摘0件なら独立審査への配布・起動は0件。適用不要の根拠と参照を保存する。未解決、必須不合格、採用不能な根拠が一つでもあれば完了候補を出さない。

## 5. 信頼境界・障害・互換性

Authorityは正本と権限を確認する接続先。承認参照や指紋だけで起動を許可しない。permitsは対象と用途を限定して照合し、許可を確認できる場合だけTrueを返す。receiveは既存候補についてPMが確定した受領通知である。発行権限・真正性・有効性の照合はPM側が行う。UNITは完了適合証明の発行元になれない。

Hostは担当への実配布と実測を独立に観測し、許可されたデータ、通信、実行権限、分離と回収を強制する。prepareで実割当を照合し、executeをタスクIDごとに一度だけ行う。実行中はNoneを返し、lookupは同一IDの確定結果を取得する。起動拒否、未実施確定、期限切れ、状態不明は理由付きの例外を返す。inspectは原物から同一性を確認し、allowed_deltaは実書込の許可範囲を確認する。ホスト側の監視期限とAI分類品質の判定条件は事前に固定する。実行値による承認条件の差替えは禁止。

UNITはSQLiteに起動・指示・送信予約・結果・回数・保留・候補を保存する。結果不明時は履歴照会に限定する。ホストはタスクIDを冪等に扱い、確認できない場合に処理をやり直さない。履歴は同一の永続DBで管理し、破損時は正本復元を要する。ローカル指紋は同一性照合用で、権限分離や外部証明を提供しない。証跡閲覧APIは適合検証・人間・監査向けにアクセス制御する。PMの進行判断に役別明細を使わない。

公開契約は1.0。未知版、余分な起動項目、役別条件による上書きは拒否。必須項目、状態の意味、権限、上限を変える場合は契約改訂の対象。内部の証跡形式の変更は公開候補と適合証明の意味を保存する限りPMへ波及させない。基本設計の先行参照をPM側に寄せた差分はP-2、Q-2、IF02・03・11に適用する。正式な基本設計書の原文とPM製品は今回の変更対象外。
