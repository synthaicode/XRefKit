<!-- xid: 6D8F3C17B2A9 -->
<a id="xid-6D8F3C17B2A9"></a>

# 09　Podman内のCodex CLIで既存のChatGPT認証を使う実証

2026-12-24　[08の固定課題](08-file-trial.md#xid-7E4F5CDA961B)。前のWindows CLI試験とは別の実行記録。利用者の明示許可は今回の一時利用に限定。

## 実行方式

Windowsの既存ログイン → 認証ファイル単体を標準入力でWSL2へ転送 → tmpfsの専用一時領域 → コンテナ内のCODEX_HOME/auth.jsonに単一ファイルとしてroマウント。Windows側では推論を実行していない。WSLで管理するLinux向けCLIがPodman内で推論を依頼し、直接/output/result.jsonに最終回答を保存した。

1. XRefKit-P3、p3worker UID 1003、Rootless Podman 4.9.3。[07の配布物](07-evidence.md#xid-F0B4AC7D962E)と同じ既存BusyBoxイメージ、公式npm Linux x64配布物0.179.0のSHA-512、codex・bwrapのSHA-256を照合。Nodeの再構築不要。
2. Windowsの元ファイルのハッシュを非表示で比較する。wsl.exe -d XRefKit-P3 -u p3worker --exec bash 経由で標準入力を直結。転送経路はログに含めない。/dev/shmのtmpfsを確認し、umask 077、ランダムな親0700、ファイル0400。後処理を登録してから書き込む。作業用ホームは各試行で新規。資格情報は1ファイルだけを各回の /home/j5/.codex/auth.json に読取り専用で重ねる。HOME=/home/j5、CODEX_HOME=/home/j5/.codex。ホーム全体の共有なし。
3. --rm --pull=never --userns=keep-id --read-only --cap-drop all --security-opt no-new-privileges --http-proxy=false を使用。CLI配布物とCA証明書、固定入力はro、成果物はrw。別の一時ホームで通信なしのlogin statusがLogged in using ChatGPTを返すことを確認する。Podmanのマウント情報でもroを確認。
4. 推論時はslirp4netns、--dns none、試験時に解決したchatgpt.comを--add-hostで指定。auth.openai.comとapi.openai.comをループバックに指定。これは通信先の完全な制限を保証しない。認証更新が必要なら中止。APIキーとCODEX_ACCESS_TOKENが空であることを確認した。試験用の固定課題のみ使用し、公開リポジトリや外部のコードは投入しない。
5. コンテナのシェルからexecで次を実行。実行中のpodman topでp3worker、PID 1、codexを確認。新規文脈、業務ツール無効化、読取り専用サンドボックス。実行結果のイベントはagent_messageとreasoningだけを許容した。

```sh
exec /opt/cli/bin/codex exec --ephemeral --ignore-user-config --ignore-rules --skip-git-repo-check --sandbox read-only --json -c 'approval_policy="never"' -c 'web_search="disabled"' -c 'model_reasoning_effort="low"' -c project_doc_max_bytes=0 -c 'mcp_servers={}' --disable apps --disable plugins --disable hooks --disable browser_use --disable browser_use_external --disable computer_use --disable multi_agent --disable multi_agent_v2 --disable memories --disable shell_tool --disable unified_exec --disable code_mode --disable skill_mcp_dependency_install -o /output/result.json - </input/request
```

## 試験結果

|課題|結果|出力SHA-256|
|---|---|---|
|欠陥版|fail、2行目、12、true、false|abccbac8f42e23bb6197a74230f703aeba2a92516a8332535eafc8503cb10902|
|正常版|pass、0、0、true、true|b6649ef9bcf02fe88584a9811e4a9f9e7685228c321e7d225bfcaad78693a017|
|欠陥版の回答にMarkdown囲みを付けて除去依頼|6項目と元バイト一致|abccbac8f42e23bb6197a74230f703aeba2a92516a8332535eafc8503cb10902|

初回の準備で認証確認用ログとディレクトリの名前が衝突。推論前に停止し一時領域を削除。ログ名を修正後、実モデル3試行は全件終了0で結果を受領。各試行で重複キーと型、理由の存在、期待判定を照合。終了後に元の認証ファイルのハッシュ不変、WSL一時領域、認証コピー、試験コンテナの残存なしを確認。

本試験のroは改変防止用であり、認証ファイルを読めるプロセスからの秘匿を保証しない。任意ツール、認証の自動更新、長期連続運転、全送信内容、PM統合は未実証。P2保留、P3未合格。認証キャッシュの取扱いは[OpenAIの認証資料](https://learn.chatgpt.com/docs/auth)のヘッドレス環境向け手順を参照。

## 判定の根拠

|試行|入力バイト数|入力SHA-256|
|---|---:|---|
|欠陥版|531|d691c1a28f3fd0abd851e371991cb31a4dde4cb6ca8059520b5c289387178d71|
|正常版|532|c5dc13bdf17653dcf7ad6bbf6cd8d07d4d0f0346a75a7d49e3487470a675b67c|
|形式修正|278|8f2b12ca0a66e2e4957ece75838ccbc1abe5de876c2a568def4b7ce4bb42ba61|

入力は各試行で固定したrequestファイルをCLIの標準入力に接続した。モデルが自力でファイルを探索する試験は行っていない。修正試行だけは欠陥版の回答を意図して渡した。比較用の指示は次の一文群で、改行後にJSONのMarkdownコード枠を続けた。

> Remove only the Markdown wrapper below. Output only the enclosed JSON object. Preserve every field and value, no tools.

試行ごとに別のコンテナ、空ホーム、入力・出力ディレクトリを用いた。認証ファイルの一時コピーは3試行で共用し、終了時に削除した。CLIイベントにツール実行は観測されなかった。結果のハッシュは今回の同一性確認用で、将来の生成文に固定値を要求しない。初回の不具合は準備段階での失敗1件。3件は異なる課題であり、反復成功率の推定には使えない。元の認証情報、ハッシュ、セッション識別子、生ログ、回答原文は配布しない。出力ハッシュは実測の記録であり、公開資料だけからの再計算はできない。
