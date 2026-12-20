"""Shared settings reference. Never inspect credentials or start a provider."""

TOPICS = {
    "api": {
        "title": "OpenAI Responses API と PM の実行先",
        "location": "PM を起動するプロセスの環境変数。以下は新しい PowerShell 7 セッションでの例。",
        "default": "XREFKIT_PM_RUNNER 未設定時は codex。OPENAI_API_KEY だけでは PM は切り替わらない。",
        "requires": "PM パッケージと xrefkit_openai_runtime.direct を含む xrefkit-openai-runtime。外部送信の範囲と料金を確認し、利用者がキーを入力する。 導入例は python -m pip install \"xrefkit-skills-project-management[api]\"。",
        "set": "$env:OPENAI_API_KEY = Read-Host 'OpenAI API key' -MaskInput\n$env:XREFKIT_PM_RUNNER = 'responses'\n同じシェルから PM を起動する。XREFKIT_PM_RUNNER=responses は PM の組み込み実行先を選ぶ。別途指定された実行コマンドには適用されない。\nBash での設定例（新しいシェル）\nread -r -s -p 'OpenAI API key: ' OPENAI_API_KEY && export OPENAI_API_KEY\nexport XREFKIT_PM_RUNNER=responses",
        "verify": "-not [string]::IsNullOrWhiteSpace($env:OPENAI_API_KEY)\n$env:XREFKIT_PM_RUNNER -eq 'responses'\n両方 True なら現在のシェルで設定済み。認証と利用枠は未確認。\nBash では [[ $OPENAI_API_KEY =~ [^[:space:]] && $XREFKIT_PM_RUNNER == responses ]] && echo OK",
        "reset": "Remove-Item Env:XREFKIT_PM_RUNNER -ErrorAction SilentlyContinue\nRemove-Item Env:OPENAI_API_KEY -ErrorAction SilentlyContinue\n同じシェルから PM を起動し直す。\nBash では unset XREFKIT_PM_RUNNER OPENAI_API_KEY",
        "caution": "API 利用には費用が発生し得る。AI はキーの入力・表示を求めず、チャット、設定ファイル、ログに残さない。環境変数は子プロセスに継承される。起動済みの別プロセスには反映されない。 PM の解析担当の選択は別設定。OpenAI Runtime の host は --provider stub が既定で、実通信には --provider openai と OPENAI_API_KEY が必要。"
    },
    "azure": {
        "title": "Azure OpenAI 用 Agent Runtime",
        "location": "別パッケージ xrefkit-agent-runtime のプロファイルと起動環境。PM の responses とは別に設定する。",
        "default": "初回試験は enableLive=false、CLI は --offline、拡張は XREFKIT_AGENT_OFFLINE=1。",
        "requires": "利用者管理のプロジェクト外の JSON に provider=azure-openai、endpoint、deployment、skills、root、ledger と費用上限などを指定。配布元の packages/xrefkit-agent-runtime/README.md の例を参照。",
        "set": "新しい PowerShell 7 で、以下のパスを手元のものに置き換える。\n$env:XREFKIT_AGENT_PROFILE = 'C:/private/profile.json'\n$env:XREFKIT_AGENT_PYTHON = 'C:/private/venv/Scripts/python.exe'\n$env:XREFKIT_AGENT_OFFLINE = '1'\n実通信の範囲と予算が承認された場合だけ、利用者が次を入力する。\n$env:AZURE_OPENAI_API_KEY = Read-Host 'Azure OpenAI API key' -MaskInput\nプロファイルの enableLive を true にし、CLI は --config でそのファイルを指定して --offline を外す。拡張は Remove-Item Env:XREFKIT_AGENT_OFFLINE を実行後に同じシェルから起動する。",
        "verify": "Test-Path -LiteralPath $env:XREFKIT_AGENT_PROFILE -PathType Leaf\n-not [string]::IsNullOrWhiteSpace($env:AZURE_OPENAI_API_KEY)\nファイルの存在とキーの有無のみ確認する。",
        "reset": "$env:XREFKIT_AGENT_OFFLINE = '1'\nRemove-Item Env:AZURE_OPENAI_API_KEY -ErrorAction SilentlyContinue\nenableLive を false に戻し、CLI は --offline を付け、拡張は再起動する。\nこの例で作成した一時変数はシェルを閉じると消える。",
        "caution": "実通信は課金対象になり得る。キーはプロファイルに書かず、AI に渡さない。OPENAI_API_KEY はこの経路の認証には使われない。"
    },
    "mcp": {
        "title": "標準 MCP の reader と admin",
        "location": "xrefkit mcp serve の起動引数 --profile。",
        "default": "reader。作業 AI には reader のみ接続する。",
        "requires": "MCP 依存パッケージと対象リポジトリ。管理用プロセスは作業 AI から分離する。",
        "set": "対象リポジトリ直下の読み取り用起動例\nxrefkit mcp serve --repo . --profile reader\n管理専用プロセスでは --profile admin を指定する。",
        "verify": "xrefkit mcp serve --help で引数を確認。接続後は get_startup_context の server_profile.name と tools/list を照合する。resolve_knowledge_identity と check_knowledge_validity は両方で利用できる。",
        "reset": "管理用接続を停止し、reader で起動し直す。保留中の操作は管理側で照合する。",
        "caution": "admin は stage_knowledge、stage_knowledge_revision、get_knowledge_operation を公開する。実行には分離済みの更新ホストと紐付いた Skill Run が必要。プロファイル選択だけで更新を許可しない。"
    },
    "runtime": {
        "title": "共通実行制御と監視",
        "location": "管理側 Python ホストの xrefkit.runtime_control。CLI の設定フラグはない。",
        "default": "明示的に接続した処理だけが対象。Control の生成だけでは監視は始まらない。",
        "requires": "保護された SQLite 台帳、実行主体別の ports、担当者、規則版、予算、期限、再試行条件を含む policy。",
        "set": "from xrefkit.runtime_control import Control\ncontrol = Control(db, policy=policy, ports=ports)\nPMBridge または DesktopBridge に接続し、独立した監視プロセスで xrefkit.runtime_control.monitor.run_monitor を動かす。",
        "verify": "control.get_overview(case_id)['health']['last_good'] の更新と policy['freshness'] 以内であることを確認。",
        "reset": "新規の実行を停止し、未確定の費用、実行結果、受付を照合して台帳をバックアップする。監視は照合終了まで維持する。",
        "caution": "未接続の Runner や直接の MCP 呼び出しは制御対象外。監視失効時は新規変更を止める。"
    },
    "discovery": {
        "title": "K01 発見の回収と証拠の保存",
        "location": "管理側の収集プロセス。Python の ports['core'] と ports['evidence']。",
        "default": "収集先が未接続なら受付は確定しない。更新の許可とは独立して動く。",
        "requires": "作業 AI が直接変更できない保存先と、許可された根拠参照から bytes を返す関数 resolve_bytes。",
        "set": "from xrefkit.knowledge_ports import DiscoveryStore\nports['evidence'] = resolve_bytes\nports['core'] = DiscoveryStore(db_path, evidence=resolve_bytes)\nControl の作成前に設定し、発行元と観測 ID を維持して observation を渡す。",
        "verify": "ports['core'].get_discovery(source, observation_id) で receipt_id と hash を照合する。",
        "reset": "収集側で新規受付を止め、未確定分は同じ ID で照合する。保存済みの証拠と受付を残す。",
        "caution": "record_discovery と get_discovery は Core 内部用。MCP の作業 AI には公開しない。受付だけでは正式な Knowledge にならない。"
    },
    "updates": {
        "title": "K02・K03 XID の追加、改訂、承認と更新の許可",
        "location": "管理側 Python ホストの Control に渡す policy と ports。環境変数や CLI オプションではない。",
        "default": "policy['updates'] の省略、False、None、文字列、数値はすべて拒否。",
        "requires": "管理 DB、鍵、通信経路と作業 AI の権限を分離する。独立監視、現行世代、承認対象、更新権限を確認し、管理側の KnowledgeUpdater を ports['updater'] に接続する。",
        "set": "分離が確認できた更新担当だけで policy['updates'] = True とする。管理ホストの server.main(..., knowledge_host=host) で reader と updater を提供する。resolve_knowledge_identity で照会し、新規は stage_knowledge、同一 XID の改訂は現行版を expected_revision に指定して stage_knowledge_revision を使う。",
        "verify": "prepare_update_gate の対象と版を照合し、Host 検証と人間承認を経て activate_local_knowledge で有効化する。get_knowledge_operation(operation_id) と reader.readback(xid) で結果を確認する。",
        "reset": "全ハンドルで policy['updates'] = False に戻し、新規変更を停止する。未確定操作は同じ operation_id で照合し、候補と受付を保持する。",
        "caution": "AI 自身の承認申告は無効。権限分離が未確認の場合は無効のままにする。reader と発見回収は継続できる。"
    },
    "omission": {
        "title": "K04 Knowledge 再利用による解析の省略",
        "location": "Python ホストの Control に渡す policy['omission'] と ports['reader']。",
        "default": "未設定または [] では省略しない。",
        "requires": "KnowledgeReader に管理側の入力目録、規則版、根拠と依存先の確認結果を提供する。Graph の変更時は影響範囲と境界が必要。",
        "set": "Graph のみを許可する例は policy['omission'] = ['Graph']。要求の knowledge.type と一致した種類の analysis 工程だけが対象。",
        "verify": "check_knowledge_validity で verdict、reuse、investigate、pins を確認する。reusable または partial で利用版の manifest が要求と一致する場合に限り、裏付けのある範囲を省略する。",
        "reset": "全ハンドルで policy['omission'] = [] に戻す。利用版を再確認し、累積予算を維持したまま必要な解析を再計画する。",
        "caution": "通信障害や根拠不足では省略しない。承認、受入、公開確認は省略対象外。"
    },
    "publication": {
        "title": "K05 公開を必須にする案件と読戻し",
        "location": "管理対象の作業要求 request['knowledge']['publication']。",
        "default": "省略または False なら公開を受入の必須条件にしない。",
        "requires": "公開が必要な案件では承認済みの版と、独立した読戻し先を用意する。Graph はサービスと各世代の観測元も必要。",
        "set": "案件の提出前に request['knowledge']['publication'] = True を指定する。更新権限は別途 xrefkit help updates で確認する。",
        "verify": "reader.readback(xid) で XID、revision、manifest、links、conditions を照合する。Graph は service_xid と graph、document、service、index の世代一致を確認。review.status が published になるまで control.check_acceptance(key) は公開条件を保留する。",
        "reset": "公開不要と決定した新規の要求では request['knowledge']['publication'] = False とする。既存案件の要件変更は PM の計画変更手続きで扱う。",
        "caution": "公開の成功や eligible は人間の最終受入を代行しない。既存案件の保留を解除する目的で要件を変更しない。"
    }
}
