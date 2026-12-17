#!/usr/bin/env bash
# MCP (/mcp) を使うためのトークンを Secret Manager に作る (作り直すと新しいトークンになる)。
# 実行後に deploy/deploy.sh を実行すると、Cloud Run が環境変数 MCP_TOKEN として読む。
# 表示されたトークンは Claude のカスタムコネクタに入れる (他人に見せない)。
# 使い方: PROJECT=<プロジェクトID> bash deploy/mcp_token.sh
set -euo pipefail
: "${PROJECT:?PROJECT=<プロジェクトID> を指定してください}"
SECRET="${MCP_SECRET:-chartmaker-mcp-token}"
SA="chartmaker-run@$PROJECT.iam.gserviceaccount.com"

gcloud services enable secretmanager.googleapis.com --project="$PROJECT"
TOKEN="$(openssl rand -hex 32)"
if gcloud secrets describe "$SECRET" --project="$PROJECT" >/dev/null 2>&1; then
  printf '%s' "$TOKEN" | gcloud secrets versions add "$SECRET" --project="$PROJECT" --data-file=-
else
  printf '%s' "$TOKEN" | gcloud secrets create "$SECRET" --project="$PROJECT" --replication-policy=automatic --data-file=-
fi
# Cloud Run のサービスアカウントには、このシークレットを読む権限だけを与える
gcloud secrets add-iam-policy-binding "$SECRET" --project="$PROJECT" \
  --member="serviceAccount:$SA" --role="roles/secretmanager.secretAccessor" >/dev/null

echo
echo "MCP のトークン (Claude のカスタムコネクタの認証に入れる):"
echo "  $TOKEN"
echo "続けて deploy/deploy.sh を実行してください。"
