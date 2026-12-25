#!/usr/bin/env bash
# Write the hash of each of our images' source into Git, so it names the exact image.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
for entry in "${OWN_IMAGES[@]}"; do
  IFS=: read -r name dir kustomization <<<"$entry"
  sed -i "/name: $name\$/{n;s/newTag: .*/newTag: $(source_tag "$dir")/}" "$ROOT/$kustomization/kustomization.yaml"
  info "$kustomization uses $name:$(deployed_tag "$name" "$kustomization")"
done
