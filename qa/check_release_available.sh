#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

matches=$(gh api --paginate --slurp "repos/$GH_REPO/releases?per_page=100" |
  jq --arg tag "$TAG" '[.[][] | select(.tag_name == $tag)] | length')
if [[ "$matches" != 0 ]]; then
  echo "A release or draft already uses $TAG. Follow the manual recovery instructions in docs/release-0.4.0.md." >&2
  exit 1
fi

remote=$(git ls-remote --refs "https://github.com/$GH_REPO.git" "refs/tags/$TAG")
if [[ -n "$remote" ]]; then
  echo "The upstream tag $TAG already exists. Follow the manual recovery instructions in docs/release-0.4.0.md." >&2
  exit 1
fi
