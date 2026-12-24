<!-- xid: 64574358F0B1 -->
<a id="xid-64574358F0B1"></a>

# 01　PythonコードレビューとPM v9の対応表

[統合設計](02-design.md#xid-A0FCF11FCE06) ｜ [試験計画](03-tests.md#xid-82B4215F6D62) ｜ [実装順序](04-plan.md#xid-5E06AB1C8C48)

原案は [Pythonコードレビュー体制](06-python-source.md#xid-011FC6A701E7)、PMの要求番号は [v9追跡表](../pm-runtime-v9/09-trace.md#xid-6D04DF6FD7D8)。下表の「共通」は言語が変わっても維持する責務。「Python」はPython向けに選択する規則。参照番号 S は下段の調査記録。Q は追加試験条件。

## 原案全8節の行先

|節|v9要求・工程|既存の根拠|統合時の扱い|試験|
|---|---|---|---|---|
|1 基準|R02・R09・R26、P6|S1・S2|共通基準にPython基準を重ね、合意仕様・契約・規約・CIを優先。一般ガイドで未決方針を決めない|Q01・Q05|
|2 体制|R03・R05・R09・R20、P3/P6|S3–S6|Checker、テスト審査、製品審査、PM集約を別責務にする。専門担当を項目単位で追加|Q02・Q07・Q14|
|3 計画|R04・R11・R18・R23、P4–P6|S3・S5・S7|先に基準と比較元を確定し、提出時に比較先と証拠を固定。変更時は依存を再評価|Q01・Q08・Q09|
|4 実行環境|R13・R14・R19・R22、P3|S6・S9|専用WSL2＋Rootless Podmanを第1段階の対象とする。原案のPodman Machineとの同一性は仮定しない|Q03・Q04・Q10・Q12・Q19・Q21・Q28〜Q32|
|5 自動検査|R06・R07・R16・R25、P6|S2・S8|既存検査を個別に採取し、検査失敗、実行不能、期待した再現を区別|Q05・Q06・Q11|
|6 内容審査|R05・R07・R09・R26、P6|S1・S4|11項目を報告の軸に採用。テストの独立導出を先行させる|Q07・Q13–Q15・Q17・Q18|
|7 集約・受入|R09・R10・R21・R23・R27、P5/P6|S4・S5・S7|複数の課題を保持。受領確定と人の最終受入を区別|Q08・Q09・Q12・Q16・Q20|
|8 初回適用|R08・R24・R26、P6/P7|S8–S10|7例を追加条件に対応。実PRはP2解除後の隔離先に限定|Q03–Q06・Q08・Q10・Q13・Q16|

## 11の報告軸と根拠

原案の P01 等に PY. を付け、PM要求 R01、工程 P1 との混同を防ぐ。分類は報告上の主軸。各担当が固有の判定を提出し、PMが完全性を検査し、固定規則で11軸の判定を計算する。単一のSkillに11判定を要求しない。

|原案→統合ID|適用条件・区分|判定の根拠と合格条件|v9要求 / 試験|
|---|---|---|---|
|P01 → PY.P01|公開契約・保存形式変更、共通|互換性決定版と新旧の読込み、移行、破壊許可が一致|R04・R12 / Q13|
|P02 → PY.P02|依存・Python版変更、Python|対応版、wheel、依存一覧と採用許可が一致|R16・R18 / Q11|
|P03 → PY.P03|運用・権限・機密・性能、共通|適用方針、実測、権限記録が揃い上限内|R13・R14・R22 / Q03・Q15|
|R01 → PY.R01|全変更、共通|要求ごとの正常・境界・欠損・異常が合意挙動と一致|R02・R25 / Q06・Q13|
|R02 → PY.R02|全変更、共通|実呼出し元、既存データ、前後比較で維持対象に後退なし|R06・R07 / Q13|
|R03 → PY.R03|全変更、共通|責務・依存方向・既存機能との重複を差分と呼出し元で説明可能|R03・R09 / Q14|
|R04 → PY.R04|共有状態・型境界等、Python|反復入力・欠損・イテレータ消費後も契約を満たす|R07・R09 / Q14|
|R05 → PY.R05|例外・資源・並行・再試行、共通＋Python|途中停止時の資源解放、保存整合、重複防止を証明|R10・R21 / Q12|
|R06 → PY.R06|全変更、共通|期待値の独立性、実対象への到達、欠陥検出力を確認|R05・R24・R26 / Q07|
|R07 → PY.R07|使い方・運用変更、共通|文書、ヘルプ、移行手順が同じ版の挙動と一致|R12・R17 / Q14|
|R08 → PY.R08|件数・I/O・外部呼出し影響、共通＋Python|固定データで件数別の呼出し回数・時間・使用量が予算内|R08・R22 / Q15|

## Z1　対応表の版 3

次の K01〜K12 は既存 python_review（F1A7C3D9E241）の出力を参照する本表内の識別子。SkillのIDや出力語彙は変更しない。PMは12行を必ず計画に展開し、非適用も理由を残す。複数軸に現れる同じ所見は一次所見IDで1件に数える。

|参照|固有カテゴリ|報告先|確認例|
|---|---|---|---|
|K01|静的基準|PY.P02・PY.R06|設定済み検査と人の判断の境界|
|K02|資源効率|PY.R08|件数に伴うI/O増加|
|K03|運用の回復性|PY.P03・PY.R05|中断後の復旧|
|K04|同期・並行性|PY.R05|二重受領|
|K05|必須業務入力の整合|PY.R01・PY.R04|必須キーを既定値で補う処理|
|K06|ライフサイクル|PY.P02・PY.R03・PY.R07|対応期限と廃止手順|
|K07|例外処理|PY.R05|例外の握り潰し|
|K08|時刻・ロケール・文字コード|PY.R02・PY.R04|既定文字コードへの依存|
|K09|状態と決定性|PY.R04・PY.R05|共有可変値|
|K10|不確実性と上申経路|PY.P03・PY.R01|不明状態の成功扱い|
|K11|契約・スキーマ|PY.P01・PY.R02|保存形式の版欠落|
|K12|追跡と文脈の伝搬|PY.R02・PY.R03|案件IDの伝搬漏れ。XDDP追跡は別担当|

|報告先|主たる証拠の作成者と補足|
|---|---|
|PY.P01|互換方針責任者の決定、Checkerの生成元別互換記録（Q22）、K11|
|PY.P02|依存・対応版の方針責任者、Checkerの配布物一覧、K01・K06|
|PY.P03|運用責任者、実機担当、K03・K10。Z9対象はPython対応専門Skillの一次判定も必須（Q27）|
|PY.R01|要求責任者、修正設計の追跡表、qa_gate_reviewの追跡・ドメイン確認、K05・K10|
|PY.R02|変更対象と証拠を結ぶ追跡表、qa_gate_reviewの影響評価、Checker回帰結果、K08・K11・K12|
|PY.R03|設計審査担当とK06・K12。設計前提の疑義はconstraint-derivationで根拠を導出し、決定は方針責任者へ|
|PY.R04|python_reviewのK05・K08・K09と反復試験|
|PY.R05|python_reviewのK03・K04・K07・K09と停止試験担当|
|PY.R06|test-reviewの独立導出・欠陥検出、Checkerの収集・実行、K01|
|PY.R07|文書・運用担当による実物との突合とK06|
|PY.R08|性能担当の実測、Checkerの計測記録、K02|

カテゴリの報告先は関連を示す。例えばK05の所見だけで要求全体を承認できない。テスト変更なしでも既存テストの妥当性を確認する。報告軸の除外が一次所見を隠す場合は計画を再評価する。

## 実装調査記録

2026-12-24。リモート参照 main とローカル origin/main は共に [1fc3a95a](https://github.com/synthaicode/XRefKit/tree/1fc3a95a1721d0ced13ee198ddfabeb760a6f663)。[P3参照版](https://github.com/synthaicode/XRefKit/compare/1fc3a95a1721d0ced13ee198ddfabeb760a6f663...6c8a3a77f97d6ca3ded5659d4f5a52827ab21d68) 6c8a3a77f97d6ca3ded5659d4f5a52827ab21d68 と main の差は S9 の4ファイルのみ。以下のパスはこのmainのルート基準。PM/ は packages/xrefkit-skills-project-management/src/xrefkit_skills_project_management/ を示す。製品の動作試験は行っていない。検索で該当が見つからない場合も、他の環境や外部Runnerまで不存在とは断定しない。

|根拠|ソースで確認した事実|再利用範囲と不足|
|---|---|---|
|S1|skills/python_review/SKILL.v1.md、skills/qa_gate_review/SKILL.v1.md と tests/test_language_review_definition.py、tests/test_implementation_review_selected_family.py が存在。knowledge/source_analysis/100_common_source_analysis_criteria.md（5F21C8A41001）は責務、依存、境界等を定義|共通評価軸と既存Skillを候補にする。定義の存在は実行環境での採用・起動を保証しない|
|S2|knowledge/python/100_python_review_spec.md（A9B7C6D5E4F1）8–38行は共通軸、静的検査との重複排除、適用外と確認不足、baseline_unavailable を区別|11項目で既存の必須軸を削らない。セキュリティ所見はsecurity_review、設計前提の疑義は既存の制約導出手順に引き渡す|
|S3|PM/public_binding.py:13–55 の prepare は計画中のdesign_flow/test_flowに公開版ロックを付与し検証。DEFAULT_VERSION は0.4.1|既選択Skillの版固定を再利用。これだけで必要工程の導出やPython Reviewerの登録にはならない|
|S4|PM/task_runner.py:463–527 はSkill入力の検証、実行、成果物に対するquality呼出しを持つ。responsesの案件経路は_document_runへ分岐|品質照会の存在を、別主体の実証や11項目の網羅検査として扱わない。決定論の実行経路を分ける|
|S5|PM/process_blocks.py の verify_saved、validate_receipt、verify_run、_receipt_journal と PM/design_review.py の receive_finding は成果物照合、受領、版付き設計指摘の処理を持つ|版・重複処理の考え方を再利用。設計指摘の既存スキーマにPython判定を混在させない|
|S6|tools/brownfield_codex_role.py:23,53–89 は4役、出力制限、Git archive展開を実装。test-reviewはrole-result.mdに限定|試験と製品の書込み分離を維持。アーカイブ全体から一部を除外する方式は独立導出時の明示許可一覧に不足。4役に製品ReviewerとCheckerは含まれない|
|S7|xrefkit/runtime_control/ledger.py の reserve:355以降は同じ案件・work_idの未完了呼出しを照合。start、record_result、reconcileが存在。host.pyには_role、_allowedがある|予約・世代・照合を検証して再利用。全案件で1枠、Coreの受領確定とPM追記の一貫性は別途試験|
|S8|tools/run_quality_gate.py:11–42 はpytest、xref、Skill、pack等をcheck=Trueで順に起動。.github/workflows/brownfield-project-management-integration.yml:23–40 はPython 3.12で隔離pytest。python-runtime-windows.ymlはWindows専用。python-package.yml:247–260 はwheel確認に3.11/3.12/3.13|対象別に検査定義を採取。停止した後続を成功にしない。全変更へのRuff・型検査の新規強制はしない|
|S9|P3限定 tools/pm_phase1_isolation.py、`tests/test_pm_phase1_{isolation,stdio,writer_stop}.py`。別途ラボの合成試験記録あり|検証用。mainの追跡Pythonにpodman文字列の一致なし。製品Runnerへの接続・実台帳の遮断は未証明|
|S10|#357のhead 34154b33c543640d4190d16f5fa61381f44d2640 はmainとの差が tools/brownfield_codex_chat.py と tests/test_brownfield_codex_chat.py。mainの .github/workflows/brownfield-test-integrity.yml はpull_request_targetを使用|P1のmain取得条件は調査時点で未達。別途、既存CIの承認組不一致を04で記録。P2の変更・公開は行わない|
|S11|skills/python_review/SKILL.v1.md の exclusions、outputs、category_coverage、判定規則。skills/qa_gate_review/SKILL.v1.md は追跡・影響、skills/review_report_composition/SKILL.v1.md は判定を維持した表現を担当|Skillごとに固有出力を照合。報告担当は新規技術判断を作らない|
|S12|skills/security_review/SKILL.v1.md（7C4E9A2D1F60）5・48・109行はC#を明示|Pythonへの適用能力はこの定義からは確認できない。Python向け審査の採用・担当確認が必要。未登録時はH09|

S9の参照専用ブランチは `codex/pm-phase1-isolation-review`。取得できなければ検証不能と記録する。4ファイルはWindowsラボ用。別途実施したWSL測定の手順・生ログや製品の実装完了を証明しない。

## v9.3で追加する根拠と適用範囲

対応表版3ではK01〜K12の分類と11軸の名称を維持し、各軸に必要な一次記録の適用条件を計画時に固定する。判定の順序は[設計§7](02-design.md#xid-A0FCF11FCE06)を使う。入力に欠落がある場合も、説明担当が代わりに判定してはならない。

|指摘|根拠と限界|設計上の要求|追加条件|
|---|---|---|---|
|N1|前回の実機観測でDesktop所有者はローカル管理者グループに所属。非昇格トークンだけでは分離の証拠にならない|v9.4では担当からの旧配置の参照と権限の悪用を検査。Desktopのリポジトリ参照は許可|Q21|
|N2|v9の02、03と05に配布物、外部ホスト、SQLiteの記載あり。B0と稼働版が同一とは限らない|生成元・形式・移行方針ごとに試料と期待値を固定|Q22|
|N3|qa_gate_review の trace_continuity はWhy、What、Where、How、TM、実装、証拠を要求|修正設計に簡易形式を許す追跡表を必須化|Q23|
|N4|現行CIが照合するPR番号・base・headと、人が操作したことを示す証拠は別|#357に限定した手続上の分離。P2の技術的分離は未証明|Q24|
|N5|review_report_composition は検出結果・技術判断を保持する|PMが判定・根拠参照を固定し、報告担当は文章のみ作成|Q25|
|N6|ローカルの到達可能性だけでは提供者側の状態を確定できない|設定の実効証拠、送信の直接観測、残余リスクを別記|Q26|
|N7|qa_gate_review は単一ドメインを扱えるが、Python固有の検出力や専門性の同等性までは確認できない。S12参照|共通知識とPython固有知識を用いた専門Skillを先行整備。QAだけで代替しない|Q27|

N1・N2は過去の証拠から導いた試験要求。今回の文書作成で利用者を変更したり実台帳を採取したりした事実はない。

## v9.4の適用範囲

過去の合成試験ではRootless Podmanで役割別の資料を渡し、ホストの通常権限では旧複製を読めた。後者は旧基準の不合格という観測。担当に渡った情報の証拠は別に必要である。これらはローカル試験の要約で、PR内で再現済みの実装とは扱わない。

|対象|再利用候補|追加する責務と試験|
|---|---|---|
|管理側の版照合・Git worktree|S9、B0〜B2の識別|内容と実行記録を分け、役割別に選択・検証。Q28・Q29|
|テスト審査・製品審査|既存の一次判定と11軸への対応|導出、照合、製品審査の入力を分ける。Q30|
|起動・受領・停止|v9の世代確認とCore確定|マウント元の再利用防止、成果検査と旧世代拒否。Q31|
|Windows固有の確認|稼働配布物と対象版の照合|Podmanの結果と分離。Q32|

今回の改訂で11軸の対応表版3は変更しない。

## v9.5　レビュー指摘の追跡

前版でM番号の追跡を欠いたため、二つのレビューをまとめ直した。下表は設計上の処置であり、試験済みという意味ではない。

|指摘|根拠と変更|設計02・計画04|試験03|
|---|---|---|---|
|J1|N1の過去観測と、AIから実際に行使できる権限を区別|§8、P3a|Q21|
|J2|親の整理文が承認を経て解答を含む場合を遮断|§3・8.3、P3b/P6c|Q04・Q30|
|J3|既存の自由文・全体展開を本番の担当に流用しない|§8.2、P1/P3b|Q03・Q19・Q29|
|J4|探索、競合、正準バイトを固定し、別実装で比較|§8.1、P3a|Q28|
|J5|既定とkeep-idで結果が違う。CLIと実担当を区別|§8.2、P3b|Q19・Q29|
|J6|実行枠の解放と削除の再試行を分離|§8.4、P3c/P5|Q12・Q31|
|J7|代用品と製品を段階別に検査|§8、P3a/P4/P5|Q21|
|J8|公開例とPMから見えない検出力試験を分離|§8.3、P6c|Q07・Q30|
|M1|管理PMと担当を別の実行主体にする|§8、P3a|Q21|
|M2|所見の処置と違反の確定を明示|§6・7、P6c|Q17・Q25|
|M3|構造調査の登録確認と既存追跡表への対応を先行|§10、P6a|Q01・Q23|
|M4|WindowsのmxcとLinuxの内側隔離は別測定|§8.2、P3b|Q19・Q32|
|M5|外部ホストの読取り実体も版固定|§9.1、P6b|Q13・Q22|
|M6|#357にも専門審査を要求し、未公開変種を導入|§7、P1前/P6c|Q27|
|M7|#357の処理を先行。base変更で承認を再照合|P1、N4|Q24|

**コード照合**　[#357の原本](https://github.com/synthaicode/XRefKit/blob/34154b33c543640d4190d16f5fa61381f44d2640/tools/brownfield_codex_chat.py)は最大32,768 UTF-8バイトのpromptをファイルで渡す。[起動側](https://github.com/synthaicode/XRefKit/blob/1fc3a95a1721d0ced13ee198ddfabeb760a6f663/tools/brownfield_codex_role.py)はコミットをarchive展開し、管理ファイルを除外、Windowsでmxcを指定する。このままでは役割別許可一覧を保証しない。[design_flow](https://github.com/synthaicode/XRefKit/blob/1fc3a95a1721d0ced13ee198ddfabeb760a6f663/skills/design_flow/SKILL.v1.md)は登録済み構造調査を要求する。対象の登録充足は未確認。レビュー提供の探索件数は方式差の例であり、当方の再測定値や期待件数には採用しない。

## v9.6　指摘と検証箇所

|指摘|採用する変更|02と04|03の必須変種|
|---|---|---|---|
|K1|担当実行主体がWSLを所有し、PMと停止管理を分離|§8、P3a|Q21・Q03|
|K2|名前空間内と外側を別々に照合|§8.4、P3c|Q12・Q31|
|K3|代替・必須依存、抜粋、一覧全体の符号化を固定|§8.1、P3a|Q28|
|K4|main起点の隔離試験とP1の受領を分離|§8.2、P3b・P1|Q24・Q27|
|K5|発言の伝達者と作成者を区別|§8.3、P3b・P6c|Q30・Q07|
|K6|直接起動の結果を受領しない|§8.2、P3b・P5|Q03・Q29|
|K7|任意所見の再判定を別計上|§7、P6c|Q25|
|K8|中継が推論要求・応答の機能を制限|§8.2、P3b|Q19・Q26|

基準mainの [loaders.py](https://github.com/synthaicode/XRefKit/blob/1fc3a95a1721d0ced13ee198ddfabeb760a6f663/xrefkit/loaders.py) に代替importがある。[既存の手順](https://github.com/synthaicode/XRefKit/blob/1fc3a95a1721d0ced13ee198ddfabeb760a6f663/docs/guides/117_brownfield_test_roles.md#L8) に役割起動の直接経路がある。レビュー報告の到達122件は当方で再集計していない。既存WSLで確認した範囲は07に限る。

## v9.7　ファイル受渡し方式のレビュー対応

R01〜R12は今回のレビュー内の番号。v9の要求番号Rとは別に管理し、記録には接頭辞 file-review/ を付ける。02 §11と04の作業単位を対応付ける。

|指摘|機械的に固定するもの|試験|工程|
|---|---|---|---|
|R01|形式・整合性・意味の判定を分離|Q05・Q17|P6|
|R02|修正前後の所見、判定、根拠の保存|Q08・Q25|P5〜6|
|R03|資料不足を有効な応答として扱う|Q04|P3b|
|R04|合否に依存しない再提出条件|Q05・Q25|P6|
|R05|書込み終了後の回収|Q12・Q31|P3c|
|R06|試行別領域、世代と一度限りの受領|Q08・Q31|P3c〜5|
|R07|許可ファイル、容量、リンク検査|Q29・Q31|P3b〜c|
|R08|次の担当に必要な欄だけを再構成|Q07・Q30|P3b〜6|
|R09|共通契約とSkill固有契約の版|Q01・Q09|P3a〜6|
|R10|原因別上限と合計予算|Q12・G16|P5|
|R11|実行方式と起動条件|Q02|P6|
|R12|認証と推論、入出力を別々に検証|Q19・Q26|P3b|

L1は07の訂正とQ31、L2は専用構成の採用時に限るQ21、L3は08とQ19、L4はQ28見本一本化、L5は担当向け抜粋名の置換、L6は04の取込み順で扱う。

基準mainの [brownfield_codex_role.py](https://github.com/synthaicode/XRefKit/blob/1fc3a95a1721d0ced13ee198ddfabeb760a6f663/tools/brownfield_codex_role.py#L203-L224) はexecを新規文脈で起動し、ユーザー設定と規則を抑制、指示を標準入力に渡す。呼出し部分に個別のログイン処理はない。認証の保持、担当に渡る資料、モデルに許すツールを別に検査する。従来の全展開は流用しない。

## v9.8　認証と実行場所の区別

|経路|認証を消費するCLI|確認したこと|適用範囲|
|---|---|---|---|
|08の環境変数|Linuxコンテナ|合成値の到達と形式拒否|専用トークンでの推論は未実施|
|Windows側CLIの先行対照|Windows|ChatGPTログインと結果の往復|Podman内起動の証拠から除外|
|09の単一ファイル連携|Linuxコンテナ|読取り専用マウント、PID 1、実モデル応答、出力回収|ツール無効の合成試験。正式な担当登録は保留|

file-review/R12とL3は合成課題の実認証まで確認。R01・R02・R04に関しては正常、欠陥、形式修正の各対照を得た。R08・K5の由来検査やK8のサービス側制限、R10の予算管理、Q31の実台帳との統合はこの3試行では判定しない。

## v9.9　V1〜V6の扱い

|指摘|方針と残る証拠|試験|
|---|---|---|
|V1|一括入力と探索を区別。33本での実証に続き依存閉包、容量超過、必須確認漏れを検査|Q19・Q28・Q29|
|V2|一時利用は継続運用の許可に含めない。更新経路の遮断を別途実証し、常用は日常認証と分離した直列利用を候補に残す|Q19・G16|
|V3|任意シェルを許さず、検索と行読取りは許可表経由。シェル方式は名前付きプロファイルで合成秘密の遮断を実証するまで使わない|Q03・Q19|
|V4|担当の参照とDesktopによる管理変更を別記。保護条件の緩和を推定しない|Q21|
|V5|モデル指定・応答・コンテナ・出力の対応を記録。過去の未採取値は補わない|Q19・Q26|
|V6|PID 1とランタイムの終了、外側の監督と通信補助を照合。無関係な拒否だけでは停止しない|Q31|
