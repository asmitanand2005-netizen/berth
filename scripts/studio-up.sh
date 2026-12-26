#!/usr/bin/env bash
# Create or repair the Berth cluster for the current machine. Safe to run again.
# UNTIL=cluster or UNTIL=images stops after that part, to split a long first run on the T4:
# importing the vLLM image alone took 6 minutes on the CPU machine.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

machine="$(detect_machine)" || die "cannot tell which overlay to use"
overlay="$machine"
gpus=""
if [[ "$machine" == gpu ]]; then
  gpus=all
  # The known-good image deploys its own device plugin.
  [[ "${K3S_GPU_VARIANT:-current}" == known-good ]] && overlay=local
fi
log "Machine: $machine, overlay: $overlay"

log "Git"
revision="$(pushed_revision)" || exit 1
branch="$(git -C "$ROOT" branch --show-current)"
info "Argo CD will follow $branch, now at ${revision:0:7}"

log "Tools"
ensure_tools
info "k3d $K3D_VERSION, kubectl $KUBECTL_VERSION, Helm $HELM_VERSION"

log "Models and our own images"
ensure_models
ensure_own_images

log "Node image"
ensure_node_image "$machine"

log "Cluster"
ensure_cluster "$gpus"
if [[ "${UNTIL:-}" == cluster ]]; then exit 0; fi

log "Images"
refs=()
if [[ -f "$(system_list)" ]]; then mapfile -t refs <"$(system_list)"; fi
for entry in "${PLATFORM[@]}"; do ensure_chart "${entry%%:*}"; done
mapfile -t -O "${#refs[@]}" refs < <(
  for entry in "${PLATFORM[@]}"; do render_chart "${entry%%:*}" "${entry##*:}"; done | manifest_images
  kubectl kustomize "$ROOT/deploy/overlays/$overlay" | manifest_images
  if [[ "$machine" == gpu ]]; then manifest_images <"$ROOT/deploy/smoke/nvidia-smi.yaml"; fi
)
import_images "${refs[@]}"
info "${#refs[@]} images present"
if [[ "${UNTIL:-}" == images ]]; then exit 0; fi

log "Argo CD"
ensure_release argocd argocd
ensure_grafana_secret

if [[ "$machine" == gpu ]]; then
  log "GPU"
  ensure_gpu || { diagnose; die "the GPU smoke test failed"; }
fi

log "Everything else, from Git"
ensure_gpu_at_zero "$overlay" || die "could not create the GPU Deployment"
render_root "$branch" "$overlay" | kubectl apply --filename -
clear_gpu_pause
wait_synced "$revision" || { diagnose; die "Argo CD did not reach $revision"; }

log "Readiness"
wait_ready || { diagnose; die "the cluster did not become ready"; }
record_system_images
info "all workloads are ready"

printf '\nCluster is healthy. The router is at http://127.0.0.1:8080/v1\nTo use kubectl from your shell:\n'
echo "  export KUBECONFIG=$KUBECONFIG PATH=$CACHE/bin:\$PATH"
push_reminder
