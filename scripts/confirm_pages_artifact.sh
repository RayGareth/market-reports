#!/usr/bin/env bash
set -euo pipefail
response=$(mktemp)
trap 'rm -f "$response"' EXIT
endpoint="$GITHUB_API_URL/repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/artifacts?name=$ARTIFACT_NAME"
for attempt in 1 2 3 4; do
  if status=$(curl --silent --show-error --connect-timeout 3 --max-time 5 \
    --header "Authorization: Bearer $GH_TOKEN" \
    --header "Accept: application/vnd.github+json" \
    --output "$response" --write-out '%{http_code}' "$endpoint"); then
    if [[ "$status" == 200 ]]; then
      if artifact_id=$(jq -er --arg name "$ARTIFACT_NAME" '[.artifacts[] | select(.name == $name and .expired == false)] | select(length == 1) | .[0].id' "$response"); then
        echo "Run $GITHUB_RUN_ID artifact $artifact_id confirmed (attempt $attempt)."
        exit 0
      fi
      detail=$(jq -c '{total_count, artifacts: [.artifacts[]? | {id, name, expired}]}' "$response" 2>/dev/null || head -c 400 "$response")
    else
      detail=$(jq -r '.message // empty' "$response" 2>/dev/null || head -c 400 "$response")
    fi
    echo "Artifact lookup $attempt/4: HTTP $status $detail"
  else
    echo "Artifact lookup $attempt/4: request failed (curl exit $?)."
  fi
  if (( attempt < 4 )); then sleep "$((attempt * 3))"; fi
done
echo "::error::Run $GITHUB_RUN_ID could not confirm one active $ARTIFACT_NAME artifact after 4 attempts. See the lookup responses above."
exit 1
