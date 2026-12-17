#!/bin/bash
# Wire up the Bot Service endpoint after container apps are deployed.
# AZD runs this after 'azd deploy' — at that point the API container app FQDN is known.
set -e

echo "=== Post-deploy: updating Bot Service endpoint ==="

source "$(dirname "${BASH_SOURCE[0]}")/lib-bot-identity.sh"
# Safe azd env accessors — see lib-env.sh for why the obvious
# `|| echo default` pattern breaks with azd 1.30's stdout error text.
source "$(dirname "${BASH_SOURCE[0]}")/lib-env.sh"

RESOURCE_GROUP=$(get_env AZURE_RESOURCE_GROUP)
BOT_NAME=$(get_env AZURE_BOT_NAME)
CLIENT_ID=$(get_env AZURE_CLIENT_ID)

if [ -z "$RESOURCE_GROUP" ] || [ -z "$BOT_NAME" ]; then
  echo "  ⚠ AZURE_RESOURCE_GROUP or AZURE_BOT_NAME not set — skipping bot endpoint update"
  exit 0
fi

# Resolve the API container app FQDN — AZD tags it with azd-service-name=api
API_FQDN=$(az containerapp list \
  --resource-group "$RESOURCE_GROUP" \
  --query "[?tags.\"azd-service-name\"=='api'].properties.configuration.ingress.fqdn | [0]" \
  -o tsv 2>/dev/null || echo "")

if [ -z "$API_FQDN" ]; then
  echo "  ⚠ Could not resolve API container app FQDN — skipping bot endpoint update"
  exit 0
fi

MESSAGING_ENDPOINT="https://${API_FQDN}/api/messages"
echo "  API endpoint: ${MESSAGING_ENDPOINT}"

# Update the Bot Service messaging endpoint
az bot update \
  --resource-group "$RESOURCE_GROUP" \
  --name "$BOT_NAME" \
  --endpoint "$MESSAGING_ENDPOINT" \
  --output none
echo "  ✓ Bot Service endpoint updated"

# Bicep @secure() params don't propagate from AZD env — set MICROSOFT_APP_PASSWORD directly.
# PUBLIC_API_URL is set here for the same reason as BOT_MESSAGING_ENDPOINT above: the FQDN
# isn't known until after this deploy, and it changes on every fresh re-provision (new
# resource-name token) — bot.py uses it to build the "Open Draft Preview" card button's URL,
# which must be externally reachable (unlike API_URL, the container's own internal localhost
# address used for bot.py -> main.py calls within the same container).
API_APP_NAME=$(az containerapp list \
  --resource-group "$RESOURCE_GROUP" \
  --query "[?tags.\"azd-service-name\"=='api'].name | [0]" \
  -o tsv 2>/dev/null || echo "")
BOT_APP_SECRET=$(get_env BOT_APP_SECRET)
if [ -n "$API_APP_NAME" ]; then
  ENV_VARS=("PUBLIC_API_URL=https://$API_FQDN")
  ENV_VAR_NAMES=("PUBLIC_API_URL")
  if [ -n "$BOT_APP_SECRET" ]; then
    ENV_VARS+=("MICROSOFT_APP_PASSWORD=$BOT_APP_SECRET")
    ENV_VAR_NAMES+=("MICROSOFT_APP_PASSWORD")
  fi
  az containerapp update \
    --name "$API_APP_NAME" \
    --resource-group "$RESOURCE_GROUP" \
    --set-env-vars "${ENV_VARS[@]}" \
    --output none 2>/dev/null && echo "  ✓ Container env vars updated (${ENV_VAR_NAMES[*]})"
fi

# Persist the messaging endpoint for reference
azd env set BOT_MESSAGING_ENDPOINT "$MESSAGING_ENDPOINT"

echo ""
echo "=== Verifying bot identity end to end ==="
BOT_APP_ID_CHECK=$(get_env BOT_APP_ID)
if [ -n "$BOT_APP_ID_CHECK" ]; then
  if bot_identity_ensure "$BOT_APP_ID_CHECK"; then
    echo "  Sending a live test message via Direct Line (bypasses Teams entirely)..."
    if bot_identity_roundtrip_test "$RESOURCE_GROUP" "$BOT_NAME"; then
      echo "  ✓ Bot responded to a live test message — identity chain confirmed working."
    else
      echo "  ✗✗ Bot did NOT respond to a live test message."
      echo "     Teams will not work either — this is the same delivery path."
      echo "     Check container logs: az containerapp logs show -n $API_APP_NAME -g $RESOURCE_GROUP --tail 100"
    fi
  else
    echo "  ✗✗ Bot identity is broken — see errors above. Teams will not receive messages."
    echo "     Fix with: bash scripts/install.sh --from 2"
  fi
else
  echo "  · BOT_APP_ID not set — skipping identity check"
fi

echo ""
echo "=== Post-deploy complete ==="
echo "  Bot Service: ${BOT_NAME}"
echo "  Messaging endpoint: ${MESSAGING_ENDPOINT}"
