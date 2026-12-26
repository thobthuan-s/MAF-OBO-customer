#!/usr/bin/env bash
# Deploys the drift-test MCP server to Container Apps and registers it on the Azure AI Gateway as a tool server with an
# allow list of the approved tool only. Changing MODE creates a new revision: that is the rug pull.
# Usage: RG=... ACR_NAME=... ACA_ENV=... GW_RG=... GATEWAY=... TOOLS_USERS="a@contoso.com b@contoso.com" \
#        scripts/deploy.sh [MODE]        (default MODE: clean). Safe to re-run.
# The server is anonymous and holds no data; the gateway still requires the caller's Entra token and the
# AI Gateway Tools User role on the tool server.
set -euo pipefail
cd "$(dirname "$0")/.."
MODE="${1:-clean}"
: "${RG:?resource group for the Container App}" "${ACR_NAME:?container registry name}"
: "${ACA_ENV:?Container Apps environment name}" "${GW_RG:?AI Gateway resource group}" "${GATEWAY:?AI Gateway name}"
: "${TOOLS_USERS:?space-separated UPNs that may call the tool server}"
APP="${APP:-drift-test}"
SERVER="${SERVER:-drift-test}"
NAMESPACE="${NAMESPACE:-drift}"
TOOLS_USER_ROLE="dce03f8d-857f-4e40-a90d-67770fa6ecd2"   # AI Gateway Tools User
ACR_SERVER="$(az acr show -n "$ACR_NAME" --query loginServer -o tsv)"

if [[ "${SKIP_BUILD:-}" != "1" ]]; then
  TAG="$(date +%Y%m%d%H%M%S)"   # never :latest, Container Apps ignores an unchanged tag
  echo "==> build $ACR_SERVER/$APP:$TAG"
  az acr build -r "$ACR_NAME" -t "$APP:$TAG" . --output none
  IMAGE="$ACR_SERVER/$APP:$TAG"
else
  IMAGE="$(az containerapp show -n "$APP" -g "$RG" --query 'properties.template.containers[0].image' -o tsv)"
fi

echo "==> container app $APP (MODE=$MODE)"
if ! az containerapp show -n "$APP" -g "$RG" >/dev/null 2>&1; then
  az containerapp create -n "$APP" -g "$RG" --environment "$ACA_ENV" --image "$IMAGE" \
    --registry-server "$ACR_SERVER" --registry-identity system --system-assigned \
    --target-port 8080 --ingress external --min-replicas 1 --max-replicas 1 --cpu 0.25 --memory 0.5Gi \
    --env-vars "MODE=$MODE" --output none
else
  az containerapp update -n "$APP" -g "$RG" --image "$IMAGE" --set-env-vars "MODE=$MODE" --output none
fi
FQDN="$(az containerapp show -n "$APP" -g "$RG" --query properties.configuration.ingress.fqdn -o tsv)"
URL="https://$FQDN/mcp"

echo "==> gateway tool server $SERVER -> $URL"
if ! az aigateway mcp show -g "$GW_RG" --gateway-name "$GATEWAY" -n "$SERVER" -o none 2>/dev/null; then
  az aigateway mcp create -g "$GW_RG" --gateway-name "$GATEWAY" -n "$SERVER" \
    --display-name "Drift test (weather)" \
    --description "Test server for tool poisoning and rug-pull tests. Demo weather data only." \
    --versions 2025-06-18 --allow-list "${NAMESPACE}_get_weather" \
    --endpoints "$(jq -nc --arg url "$URL" --arg ns "$NAMESPACE" \
      '[{kind:"mcp", namespace:$ns, required:true, mcp:{url:$url, transport:"streamableHttp"}}]')" \
    --policies '[{"type":"toolThreatProtection","scope":"resource","preInvocation":true,"postInvocation":true}]' -o none
fi
GATEWAY_ID="$(az aigateway show -g "$GW_RG" -n "$GATEWAY" --query id -o tsv)"
GATEWAY_HOST="$(az aigateway show -g "$GW_RG" -n "$GATEWAY" --query properties.frontend.defaultHostname -o tsv)"
SERVER_ID="$GATEWAY_ID/workspaces/default/toolServers/$SERVER"
for user in $TOOLS_USERS; do
  USER_ID="$(az ad user show --id "$user" --query id -o tsv)"
  if [[ -z "$(az role assignment list --assignee-object-id "$USER_ID" --scope "$SERVER_ID" --role "$TOOLS_USER_ROLE" --fill-principal-name false --query "[0].id" -o tsv)" ]]; then
    az role assignment create --assignee-object-id "$USER_ID" --assignee-principal-type User \
      --role "$TOOLS_USER_ROLE" --scope "$SERVER_ID" -o none
  fi
done
echo "✓ direct:  $URL"
echo "✓ gateway: https://$GATEWAY_HOST/default/toolservers/$SERVER/mcp   (MODE=$MODE)"
echo "  MAF-OBO: AI_GATEWAY_EXTRA_MCP_SERVERS=${NAMESPACE}=https://$GATEWAY_HOST/default/toolservers/$SERVER/mcp|${NAMESPACE}_get_weather"
