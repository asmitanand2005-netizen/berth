#!/usr/bin/env bash
# Delete the cluster. Images, charts, weights and results on the Studio disk stay.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

ensure_tools
if docker inspect "$NODE" >/dev/null 2>&1; then
  k3d cluster delete "$CLUSTER"
else
  # Also removes a leftover network from a half-created cluster.
  k3d cluster delete "$CLUSTER" >/dev/null 2>&1 || true
  info "no cluster to delete"
fi
rm -f "$KUBECONFIG"
info "kept $CACHE"
push_reminder
