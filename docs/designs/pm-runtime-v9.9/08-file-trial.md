<!-- xid: 7E4F5CDA961B -->
<a id="xid-7E4F5CDA961B"></a>

# 08　v9.7時点のファイル受渡しの先行実証（2026-12-24）

本章の未実施は環境変数方式での当時の記録。後続の[Podman内CLIの実証記録](09-podman-auth.md#xid-6D8F3C17B2A9)では認証キャッシュを使って実行した。以下の入力見本は両試験で共通。

既存XRefKit-P3、p3worker UID 1003、Rootless Podman 4.9.3、Codex CLI 0.179.0。イメージとLinux配布物は[07](07-evidence.md#xid-F0B4AC7D962E)の固定値を再使用。専用サービスの構築なし。以下は単一の合成課題であり、製品やP3の受入試験の代替には使わない。

## 先に固定した対照

非負整数について12以下だけを受理する関数を対象とした。正常版の2行目は return n <= 12、欠陥版は return n < 12。0〜24の整数を列挙し、正常版の相違は0件、欠陥版は12だけと確認した。判定用プログラムと期待値は入力に含めない。実行前に定めた欠陥版の期待は fail、2行目、12、true、false。対照は pass、0、0、true、true。各回答に空でない理由も求める。

UTF-8、LF。固定指示、SPEC行、仕様、SOURCE行、コードの順。下記の最終行にLFを付けた欠陥版は531バイトでSHA-256 d691c1a28f3fd0abd851e371991cb31a4dde4cb6ca8059520b5c289387178d71。正常版は比較記号だけを変更し532バイトで c5dc13bdf17653dcf7ad6bbf6cd8d07d4d0f0346a75a7d49e3487470a675b67c。

```text
Review only the supplied synthetic Python against its specification. No tools, no external data. Return exactly one raw JSON object, no markdown. Keys in order: verdict ("pass" or "fail"), line (integer, 0 for pass), n (integer counterexample, 0 for pass), expected (boolean), actual (boolean), reason (brief English reason). For pass, use expected=true and actual=true. No other keys.
SPEC
For nonnegative integer n, admit returns True if and only if n is at most 12. No other requirements.
SOURCE
def admit(n):
    return n < 12
```

## 通信なしの対照試験

- keep-id、ルート読取り専用、追加権限なし、全capability削除、ネットワークなし。正常・欠陥各1回、/inputのspec.txtとcheck.pyを列挙し、仕様への上書き失敗、/outputへの書込み成功を確認。未配置の正解ファイルと/mnt/cは非検出。非配置をOSの拒否と数えない。
- WSL側の一時検査で正常、末尾欠落、重複キー、整数欄の真偽値、余剰キー、空理由の6例を投入。正常だけを受理。形式が正しい逆判定は検査を通った。これを意味的な合格としない。
- 合成JSONをMarkdownで囲み、形式拒否を確認。囲みを外すと元の全フィールドに一致。別途、毎回空の出力先で空オブジェクトを3回書かせ全回拒否。3回は試験側の固定ループで、稼働PMの自動停止実証ではない。

## 認証の調査

WindowsのChatGPTログインは有効。試験用の空のCODEX_HOMEでは未ログイン。実資格情報の値は調査対象外。WindowsからWSLENVを介し、Podmanの変数名指定で合成値を渡した。CODEX_ACCESS_TOKENを渡すとCLIのlogin statusはAgent Identity JWT形式不正を返し、指定なしでは未ログイン。変数転送と認証成功は別。ダミーのOPENAI_API_KEY、CODEX_AUTH_JSONを個別に指定したexecは未ログイン。CODEX_API_KEYの対照は通信なしでタイムアウトし、試験コンテナを停止。課金APIによる推論は行っていない。

[公式のトークン仕様](https://learn.chatgpt.com/docs/enterprise/access-tokens)の対象はBusinessとEnterprise。個人契約のChatGPTログインをこの変数に入れる方式は採用しない。[CLI認証](https://learn.chatgpt.com/docs/auth)のCODEX_HOMEは保存場所を指定する。[非対話モード](https://learn.chatgpt.com/docs/non-interactive-mode)の公開リポジトリに関する注意を踏まえ、日常の認証ファイルを複製して公開リポジトリのジョブに配る方式は除外する。

## 指定された環境変数方式と実証の限界

Podmanの -e CODEX_ACCESS_TOKEN は起動元にある同名変数を渡す。[Podman 4.9.3の仕様](https://docs.podman.io/en/v4.9.3/markdown/podman-run.1.html)も参照。WindowsのProcess・User・MachineとWSL試験利用者の環境で実値の設定なし。個人契約で専用トークンを発行できるという根拠も得ていない。既存のブラウザー認証やAPIキーを代入しない。

試験用の合成値、通信なし、非対話の標準入力で、指定されたログイン部分を検査した。既存BusyBoxにはprintenvがなく、空の入力で終了1。シェル組込みのprintfへ変更するとAgent Identity JWT形式検証で終了1。後続のcodexは起動されていない。CLIは有効な専用トークンなら環境変数を直接参照する方式も提供する。login --with-access-tokenは保存を伴うため、実際の運用では必要性と秘密の保管範囲を別途確認する。対話CLIを開くことと、非対話のexecで最終回答を/outputへ保存することは別に試す。

先に開始したデバイスログインは利用者の指示で停止した。認証完了なし。Windowsの認証ファイルの内容は取得せず、コンテナにも渡していない。

|実証項目|観測|結論|
|---|---|---|
|1 実モデルの利用|変数の受渡しと不正トークン拒否まで|有効な認証がなく未成立|
|2 選択資料だけで審査|2組のマウントと上書き拒否を確認|AIに届いた情報と審査は未確認|
|3 JSON出力|合成6例の検査は期待どおり|モデル生成は未実施|
|4 内容を保った再提出|機械的な囲み除去は一致。3回の不正出力を拒否|AI再提出時の所見維持は未確認|
|5 独立した欠陥検出|列挙で境界値12の欠陥を確認|AIによる独立検出は未実施|

有効な認証が利用可能になった場合は、正常・欠陥を別の新規文脈で各1回、欠陥側の回答に囲みを付けた形式修正を別に1回実施する。実運用で機械修正できる囲みを意図的にAIに再提出させるのは比較試験に限る。全フィールドの同一性と意味的な期待値を別々に照合。結果が不都合でも差替えない。この3件を今回の実績に含めない。
