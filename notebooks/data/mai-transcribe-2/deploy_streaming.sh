#!/usr/bin/env bash
# Copy into Bash in Azure Cloud Shell or WSL after signing in with az login.
(
set -euo pipefail
subscription=__SUBSCRIPTION__
resource_group=__RESOURCE_GROUP__
account=__ACCOUNT__
capacity=__CAPACITY__
check_only=__CHECK_ONLY__
model=MAI-Transcribe-2-Streaming
sku=GlobalStandard

fail() { printf '%s\n' "$1" >&2; exit 1; }
target=(--subscription "$subscription" --resource-group "$resource_group" --name "$account")
location=$(az cognitiveservices account show "${target[@]}" --query location -o tsv)
[[ -n "$location" ]] || fail "Resource not found. Check the subscription, resource group, and account."

query="[?name=='$model' && isDefaultVersion].[version, format, not_null(deprecation.inference, 'not listed'), skus[?name=='$sku'].usageName | [0], skus[?name=='$sku'].rateLimits[0].count | [0], skus[?name=='$sku'].rateLimits[0].renewalPeriod | [0]]"
metadata=$(az cognitiveservices account list-models "${target[@]}" --query "$query" -o tsv)
[[ -n "$metadata" && "$metadata" != *$'\n'* ]] || fail "No unique default model version is available. Review the model in Foundry."
IFS=$'\t' read -r version format retirement usage rpm period <<< "$metadata"
[[ "$format" == Microsoft && -n "$usage" ]] || fail "Global Standard is not available for this model on this resource."
[[ "$rpm" =~ ^1([.]0+)?$ && "$period" =~ ^60([.]0+)?$ ]] || fail "The model capacity units have changed. Review the rate limits in Foundry before deploying."
if [[ "$retirement" != "not listed" ]]; then
    retirement_time=$(date -u -d "$retirement" +%s)
    [[ "$retirement_time" -gt "$(date -u +%s)" ]] || fail "This model version has reached its listed inference retirement date."
fi

quota=$(az cognitiveservices usage list --subscription "$subscription" --location "$location" \
    --query "[?name.value=='$usage'].[currentValue, limit, not_null(scopeType, 'Not reported')]" -o tsv)
[[ -n "$quota" && "$quota" != *$'\n'* ]] || fail "No unique quota entry was returned. Check quota and permissions in Foundry."
IFS=$'\t' read -r used limit scope <<< "$quota"
[[ "$used" =~ ^[0-9]+([.]0+)?$ && "$limit" =~ ^[0-9]+([.]0+)?$ ]] || fail "Quota values could not be interpreted. Review quota in Foundry."
used=$((10#${used%%.*}))
limit=$((10#${limit%%.*}))
available=$((limit - used))
printf 'Resource: %s (%s)\nModel: %s / %s\nDeployment type: %s\n' "$account" "$location" "$model" "$version" "$sku"
printf 'Quota scope: %s | Used: %s | Limit: %s | Available: %s RPM\n' "$scope" "$used" "$limit" "$available"
printf 'Requested: %s RPM\nListed inference retirement: %s\n' "$capacity" "$retirement"
[[ "$capacity" -le "$available" ]] || fail "Insufficient unallocated quota. Reduce RPM or request more quota in Foundry."
printf '%s\n' "Quota is not a guarantee of service capacity. Azure can still reject a deployment."
if [[ "$check_only" == 1 ]]; then
    printf '%s\n' "Check complete. No Azure resources were changed."
    exit 0
fi

existing=$(az cognitiveservices account deployment list "${target[@]}" \
    --query "[?name=='$model'].name" -o tsv)
[[ -z "$existing" ]] || fail "A deployment with this name already exists. Nothing was changed; use its endpoint or review it in Foundry."
printf '%s\n' "This creates a preview model deployment. Usage can incur charges."
printf '%s\n' "Global Standard can process data outside your resource's Azure geography."
read -r -p "Type DEPLOY to create $model on $account, or press Enter to cancel: " confirmation
[[ "$confirmation" == DEPLOY ]] || { printf '%s\n' "Cancelled. No Azure resources were changed."; exit 0; }
az cognitiveservices account deployment create "${target[@]}" \
    --deployment-name "$model" \
    --model-name "$model" --model-format "$format" --model-version "$version" \
    --sku-name "$sku" --sku-capacity "$capacity"
printf '%s\n' "Deployment command completed. Copy the resource endpoint below into Settings; leave Deployment name empty."
az cognitiveservices account show "${target[@]}" --query 'properties.endpoints."AI Foundry API"' -o tsv
)
