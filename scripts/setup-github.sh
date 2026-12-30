#!/usr/bin/env bash
# One-time settings of the GitHub repository. Needs gh, logged in as its owner.
#
#   scripts/setup-github.sh OWNER/REPOSITORY
set -euo pipefail
repo="${1:?usage: scripts/setup-github.sh OWNER/REPOSITORY}"

# The signing key is only given to jobs of main, once the owner approves them.
owner_id="$(gh api user --jq .id)"
gh api --silent --method PUT "repos/$repo/environments/signing" --input - <<JSON
{
  "reviewers": [{"type": "User", "id": $owner_id}],
  "deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}
}
JSON
if ! gh api "repos/$repo/environments/signing/deployment-branch-policies" \
  --jq '.branch_policies[].name' | grep --quiet --line-regexp main; then
  gh api --silent --method POST "repos/$repo/environments/signing/deployment-branch-policies" \
    -f name=main
fi

# Workflows read by default; "Follow woob" may open pull requests.
gh api --silent --method PUT "repos/$repo/actions/permissions/workflow" \
  -f default_workflow_permissions=read -F can_approve_pull_request_reviews=true

# GitHub Pages, published by the workflow.
gh api --silent "repos/$repo/pages" 2>/dev/null ||
  gh api --silent --method POST "repos/$repo/pages" -f build_type=workflow

# main cannot be deleted or rewritten.
if ! gh api "repos/$repo/rulesets" --jq '.[].name' | grep --quiet --line-regexp "Main branch"; then
  gh api --silent --method POST "repos/$repo/rulesets" --input - <<'JSON'
{
  "name": "Main branch",
  "target": "branch",
  "enforcement": "active",
  "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
  "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}]
}
JSON
fi
echo "Done. Next: scripts/new-signing-key.sh"
