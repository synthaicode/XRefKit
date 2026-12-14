# XRefKit VS Code XID Debugger — 最小接続シェル

チャット入力、adapter提供モデルの選択、AGENTS.mdの明示読込、実行/停止、Skill名とXIDを組にしたDebug Logを持つローカルWindows用の試行実装です。Coreの権限・Run・品質判定を代替しません。

## 作業フォルダを操作する場合

[作業フォルダの設定と操作手順](WORKSPACE.md) を参照してください。XREFKIT_AGENT_WORKSPACE=1 を指定すると、フォルダを選択してファイルの参照・検索、Gitの参照、承認付きの編集と登録テストを利用できます。この設定がない場合、以下の読取試行を使います。

## Project #8 v0.7 の独立した Azure OpenAI 経路

[共通 Runtime の設定と試行方法](../../packages/xrefkit-agent-runtime/README.md) に従ってください。本人の環境変数 XREFKIT_AGENT_PROFILE があるときは、「Runtimeに接続」でこの経路を選びます。通常・比較ともに送信ボタンで依頼と画像をAPIへ渡します。比較ではツールを使いません。GitHubから取得する場合は、作業フォルダを選び「コマンド付きで接続」を押します。実行のたびにアクセス範囲と引数を確認してください。画像は1件につき PNG・JPEG 合計3枚、変換後の合計48 KiB、各辺1024ピクセルまでです。依頼ごとに新たな実行を始めます。この経路には選択した AGENTS.md や過去の会話を追加しません。

## プロファイル指定がない場合

既定はモデルRuntime未接続です。明示したユーザー設定と「Runtimeに接続」コマンドで、公開Runtime0.0.2を用いる限定テキスト経路へ接続できます。公開Runtime 0.0.2のCodex入口をVS Codeから偽装して呼びません。固定公開startup XIDのmodel提案→MCP読取→同call_id継続と、Core関連付け済みの限定表示辞書作業に対応します。AIによる汎用起動解釈・任意ツールbridgeは未実装です。AGENTSはUTF-8文字列をそのままadapterへ渡し、自然文の固定解析はしません。ファイル選択はこの一回の指定であり、恒久的な探索/階層規則ではありません。trusted local Desktop hostだけを対象にします。

## 従来経路の起動と確認

`code --extensionDevelopmentPath=C:/dev/itsm/XRefKit-vscode-flow-plan/projects/vscode-xid-debugger` で既存VS Codeの開発ホストを開き、コマンド `XRefKit: チャットを開く` を実行します。必要なら隔離した `--user-data-dir` と `--extensions-dir` を指定します。追加インストールは不要です。

開発/試験モード限定コマンド `XRefKit: 開発用合成バックエンドを有効化` はネットワークなしの合成配送試験です。表示モデルは `synthetic-local`、ログは `source=synthetic`。実AI/MCP/Runtime成功ではありません。公開版ではこのコマンドは拒否されます。

`npm test` は依存インストールなしでnode:testを実行します。親のextensionTestsPathから `vscode.extensions.getExtension('xrefkit-local.xrefkit-xid-debugger').activate()` でAPIを取得できます。開発/試験時のみ `api.development.setAgents(bytes)`, `connectAdapter(adapter)`, `controller.run({prompt,model,mode})` を使用可能です。`api.open()`、`snapshot()`、`showDebugLog()`も返します。

## 接続境界

in-process試験adapter v1は `hello()` → `{version:1,capabilities:['raw-input','cancel','no-autonomous-tools','capture'],synthetic?:boolean}`、`models()` → `[{id,label}]`、`run(immutableRequest,{signal,emit})` → `{requestId,mode,text}`。これは先行設計stdio wire全体の実装ではありません。本番接続の登録口はまだ公開していません。

`emit` はrequestIdが現在要求と一致する `sent`（sha256）、`xid.reference`（skillName,xid,stage=acquired/sent/failure）、tool/action/mode提案のみ受けます。XIDイベントの同一request/Skill/XID/stageは一度だけ表示。取消後や旧要求のイベントは採用しません。表示は観測参照であり隠れた思考や真の因果を示しません。任意payloadはログへ書きません。

親の固定されたread-only診断で得た `{distribution,version,hostNeutral,toolRoundtrip,source}` は `api.setRuntimeDiagnostic()` で注入できます。Webview/モデルは実行ファイルや接続先を設定できません。診断はadapter接続や実行許可ではありません。

比較modeはhost入力として固定し、全tool/action/mode変更提案を拒否します。通常modeでは設定された固定公開readだけを許可し、任意toolは保留します。取消は新結果の採用を止めますがprovider取消完了を主張しません。preparedとadapter受領sent hashを分離し、不一致は保留。これはprovider実送信の証明ではありません。

## 範囲と未検証

captureはホストメモリだけで、再起動復元・永続保存・比較差分生成・秘密値保管・課金管理は未実装。取得したAGENTSやpromptを自動ディスク保存しません。Webview再作成でもmodeを復元して自動実行しません。Core Binding/Run相関と固定公開MCP往復は限定接続済み。観点別QAの拡張内起動、ルーティング実AI、汎用Runtime cancel/復旧、Remote/Web互換は未完です。実UI検証は親のextension-host試験記録を参照してください。

capture能力を必須にしているため、一致するsent通知がない結果は `held_capture_missing` です。保留中も処理が未終了なら停止ボタンを使えます。接続の旧世代の完了やdispose後の接続完了は採用しません。開発API `uiEvidence()` はWebviewスクリプトのready受信数とOutputChannelへ渡した最大100件の整形ログを返します。これは画面の視覚確認やAI内部参照の証明とは別の実行証拠です。

上流は `work/2026-11-27_connection-messages/spec.md` C1/C2/C5/C6、`work/2026-11-27_connection-design/design.md`、`work/2026-11-27_binding-admission/result.md`。先行候補全体を完成扱いせず、この最小シェルを新adapter接続前の操作/配送境界検証に使います。

ExtensionMode.Development と ExtensionMode.Test だけが合成adapter/試験APIを利用できます。Productionは従来どおり拒否します。extensionTestsPathではTestになるため、実ホスト試験もこの限定入口を使います。

## Core Runとの参照関連付け（開発接続）

開発/試験API `linkRun({python,log,request})` は信頼されたホストからだけ使います。全パスは絶対パスで、固定argvで公開Coreの `workflow bind-execution` を呼び、Coreが検証したSkill ID/Run IDを採用します。任意Skill名をWebviewやモデルから受け付けません。Run/requestの実ファイルとSHA256を固定し、取得前と取得結果採用前に再照合します。変更・終了したRunは再リンクが必要で、Coreが拒否すれば関連付けできません。

実MCPログは `skill=brownfield.workflow linked_run=... association=linked_run` のように関連する記録を示します。**これは参照診断とRun記録の関連付けで、Skill実行の証明・権限付与・MCPサーバー側bind・モデル配送の証明ではありません。** Runtime接続コマンドは設定された実RunをCoreで検証して関連付けます。自律Skill選択や全工程launcherは未実装です。既存未関連診断はunassignedのままです。

実adapterの自己申告 `xid.reference` は検証済み配送bridgeがないため拒否します。合成adapterのイベントはsource=syntheticで従来通り試験用です。captureの既存sentSha256はadapterの受領通知で、UIにはadapter receivedと表示しprovider実送信と区別します。固定公開toolのprovider receipt相関は実装済みです。全Skill工程の配送/実行を保証する意味ではありません。

## 実MCP参照診断

schema照合は、この2つのtoolの入力がobjectであること、required項目、およびget_document_by_xidの必須xidがstring型であることを確認する限定的なshape検査です。任意のJSON Schema制約を検証する汎用validatorではありません。

`XRefKit: MCP参照を確認` はユーザー設定 `xrefkitDebugger.mcp` の `{command,args,env?,timeoutMs?,maxFrameBytes?}` を使います。commandは絶対パス、shellは起動しません。workspace/folderでの上書きは拒否。モデル/Webviewから接続先やコマンドを指定できません。資格情報を設定/ログへ複写する運用は採用していません。

専用子プロセスでMCP wire 2025-11-25のinitialize、initialized、tools/list、get_startup_context、指定get_document_by_xidを実行し、終了時はその所有プロセスだけを閉じます。既定の要求timeoutは20秒、frame上限2MiBの試行実装値です。既存共有MCPを停止しません。tool一覧の対応schema、結果XIDと本文sha256を照合。重複JSONキー、応答のresult/error競合、未知応答、schema不適合、取消、EOF等を成功にしません。

ログは `source=mcp skill=unassigned xid=... stage=acquired/failure` と要求/session/JSONRPC callを記録します。実取得を表すだけで、AIへの送信、AIのSkill選択、Core起動完了は表しません。公開エラー本文/秘密値は出力せず固定理由コードを表示します。比較モード選択はホストへ同期し、比較中はプロセス起動前に診断を拒否。診断開始時にはチャットを開き停止ボタンを利用できます。

`test/extension-host-mcp.js` は `XREFKIT_MCP_TEST_CONFIG` の明示試験設定から実providerを起動し、正規起動XID、未知XID、取消、比較拒否、OutputChannelログ配送を検証します。`XREFKIT_HOST_TEST_RESULT`へ秘密を含まない結果を出力。これは読み取り診断でありモデルRuntime統合試験ではありません。

前後のファイルhash照合は、持続する変更を検出するものです。Coreの読込とNodeの照合は別操作であり、途中で差し替えて元へ戻す変更を排除する原子的検証ではありません。信頼された固定Core実行環境とホスト入力を前提とする限定実装です。取得時のacquiredログは履歴として残り、その後のRun変更は成功結果の採用を止めます。

## 公開Runtimeへの限定テキスト接続

通常コマンド `XRefKit: Runtimeに接続` を追加。ユーザーglobal `xrefkitDebugger.runtime` の固定設定からproject-owned `runtime-adapter.js` → `runtime_bridge.py` → 公開Runtime0.0.2のRequest/Dispatch/ResponsesTransport/handoffを使用します。Codex Desktopの起動元を偽装せず、VSCode session/requestをRuntimeの相関記録へ渡します。配布Runtimeに汎用CLIがあるという意味ではありません。

設定項目は `python`（Runtime導入Python）, `corePython`, `runLog`, `bindingRequest`, `scope`, `apiConfig`（既存enabled boolean JSON）, `journal`（専用SQLite）, `project`（既定scopeなら空文字）, `prices`（model ID→input/outputの100万token当たり整数microUSD）, `purpose`, `capMicrousd`, `reservationMicrousd`, `maxOutputTokens`, `maxInputBytes`, `deadlineMs`, `allowStoredResponses:true`。パスは絶対パス。workspace overrideは拒否し、モデル/Webviewから実行ファイルや権限を設定できません。キーは既存OPENAI_API_KEY環境から読み、設定やログへ複写しません。APIプロジェクトを指定する場合は一覧と推論の両方に同じ値を使います。

一覧は実API GET /v1/modelsと明示的に価格設定した候補の交差です。掲載は推論能力・品質の証明ではありません。今回ライブ試験はgpt-6-luna、512出力上限、合成入力のみ。固定の本番モデル採用ではありません。Coreが現在のRun/作業項目を検証し、取得したBindingのscopeと固定した元文書hashを照合します。これは任意promptの意味上の承認を代替しません。

**保存境界:** Runtimeはbackground/store=trueを使用し、providerへ入力・出力が保存されます。結果は指定journalへ保存されます。allowStoredResponsesはこの挙動を明示する設定です。私有資料/秘密値の保持方針は未採用で、今回の受入は公開/合成データに限定します。AGENTSは文字列として配送し、固定自然文解析をしませんが、モデルによるMCP起動やコーディングtoolsは未接続です。

Runtime journalで予約・同一要求の重複送信拒否・receipt/結果を保持。取消は元要求へ通知し、可能な間だけprovider cancelを試みます。通信結果不明/期限後/子process強制終了では予約と未確認状態を残し、自動で再生成しません。Nodeが結果ID/mode/型を確認してACKした後にRuntime handoffを完了します。ACKは拡張process受領で、画面表示や品質判定の証明ではありません。Core子processは制御stdinを継承せずDEVNULLを使用します。

Debug Logの `provider_prepared` は公開Transportが組み立てるbodyのhash、`provider_receipt` は対応するprovider response/statusです。実HTTP送信bytesのcaptureやXID送信証拠ではありません。既存adapter receivedとは分離します。比較は本adapterで推論自体を開始前に拒否し、モデルによるtoolや追加外部操作は提供しません。比較推論の本番対応は後続です。

期限は要求処理開始からの送信/採用gate。既に進行中のCore/HTTP呼出はそれぞれのtimeoutまで戻らない場合があり、外側には期限+65秒のcleanup猶予があります。end-to-end SLAではありません。終了済みPIDを停止対象にせず、所有する子だけをcleanupします。完全なcrash復旧UI、OS owner認証、実際の使用モデルの自動照合、MCP tool往復、開発ファイル編集は残件です。

検証記録: `work/2026-11-27_vscode-runtime-bridge/result.md`。新拡張で残りの実装を行う準備としてテキスト往復を実証しましたが、S6実開発移行の完了ではありません。

## 現行追加：固定公開XIDのモデル要求往復

通常Runtime設定に任意の `readTool`（既存MCP診断と同じcommand/args/env形）を指定した場合、project-owned `tool_roundtrip.py` が公開RuntimeのRequest/Dispatch/Receipt/handoffを使用します。提示するtoolは固定startup XID C3A1F78D9B22の読取一件、最大二生成のみ。最初はtool_choiceを指定する限定配送モードです。モデルによるSkill選択や起動完了を意味しません。未指定時は従来text経路を維持。

readTool利用時のpricesはinput/outputに加え `cachedInput`, `cacheWrite`（30m）, `cacheWrite12h` を同じmicroUSD/1M単位で明示します。最大入力単価を予約に使い、不明なusage内訳は料金確定せず予約を維持します。価格設定はモデルを固定採用する機能ではありません。

モデルが返した厳密なalias/args/call/schemaと固定公開本文hashを照合し、previous_response_id＋同call_idで一度だけ結果を返します。能力はhost-gated-public-readを宣言。MCPログは取得、継続receiptに結び付くXIDログは送信を示しますが、内部思考・理解・真の因果を示しません。Core Run/SkillのMCP側bindは未対応なのでSkill名はunassignedを維持します。

比較/取消/古いBinding/API無効/未知tool/重複要求は新規効果を拒否。不明結果を自動再送しません。期限後のprovider取消は未保証。任意tool、AGENTS起動全体、コーディング操作、役割別委任は残件です。以前の「MCP往復未実装」という記述はこの固定公開読取以外に適用します。

証拠はwork/2026-11-27_vscode-mcp-roundtrip/result.md。実Hostの二生成成功と、その後の料金/相関ログ/能力宣言のoffline回帰を区別しています。

## 通常チャットでSkill本文からKnowledgeを取得

ユーザー設定の `runtime.sessionTrial.contextFlow` に `skill_then_xid` を指定し、`runtime.contextSelection` に利用範囲のSkillと空の `documents` を設定します。通常モードの読み取り作業が対象です。設定時は `workspaceTools` と `boundedWork` を外します。

拡張はMCPの起動情報と、Coreで確認した利用範囲内のSkill概要を、利用者の依頼と最初のResponses API要求に入れます。モデルの `get_skill` 要求を受け、対応するCore Runを関連付けて本文を取得します。取得した本文を `function_call_output` で返すと、モデルは本文にあるKnowledgeリンクを必要に応じて `get_document_by_xid` で1件ずつ要求できます。拡張はCoreの取得結果を検証し、各 `call_id` と直前の `previous_response_id` を使って続けます。リンク外、取得失敗、識別子の不一致は本文を添えずに扱います。

各返却をAPIが受理すると、要求ID・応答ID・`call_id`・本文ハッシュを記録します。チャットのターン詳細で、受理したSkillと個別XIDを確認できます。費用予約と取消には既存のOpenAI Runtimeを使います。

## 今後の作業入口：VS Code workspace

リポジトリrootの `XRefKit.code-workspace` をVS Codeで開きます。相対rootを参照するため、別の場所へcheckoutした場合もこのファイルから同じ作業構成を開けます。

- Run and Debugで **XRefKit: Extension Development Host** を選びF5：この拡張を読み込む開発Hostで同じリポジトリrootフォルダを開きます。親はworkspaceのまま維持します。VS Codeが既に開いた同一workspaceを開発Hostから除外するため、子にはfolderを渡します。
- Tasks: Run Test Taskから **XRefKit: npm test**：拡張ディレクトリの既存npm testを手動実行します。Core履歴fixtureの環境変数を指定しない通常実行では、それが必要な4件はskipされます。

workspaceを開くだけではデバッグ/テスト/API/MCP実行を開始しません。接続先、資格情報、Run、API予算、Trust許可をworkspaceへ埋め込まず、既存のuser設定/有効なRun/権限条件を使います。この入口の準備は、新拡張自身による残りの実装が完了したという意味ではありません。

## Core関連付け済み限定作業

application設定runtimeにboundedWork（agents/prompt/beforeSha256）を明示した場合だけ、通常実行結果のstrict JSONを固定reasons.ja.jsonへ適用し、固定data checkerを実行します。readToolとの併用は拒否。Coreが検証したscope_inにbounded-reason-mapが必要で、Skill名をモデルから採用しません。packetの入力完全一致、Run/request版、ファイル実体/変更前hash、Trust、取消を検査します。モデルはpath/command/実行コードを指定できません。

生成前にjournal隣の永続claimを排他的に作成し、再接続でも同じ設定で自動再生成しません。生成受領・適用済み未検証・固定データ検証済みを別記録にし、適用後取消/失敗はapplied_unverifiedとして残します。verifiedは固定構造検査であり、意味品質の受入は独立QAです。最終hash確認とrenameの間に外部editorが介在するOSレベル競合を完全排除するものではありません。

比較拒否の理由辞書を新拡張から生成・適用する最初の実作業が対象です。外側のhost実装/QAと拡張内のAPI生成を区別し、任意コード編集や役割別自律実行の完成とは扱いません。

通常モードの選択済みコンテキスト付きソース編集では、ハーネスが `{"edits":[{"find":"変更前","replace":"変更後"}]}` を処理します。設定で指定した対象と検証器に対し、許可範囲で一意に一致する差分を一時ファイルで検証してから適用し、適用先を再検証します。チャットにはモデルの応答と、同じ依頼の適用・検証結果が表示されます。適用前の検証が失敗した場合は保留、適用後の検証が失敗した場合は適用済み・未確認として記録します。

## 独立レビュー配送（限定）

application設定reviewWorkで、固定reasons.ja.jsonと公開要求を2つの独立入力へ配送します。各観点はCore quality_reviewer work item/Bindingを持ち、生成担当の会話やprevious_response_id・他観点の結果を継承しません。同じ選択モデルを使うため異モデル多様性や推論上の完全独立性を保証する意味ではありません。親で取得したAPIモデル一覧を内部コピーし、子でも同じ検証済み候補を使用します。

既存qa_gate_reviewの限定packet/根拠/未知/差戻し項目をJSON transportに写し、役割・request・成果hash・要求版を照合します。hostは機械的に欠落/未知/指摘を集約し、両方proceedでも技術受入を自動成立させません。意味統合・最終QA・Run終了は外側の既存手順が担当します。UIは所見回収と技術受入を分けます。

最大2生成、全体期限で取消要求、次役開始前に残時間/取消/Run/成果物を再検査。取消完了・provider課金停止を保証しません。受信raw所見と採用済み所見を分け、片方のみでも元requestへ部分状態を保存します。永続claimで再接続時の自動再送を拒否。比較modeはclaim/API開始前に拒否、元JSONは読取専用です。不足資料はunknown/needs-reviewと具体的引継ぎへ戻し、任意MCP追加取得や全工程自律レビューは未実装です。

## Bounded review classification and re-review

The existing two-role JSON-only review now supports the existing Core QA domain states `done`, `unknown`, and `out_of_scope`, positive observations separate from actionable findings, and a disposition of the pinned prior finding. Required domains are fixed by the host; models cannot exclude them. `collected` remains collection status, not technical acceptance.

For the current `IMPLEMENTATION_DEFECT` transport repair only, a new Run/revised requirements and classification version are linked to immutable prior raw results, the public Brownfield finding, and a before-repair design checkpoint. The original reason JSON stays unchanged. The normal connection UI shows this lineage before the explicit run action. Runtime generation stays bounded to two independent review contexts. Comparison, cancellation, stale source/Run, duplicate claim and invalid result continue to hold. Model `addressed` covers the observable packet/output distinction only; code correction is verified by external independent QA and regression tests. General design-policy/requirement-change workflows, automatic correction and autonomous technical acceptance remain unimplemented.

## Bounded missing-reference continuation

The JSON-only review can request the fixed public Core v0.7.14 QA excerpt through a strict `needs_reference` result envelope. This is host-dispatched structured output, not an OpenAI function call or an MCP retrieval. The host reads the pinned public-source cache only after a matching role/request/allowed-reference request, records source/version/hash separately from provider delivery, and continues the same role with its own completed `previous_response_id`. No parent, producer or peer conversation is inherited.

Each role allows at most one acquisition and continuation. The Runtime journal verifies original model, Binding, session/request and received-result hash; a stable continuation claim prevents replay. Missing-reference claims do not authorize paths or URLs. Cancellation/comparison/stale inputs refuse further effects. Unacquired references cannot be cited as inspected evidence, and no-request results retain unresolved normative basis. UI shows requested/acquired/continued counts; these show host observations, not proof of model comprehension. Final technical acceptance remains separate.

The bounded context-validation profile fixes supported `reasoning.effort=none` for initial and continuation generation. An earlier default-medium trial exhausted its 2500 output tokens entirely in reasoning and returned `incomplete`; it was preserved and handed off, not accepted or blindly retried. Generation body/settings participate in the Runtime request identity. This is a task-specific model profile, not a claim all inventory models support that effort.

Context profiles also send a strict Responses `text.format` JSON schema for a common `needs_reference`/`review_result` envelope. Host validation still rejects incompatible payloads, unacquired evidence and stale correlations. A prior free-text output containing duplicated JSON was preserved and rejected; it was not trimmed into an accepted request. Schema validity does not guarantee semantic review quality or eliminate provider refusal/incomplete handling.

## Formal QA alignment for context review

Context review uses qa-domain-v3: specification/performance/security/license are formal domains; Japanese meaning/trace and wording authority are separate scoped viewpoints. Required specification/security results cover only the supplied JSON/declared trace; performance/license exclusions require reasons. Runtime/code assurance remains outside this bounded evidence scope. Each actionable finding or required unknown carries its own inspected evidence IDs, owner and next action, matched by its handoff row. Host validation checks structure and correlation; independent semantic QA still owns evidence sufficiency and technical acceptance. Historical v2 rework records retain their original contract.

## Bounded QA evidence integration

An explicit qaIntegration profile delivers the unchanged reason JSON delta, actual Core gate eval, scoped triage and prior domain reviews to an independent coordinator input. A second isolated delivery case omits evaluation evidence; it is a test of missing-input handling, not a product defect. The host refuses unsupported proceed results and retains raw responses. Findings generate pending handoff records in the same integration ledger with versions, evidence requirements, owner/action, receipt and stop conditions. The existing Core Run references that handoff artifact after the live phase. Coordinator output is advisory pre-CI routing, separate from technical acceptance and execution authority. Two cases are not two additional reviewers. This qaIntegration profile itself does not authorize correction or next-agent startup; separately scoped qaHandoff modes require a new Run and explicit authorization.

### 限定引継ぎ受領と再統合

qaHandoffは保存済みpendingの隔離配送負例を新Runで受領します。独立executorが固定EVALを要求した後だけhostが版/hash対応した既存Core evalを読取り、別coordinatorへ配送します。新規eval実行・任意shellはありません。旧pendingは保全し、新ledgerの受領/取得/送信/所見処置を記録します。助言判定と技術受入・実行許可は別です。

固定freshEvalモードは受領後にCore 0.7.14を確認し、同じ検証済みdiffを標準入力で一度評価します。モデル指定のcommand/pathは使わず、既存結果読取モードと排他です。評価実行と評価証拠の配送・採用を別々に記録し、比較時は評価プロセスも開始しません。

### 限定非clean差戻し・試験差分修正

noncleanTrialモードは固定scopeを変えず、隔離試験diffの対象名誤りを実Coreで評価し、設計checkpointと実所見を独立修正担当へ渡します。構造化path置換案をhostが限定検証し、試験diffのheaderだけに適用します。修正後は元の正しいdiffと全bytes一致を要求し、同scopeで再評価して別QA担当へ前後証拠を配送します。製品JSON/旧pending/旧Runは変更しません。元missing-evalと試験trial-out-of-scopeは別所見です。新Runの限定許可が必須で、任意ファイル編集や自動汎用修正ではありません。

UIは修正案・再評価・再統合と試験差分の適用状態を区別します。取消や途中書込失敗で適用済み/状態不明となった場合は未検証のまま保持します。書込は原子的置換ではありません。比較モードは試験作成/評価/API/適用の開始前に拒否します。独立QAの助言と全製品技術受入は別です。

通常チャットでMCP経由の進捗調整資料を使うには [接続手順](WORKSPACE.md) に従い「XRefKit MCPに接続」を選んでください。フォルダ操作との併用も可能です。
