#!/usr/bin/env bash
# Unit tests for scripts/lib.sh, then ShellCheck. Uses Docker only for ShellCheck.
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export BERTH_CACHE="$tmp/cache"
mkdir -p "$BERTH_CACHE/images" "$tmp/bin"
# shellcheck source=../scripts/lib.sh
source "$here/../scripts/lib.sh"

pass=0 fail=0
check() { # NAME EXPECTED ACTUAL
  if [[ "$2" == "$3" ]]; then
    pass=$((pass + 1)); echo "ok    $1"
  else
    fail=$((fail + 1)); printf 'FAIL  %s\n  expected: %s\n  actual:   %s\n' "$1" "$2" "$3"
  fi
}

# detect_machine, with a PATH that holds only a fake nvidia-smi and basic tools
for tool in bash grep cat; do ln -s "$(command -v "$tool")" "$tmp/bin/$tool"; done
fake_smi() { printf '#!%s\n%s\n' "$(command -v bash)" "$1" >"$tmp/bin/nvidia-smi"; chmod +x "$tmp/bin/nvidia-smi"; }
detect() { (PATH="$tmp/bin"; detect_machine 2>/dev/null || echo error); }
check "no nvidia-smi is local" local "$(detect)"
fake_smi 'echo "GPU 0: Tesla T4 (UUID: GPU-1234)"'
check "T4 is gpu" gpu "$(detect)"
fake_smi 'echo "GPU 0: NVIDIA A10G (UUID: GPU-1234)"'
check "another GPU is an error" error "$(detect)"
fake_smi 'echo "driver not loaded"; exit 9'
check "failing nvidia-smi is an error" error "$(detect)"

# image names
check "short name" docker.io/library/redis:8 "$(normalize_ref redis:8)"
check "Docker Hub name" docker.io/grafana/grafana:1 "$(normalize_ref grafana/grafana:1)"
check "other registry" quay.io/a/b:1 "$(normalize_ref quay.io/a/b:1)"
check "registry with port" localhost:5000/a:1 "$(normalize_ref localhost:5000/a:1)"
check "images from a manifest" "a/b:1 c/d:2" \
  "$(printf '  - image: "a/b:1"\n    image: c/d:2\n    image: a/b:1\n    image:\n      type: string\n' | manifest_images | xargs)"

# cluster config hash
one="$(render_cluster img:1 "" | config_hash)"
check "config hash is 16 hex digits" yes "$([[ "$one" =~ ^[0-9a-f]{16}$ ]] && echo yes)"
check "config hash is stable" "$one" "$(render_cluster img:1 "" | config_hash)"
check "node image changes the hash" yes "$([[ "$one" != "$(render_cluster img:2 "" | config_hash)" ]] && echo yes)"
check "GPU request changes the hash" yes "$([[ "$one" != "$(render_cluster img:1 all | config_hash)" ]] && echo yes)"
check "no placeholder is left" "" "$(render_cluster img:1 "" | grep -E '@[A-Z_]+@')"

# build and release hashes
mkdir "$tmp/ctx" && echo "FROM x" >"$tmp/ctx/Dockerfile"
b="$(build_hash "$tmp/ctx" A=1)"
check "build arg changes the image tag" yes "$([[ "$b" != "$(build_hash "$tmp/ctx" A=2)" ]] && echo yes)"
echo "RUN y" >>"$tmp/ctx/Dockerfile"
check "Dockerfile changes the image tag" yes "$([[ "$b" != "$(build_hash "$tmp/ctx" A=1)" ]] && echo yes)"
r="$(release_hash keda)"
check "chart checksum changes the release hash" yes "$([[ "$r" != "$(KEDA_SHA256=other release_hash keda)" ]] && echo yes)"

# where the node image comes from, with a fake docker that logs its first argument
node_image_steps() ( # LOADED(yes/no) MACHINE
  # shellcheck disable=SC2317,SC2329
  docker() {
    case "$1" in
      image) [[ "$loaded" == yes ]] ;;
      save) echo save >>"$tmp/steps"; touch "$3" ;;
      *) echo "$1" >>"$tmp/steps" ;;
    esac
  }
  loaded="$1"
  : >"$tmp/steps"
  ensure_node_image "$2" >/dev/null
  xargs <"$tmp/steps"
)
check "first CPU run pulls, tags and archives" "pull tag save" "$(node_image_steps no local)"
check "after a switch the archive is loaded" "load" "$(node_image_steps no local)"
check "a loaded image is left alone" "" "$(node_image_steps yes local)"
check "first T4 run builds and archives" "build save" "$(node_image_steps no gpu)"
check "after a switch the k3s-gpu archive is loaded" "load" "$(node_image_steps no gpu)"
check "known-good builds separately" "build save" "$(K3S_GPU_VARIANT=known-good node_image_steps no gpu)"

# our own images
for entry in "${OWN_IMAGES[@]}"; do
  IFS=: read -r name dir kustomization <<<"$entry"
  check "Git names the current source of $name" "$(source_tag "$dir")" "$(deployed_tag "$name" "$kustomization")"
done

# Argo CD
for name in prometheus grafana keda; do
  check "Argo CD and the image cache agree on the $name chart" "$(chart_var "$name" REPO) $(chart_var "$name" VERSION)" \
    "$(sed -nE "s/^  $name: \{repo: \"([^\"]+)\", version: ([^,]+),.*/\1 \2/p" "$ROOT/deploy/argocd/apps/values.yaml")"
done
check "the root Application has no placeholder left" "" "$(render_root some-branch local | grep -E '@[A-Z_]+@')"
check "Git never sets the GPU replica count" "" \
  "$(grep -rlE '^ *name: vllm$' "$ROOT/deploy" | xargs grep -nE '^ *replicas:')"

for overlay in local gpu; do
  file="$ROOT/deploy/overlays/$overlay/$([[ $overlay == gpu ]] && echo vllm || echo mock-gpu).yaml"
  made="$({ cat "$ROOT/deploy/base/router.yaml"; echo ---; cat "$file"; } | gpu_deployment)"
  check "the $overlay GPU Deployment starts at zero, and nothing else is created" "1 0 vllm" \
    "$(grep -c '^kind:' <<<"$made") $(sed -n 's/^  replicas: //p' <<<"$made") $(sed -n 's/^  name: //p' <<<"$made")"
done

# Without a namespace, vLLM would be deployed next to the mock's name in "default".
check "vLLM is deployed to the namespace of the ScaledObject" berth \
  "$(sed -n '/^kind: Deployment/,/^spec:/s/^  namespace: //p' "$ROOT/deploy/overlays/gpu/vllm.yaml")"
check "Git and versions.env agree on the vLLM image" "$VLLM_IMAGE" \
  "$(sed -nE 's/^ *image: (vllm\/.*)/\1/p' "$ROOT/deploy/overlays/gpu/vllm.yaml")"
check "vLLM loads the cached model" "/models/$VLLM_MODEL" \
  "$(sed -nE 's/^ *- (\/models\/.*)/\1/p' "$ROOT/deploy/overlays/gpu/vllm.yaml")"
check "BERTH_MACHINE=local wins over a GPU" local "$(BERTH_MACHINE=local detect_machine)"
check "BERTH_MACHINE cannot fake a GPU" 1 "$(BERTH_MACHINE=gpu detect_machine >/dev/null 2>&1; echo $?)"

# downloads
echo good >"$tmp/src"
sum="$(sha256sum "$tmp/src" | cut -d' ' -f1)"
fetch "file://$tmp/src" "$sum" "$tmp/dest" >/dev/null
check "fetch keeps a matching file" good "$(cat "$tmp/dest")"
(fetch "file://$tmp/src" "${sum/[0-9]/x}" "$tmp/bad") >/dev/null 2>&1
check "fetch rejects a bad checksum" "1 absent" "$? $([[ -e "$tmp/bad" ]] || echo absent)"

echo "$pass passed, $fail failed"
if docker run --rm -v "$ROOT:/mnt:ro" -w /mnt "$SHELLCHECK_IMAGE" -x -P SCRIPTDIR scripts/*.sh tests/*.sh; then
  echo "ShellCheck clean"
else
  fail=$((fail + 1))
fi
((fail == 0))
