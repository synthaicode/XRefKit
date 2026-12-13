# VS Code から独立した XRefKit Agent の試行

[選択した作業フォルダを操作するモード](../../projects/vscode-xid-debugger/WORKSPACE.md) は明示的に有効化します。VS Codeが処理と承認を担当し、Runtimeは要求と結果を呼出IDで対応づけます。接続時に作業フォルダを選んだ場合のみ、通常モードで操作できます。比較モードでは依頼と添付画像だけを送信します。

## 汎用コマンド

通常モードの作業セッションで利用者が明示的に選ぶと、共通Runtimeは run_command を提示します。Python側が要求と結果の形式を確認し、ホスト側の command-runner.cjs が選択先を開始場所にして直接起動します。Dockerは不要です。PATH上の実行ファイル名と引数の配列を指定します。シェルへの自動展開はありません。Windowsでは .exe が必要です。

Python の共通Runtimeは、不正な引数をホストに渡しません。`run_command` が有効で、単独の呼び出しが権限と形式の検査を通り、次の問題だけがある場合は、モデルに引数の修正と再提案を求めます。

- `command_control_character` は、引数に CR、LF、タブのいずれかが含まれる場合です。
- `command_argument_limit` は、引数が64個を超えるか、引数配列を空白なしの JSON に変換したときに UTF-8 で8192バイトを超える場合です。

ツールの出力は、`status` が `rejected`、`executed` が `false` の JSON です。`reason` に上記の理由コード、`guidance` に固定の修正案内を入れます。引数の値やエラーの原文は含めません。Runtimeは元の呼出IDに結果を対応づけ、引数を自動修正しません。再提案には新しい呼出IDが必要で、通常どおり検査と利用者の承認を経て実行します。

修正案内は1回の実行につき両方の理由を合わせて2回までです。ラウンド数の上限は増えません。3回目は保留（`held`）で終了します。権限がない場合や機能が無効な場合、複数の同時呼び出し、呼出IDの重複、不正な型や実行ファイル名、NUL・双方向制御文字など他の禁止文字の混入、ホストによる拒否も、修正案内を返さずに保留で終了します。

非ゼロ終了も結果として扱います。未起動時の実行ファイル不明は終了コードを null とします。標準出力と標準エラーは各32 KiBまでで、超過時には truncated が立ちます。時間制限は120秒です。承認取消や停止はAIの再試行対象にしません。実行用の環境変数にはAzureキーを引き継ぎません。プログラム自体のアクセス権は利用者と同じです。

## 既定の読取試験

Project #8 v0.7 の読取試験。VS Code の独自拡張と CLI は同じ Python の入口を使います。利用者が依頼と画像を渡すと、Azure OpenAI は直接回答できます。通常モードの読取試験では必要に応じて公開 Skill を選び、その定義が参照する資料を XID で要求します。質問を追加する場合は必要な前提を再度含めてください。依頼ごとに履歴を分離します。

この経路では Codex を起動しません。XRefKit の起動情報とツール定義はモデルに送ります。サービス内部で適用される指示は観測できません。Skill の定義を読む段階までを扱い、Skill Run の承認、作業ファイルの変更、コマンド実行は行いません。

## 最初の試行

Windows のローカル環境で Python 3.12、xrefkit 0.7.18、xrefkit-skills-project-management 0.1.12 を使います。作業フォルダ外の本人管理の場所に、次の JSON を UTF-8 で保存します。パスを手元の絶対パスに合わせ、root には信頼できる XRefKit リポジトリを指定してください。

~~~json
{
  "provider": "azure-openai",
  "endpoint": "https://example-test.services.ai.azure.com/openai/v1",
  "deployment": "your-deployment",
  "skills": ["work_progress_coordination"],
  "root": "C:/src/XRefKit",
  "ledger": "C:/private/project8.sqlite",
  "priorMicrousd": 0,
  "reserveMicrousd": 1250000,
  "maxRounds": 3,
  "enableLive": false
}
~~~

上のゼロは模擬試験専用です。リポジトリ直下の PowerShell で次を実行します。

~~~powershell
$env:XREFKIT_AGENT_PROFILE = 'C:/private/profile.json'
$env:XREFKIT_AGENT_PYTHON = 'C:/private/venv/Scripts/python.exe'
$env:XREFKIT_AGENT_OFFLINE = '1'
$env:PYTHONUTF8 = '1'
'{"requestId":"try-1","model":"azure-openai","prompt":"How should I hand off progress?","images":[]}' |
  & $env:XREFKIT_AGENT_PYTHON packages/xrefkit-agent-runtime/agent.py --config $env:XREFKIT_AGENT_PROFILE --offline
~~~

拡張を使う場合は上の環境変数を設定した同じ PowerShell から別の VS Code インスタンスを起動します。

~~~powershell
code.cmd --new-window --user-data-dir "$env:LOCALAPPDATA/XRefKit/P8Trial" --disable-extensions --extensionDevelopmentPath "$PWD/projects/vscode-xid-debugger"
~~~

コマンドパレットで「XRefKit: Runtimeに接続」を選び、通常モードで azure-openai を選択します。入力欄に画像を貼り、送信対象を確認してから依頼します。進捗は拡張内の実行表示で追えます。模擬結果は画像の認識精度や実接続の証明に使えません。Core 計画画面の照合には対応する PM 実行記録が必要です。

## 有料試験に移る条件

- P8-V07-04 第2版により、指定の Azure OpenAI リソースの gpt-6.2-sol-1 でだけ、プロファイルに `"budgetPeriod": "sol-20261220"` を設定できます。期間は2026年12月13日22時以上、12月21日0時未満（日本時間）です。期間外・指定先不一致では停止します。新しい利用目標は19,000円で、期間内の累計額による停止は Azure 側に委ねます。Azure 側の停止設定は Runtime から確認できません。1回の予約 1,250,000 マイクロ米ドルと台帳記録を維持します。予約額は請求額の計算には使えません。
- 期間指定がない場合、Project #8 の実 API 予算は未精算の予約を含めて累計 20 米ドルです（P8-V07-02）。P13 で既使用額と未確定予約を照合します。priorMicrousd には台帳外の累計額を百万分の一米ドル単位で入れます。同じプロジェクトの試験は同じ台帳と繰越額を共有します。台帳を切り替えて枠をリセットしないでください。
- 料金、モデル、入力上限、試験範囲が確認できた場合のみ、本人管理のプロファイルに実際の endpoint と deployment を設定し enableLive を true にします。キーは環境変数 AZURE_OPENAI_API_KEY だけに設定します。CLI は --offline を外し、拡張は XREFKIT_AGENT_OFFLINE を解除して再起動します。
- 依頼、画像、起動情報、取得した公開資料が指定先に送られます。秘密や非公開資料を含めないでください。停止操作はローカル処理を止めます。送信済みの処理や課金が取り消されたとは判断できません。
- 模擬と実接続は別の記録に残します。保留時には実行 ID、最後の工程と理由を確認してから次の操作を決めます。自動で別モデルへの切替や再送はしません。

[Azure OpenAI Responses API](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/responses)
