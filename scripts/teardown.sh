#!/bin/bash
# Tears down all Azure resources for this environment.
# Purges soft-deleted Key Vault, Cognitive Services, and APIM — Cognitive
# Services and APIM purges are limited to resources recorded from THIS
# environment's resource group below, because the subscription is shared and
# a purge cannot be undone — deletes the bot's Entra ID App Registration +
# Service Principal, and deletes the Fabric workspace: all
# tenant-level/Fabric-service objects that live outside the Azure resource
# group `azd down` deletes, so they survive it untouched.
set -e

# Safe azd env accessors — see lib-env.sh for why the obvious
# `|| echo default` pattern breaks with azd 1.30's stdout error text.
source "$(dirname "${BASH_SOURCE[0]}")/lib-env.sh"

echo "=== Teardown: Public Health RFP POC ==="
echo ""

# Confirm before destroying
read -r -p "This will DELETE all Azure resources. Type 'yes' to continue: " confirm
if [ "$confirm" != "yes" ] && [ "$confirm" != "y" ]; then
  echo "Aborted."
  exit 0
fi

# Resolve environment values before tearing down
RESOURCE_GROUP=$(get_env AZURE_RESOURCE_GROUP)
AZURE_LOCATION=$(get_env AZURE_LOCATION eastus)
ENV_NAME=$(get_env AZURE_ENV_NAME)
BOT_APP_ID=$(get_env BOT_APP_ID)
FABRIC_WORKSPACE_ID=$(get_env FABRIC_WORKSPACE_ID)

# Record the names of this environment's purge-able resources NOW, while the
# resource group still exists. Steps [2/6] and [3/6] may only purge
# soft-deleted resources whose names appear in these lists: the subscription
# is shared, and a purge cannot be undone.
# Record ONLY when the resource group is known and actually exists —
# `az cognitiveservices account list -g ""` lists the WHOLE SUBSCRIPTION,
# which would scope purges to other teams' resources. If the names cannot be
# resolved, the purge steps skip everything and say so.
OUR_COG_SERVICES=""
OUR_APIM_NAMES=""
if [ -n "$RESOURCE_GROUP" ] && az group exists --name "$RESOURCE_GROUP" 2>/dev/null | grep -qix "true"; then
  OUR_COG_SERVICES=$(az cognitiveservices account list -g "$RESOURCE_GROUP" \
    --query "[].name" -o tsv 2>/dev/null || echo "")
  OUR_APIM_NAMES=$(az apim list -g "$RESOURCE_GROUP" \
    --query "[].name" -o tsv 2>/dev/null || echo "")
fi
if [ -n "$OUR_COG_SERVICES" ]; then
  echo "      Recorded Cognitive Services for purge scoping: $(echo "$OUR_COG_SERVICES" | tr '\n' ' ')"
fi
if [ -n "$OUR_APIM_NAMES" ]; then
  echo "      Recorded APIM instances for purge scoping: $(echo "$OUR_APIM_NAMES" | tr '\n' ' ')"
fi

echo ""
echo "[1/6] Running azd down (deletes resource group + all resources)..."
# --force skips interactive confirmation, --purge purges soft-deleted KV and Cognitive Services
azd down --force --purge

# `azd down` clears AZURE_LOCATION from azd env even though it's a required
# INPUT parameter, not a derived resource output (unlike AZURE_RESOURCE_GROUP,
# search/storage endpoints, etc. — those are correctly cleared since the
# resources are gone). Left unset, the next `azd up` hard-fails non-interactively
# with "prompt required" instead of reusing the region we just tore down from.
# Restore it from the value captured above so re-provisioning never needs a
# manual `azd env set AZURE_LOCATION` step.
azd env set AZURE_LOCATION "$AZURE_LOCATION"
echo "      ✓ AZURE_LOCATION restored: $AZURE_LOCATION (next 'azd up' can run unattended)"

echo ""
echo "[2/6] Purging remaining soft-deleted Cognitive Services accounts from this environment..."
# azd --purge covers Key Vault; Cognitive Services soft-delete needs a separate
# purge. Only accounts recorded from this environment's resource group before
# azd down are purged — the subscription is shared and a purge cannot be
# undone, so any soft-deleted account we did not record here is skipped.
if [ -n "$OUR_COG_SERVICES" ]; then
  DELETED=$(az cognitiveservices account list-deleted \
    --query "[?location=='${AZURE_LOCATION}'].name" -o tsv 2>/dev/null || echo "")
  if [ -n "$DELETED" ]; then
    while IFS= read -r acct; do
      [ -z "$acct" ] && continue
      if grep -qxF -- "$acct" <<< "$OUR_COG_SERVICES"; then
        echo "      Purging deleted Cognitive Services: $acct"
        az cognitiveservices account purge \
          --name "$acct" \
          --location "$AZURE_LOCATION" \
          --resource-group "$RESOURCE_GROUP" 2>/dev/null || true
      else
        echo "      Skipping (not recorded from this environment): $acct"
      fi
    done <<< "$DELETED"
  else
    echo "      No soft-deleted Cognitive Services found."
  fi
else
  echo "      Resource-group account names unknown — purging nothing (shared subscription)."
fi

echo ""
echo "[3/6] Purging remaining soft-deleted API Management instances from this environment..."
# API Management soft-deletes on removal too; azd --purge doesn't cover it.
# Same scoping rule as step [2/6]: only instances recorded from this
# environment's resource group before azd down.
# Name/location come straight from the deleted-service list to avoid region
# string-format mismatches (e.g. 'eastus' vs 'East US').
if [ -n "$OUR_APIM_NAMES" ]; then
  DELETED_APIM=$(az apim deletedservice list --query "[].[name,location]" -o tsv 2>/dev/null || echo "")
  if [ -n "$DELETED_APIM" ]; then
    while IFS=$'\t' read -r svc_name svc_location; do
      [ -z "$svc_name" ] && continue
      if grep -qxF -- "$svc_name" <<< "$OUR_APIM_NAMES"; then
        echo "      Purging deleted APIM: $svc_name ($svc_location)"
        az apim deletedservice purge --service-name "$svc_name" --location "$svc_location" 2>/dev/null || true
      else
        echo "      Skipping (not recorded from this environment): $svc_name ($svc_location)"
      fi
    done <<< "$DELETED_APIM"
  else
    echo "      No soft-deleted APIM instances found."
  fi
else
  echo "      Resource-group APIM names unknown — purging nothing (shared subscription)."
fi

echo ""
echo "[4/6] Deleting bot Entra ID App Registration + Service Principal..."
# azd down only removes the resource group — the bot's Entra ID App
# Registration and Service Principal are tenant-level objects outside any RG,
# so they survive azd down untouched. Left behind, the next install.sh run
# reuses this same App ID (BOT_APP_ID persists in azd env) against a stale
# identity — if it's ever manually deleted out-of-band this becomes exactly
# the orphaned-App-Registration bug documented in lib-bot-identity.sh's
# header (bot installs but silently receives zero messages, invisible to our
# own telemetry). Deleting it now guarantees the next provision starts from
# a genuinely clean identity.
if [ -n "$BOT_APP_ID" ]; then
  if az ad app show --id "$BOT_APP_ID" &>/dev/null; then
    echo "      Deleting App Registration $BOT_APP_ID (soft-deleted in Entra ID for 30 days, recoverable)..."
    if az ad app delete --id "$BOT_APP_ID" 2>/dev/null; then
      echo "      ✓ App Registration + Service Principal deleted"
    else
      echo "      ✗ Failed to delete App Registration $BOT_APP_ID — check permissions and remove manually if needed"
    fi
  else
    echo "      App Registration $BOT_APP_ID already gone."
  fi
else
  echo "      No BOT_APP_ID in azd env — nothing to delete."
fi

echo ""
echo "[5/6] Deleting Fabric workspace..."
# The Fabric workspace (and everything in it — lakehouse, connections, the
# SharePoint ingestion Copy Job) lives in the Fabric service plane, not as an
# ARM resource inside the resource group — confirmed all session by using
# api.fabric.microsoft.com, never management.azure.com, for any of it. azd
# down's resource-group deletion never touches it; left behind, the next
# fabric/setup.py run would either fail on a duplicate workspace name or
# silently operate against stale leftover state.
if [ -n "$FABRIC_WORKSPACE_ID" ]; then
  FABRIC_TOKEN=$(az account get-access-token --resource "https://api.fabric.microsoft.com" --query accessToken -o tsv 2>/dev/null || echo "")
  if [ -n "$FABRIC_TOKEN" ]; then
    HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -X DELETE \
      -H "Authorization: Bearer $FABRIC_TOKEN" \
      "https://api.fabric.microsoft.com/v1/workspaces/${FABRIC_WORKSPACE_ID}" 2>/dev/null || echo "000")
    if [ "$HTTP_CODE" = "200" ] || [ "$HTTP_CODE" = "404" ]; then
      echo "      ✓ Fabric workspace $FABRIC_WORKSPACE_ID deleted (or already gone)"
    else
      echo "      ✗ Failed to delete Fabric workspace $FABRIC_WORKSPACE_ID (HTTP $HTTP_CODE) — remove manually via app.fabric.microsoft.com if needed"
    fi
  else
    echo "      ✗ Could not acquire a Fabric API token — remove workspace $FABRIC_WORKSPACE_ID manually via app.fabric.microsoft.com"
  fi
else
  echo "      No FABRIC_WORKSPACE_ID in azd env — nothing to delete."
fi

echo ""
echo "[6/6] Clearing local AZD environment state..."
if [ -d ".azure" ]; then
  echo ""
  echo "  WARNING: .azure/ holds saved secrets (BOT_APP_SECRET, SHAREPOINT_SITE_ID, etc.)."
  echo "  Note: BOT_APP_SECRET is stale either way now that step [4/5] deleted the App"
  echo "  Registration it belongs to — install.sh will need a fresh one regardless."
  echo "  Keeping .azure/ still preserves SHAREPOINT_SITE_ID and other non-bot values."
  echo "  Answer 'no' unless you are fully resetting for a different tenant/org."
  echo ""
  read -r -p "Delete entire .azure/ directory? (yes/no) [no]: " del_local
  if [ "$del_local" = "yes" ]; then
    rm -rf ".azure"
    echo "      Removed .azure/"
    echo "      NOTE: You will need to re-enter BOT_APP_SECRET during the next install."
  else
    echo "      Kept .azure/ — secrets preserved for next install."
  fi
fi

echo ""
echo "=== Teardown complete ==="
echo ""
echo "To redeploy from scratch:"
echo "  azd env new <env-name>"
echo "  azd env set AZURE_LOCATION eastus"
echo "  azd env set APIM_PUBLISHER_EMAIL your@email.com"
echo "  azd env set OWNER_EMAIL your@email.com"
echo "  azd up"
