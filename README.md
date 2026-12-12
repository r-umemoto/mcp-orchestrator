# MCP Orchestrator

ローカルLLM（Open WebUI + Ollama / vLLM）をオーケストレータとして動かし、PRレビューやコード調査・実装などの重たいタスクを **Antigravity (Agy) のクリーンな独立セッション** に非同期・並列で委譲するためのポータブル構成です。

## アーキテクチャ

```text
[あなた]
   │ チャット（「PR #42 をレビューしておいて」）
   ▼
[Open WebUI] (チャットUI 兼 MCPクライアント)
   ├──▶ [Ollama / vLLM] (ローカルLLM: 会話とタスク振り分け)
   └──▶ [MCP Orchestrator] (Streamable HTTP / Bearer認証)
            └──▶ [Antigravity Python SDK] (独立セッションを非同期・並列実行)
```

## 提供する MCP ツール

| ツール名 | 役割 |
| :--- | :--- |
| `list_workspaces` | マウントされているプロジェクト一覧を取得 |
| `start_task` | Agy の独立セッションを非同期で起動し、`task_id` を即座に返す |
| `list_tasks` | 実行中・完了済みタスクの一覧を取得（ローカルLLMがIDを忘れても復旧可能） |
| `get_task_result` | 指定タスクの結果要約・エラーを取得 |
| `cancel_task` | 実行中タスクをキャンセル |

## クイックスタート（個人PC / WSL: Ollama プロファイル）

1. `.env` を作成し、ランダムなシークレットを設定します:
   ```bash
   cp .env.example .env
   # MCP_AUTH_TOKEN と WEBUI_SECRET_KEY を `openssl rand -hex 32` で生成して設定
   # GEMINI_API_KEY 等も必要に応じて設定
   ```

2. Ollama + Open WebUI + MCPサーバーをまとめて起動します:
   ```bash
   # CPU / 汎用環境:
   docker compose --profile ollama up -d --build

   # NVIDIA GPU を有効化する場合（NVIDIA Container Toolkit 導入済み環境）:
   docker compose -f compose.yaml -f compose.gpu.yaml --profile ollama up -d --build

   # 追加でログイン済みの Antigravity CLI (`agy`) のアカウント枠を使う場合（GEMINI_API_KEY 不要）:
   docker compose -f compose.yaml -f compose.gpu.yaml -f compose.agy-cli.yaml --profile ollama up -d --build
   ```

3. モデルの自動取得＆オーケストレータ専用モデルの自動生成:
   `.env` の `OLLAMA_AUTO_PULL_MODELS`（デフォルト: `gemma4:12b`）を取得したあと、`prompts/Modelfile`（日本語オーケストレータ用システムプロンプト込み）から **`orchestrator:latest`** が自動生成されます。Open WebUI のモデル選択で `orchestrator:latest` を選ぶだけで使えます。進捗確認:
   ```bash
   docker compose logs -f ollama-init
   ```

4. ブラウザで `http://localhost:3000`（Open WebUI）を開きます:
   - `MCP Orchestrator` は `compose.yaml` の `TOOL_SERVER_CONNECTIONS` により自動登録済みです（管理画面の **コネクタ / 統合** から確認できます）。
   - チャット画面でモデルに **`orchestrator:latest`** を選び、入力欄の「＋」/ ツールメニューから **MCP Orchestrator** を ON にして使い始めてください。
5. （任意）並列タスク完了のリアルタイム通知を受け取る:
   - ブラウザで `http://localhost:8090/mcp-tasks`（セルフホスト `ntfy`）を開き、通知を許可しておくと、裏で走る全並列タスクのいずれかが完了／失敗した瞬間にデスクトップ通知が届きます。
   - 企業導入時など Slack / Discord に飛ばしたい場合は、`.env` の `MCP_NOTIFY_URL` と `MCP_NOTIFY_FORMAT=json` を設定するだけで切り替えられます。

## クラウド軽量モデル（Gemini Flash 等）をオーケストレータとして併用・切替する

ローカル 12B モデルより高い指示理解力が欲しい場合、Open WebUI のモデル選択に **Google Gemini API（OpenAI互換エンドポイント）** を並べて切り替えられます。

- **Ollama + Gemini 併用**: `.env` にセミコロン区切りで設定して `--profile ollama` で起動:
  ```env
  LLM_API_BASE_URLS=http://ollama:11434/v1;https://generativelanguage.googleapis.com/v1beta/openai
  LLM_API_KEYS=not-needed;<YOUR_GEMINI_API_KEY>
  ```
- **クラウドのみ（Ollama なし・GPU 不要）**: `.env` を Gemini のみにして `--profile cloud` で起動:
  ```bash
  docker compose --profile cloud up -d
  ```

## 仕事・LAN専用サーバーへの展開（vLLM プロファイル）

1. `.env` を編集:
   - `LLM_API_BASE_URL=http://vllm:8000/v1`
   - `VLLM_MODEL=mistralai/Mistral-Small-24B-Instruct-2501`（利用したいモデル）
   - `VLLM_TOOL_PARSER=mistral`（モデルに合わせたパーサー）
   - LAN公開する場合は `WEBUI_BIND_ADDR=0.0.0.0`（および必要に応じて `MCP_BIND_ADDR=0.0.0.0`）
   - 初回ユーザー作成後、`WEBUI_ENABLE_SIGNUP=false` に戻す
2. vLLM プロファイルで起動:
   ```bash
   docker compose -f compose.yaml -f compose.gpu.yaml --profile vllm up -d --build
   ```
3. **TLS について**: 複数人が利用する社内LANで公開する場合は、Open WebUI / MCPサーバーの前段に Caddy・Nginx・Tailscale 等を置いて TLS 1.2+ で終端してください。

## NVIDIA GPU セットアップ（Linux / WSL2）

`compose.gpu.yaml` を使ってコンテナから NVIDIA GPU を利用するには、ホスト側に **NVIDIA Container Toolkit** が必要です（Ubuntu / Debian 系）。

```bash
# 1. NVIDIA 公式リポジトリと GPG キーを追加
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
  sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
  sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list

# 2. インストール
sudo apt-get update
sudo apt-get install -y nvidia-container-toolkit

# 3. Docker に GPU ランタイムを登録して再起動
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker || sudo service docker restart
```

起動後、コンテナ内から GPU が見えているか確認できます:

```bash
docker compose -f compose.yaml -f compose.gpu.yaml --profile ollama up -d
docker compose exec ollama nvidia-smi
```

## ローカルテスト（Docker不要・オフライン）

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest -v
```
