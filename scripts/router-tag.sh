#!/usr/bin/env bash
# Write the hash of the router source into deploy/base, so Git names the exact image.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
sed -i "/name: berth-router/{n;s/newTag: .*/newTag: $(router_tag)/}" "$ROOT/deploy/base/kustomization.yaml"
info "deploy/base uses berth-router:$(deployed_router_tag)"
