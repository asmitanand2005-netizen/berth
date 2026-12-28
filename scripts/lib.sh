# shellcheck shell=bash
# Helpers for studio-up.sh and studio-down.sh. Sourcing this has no side effects
# beyond setting variables.

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Outside the repo and outside the cluster, so it survives a machine switch.
CACHE="${BERTH_CACHE:-$HOME/berth-cache}"
CLUSTER=berth
NODE="k3d-$CLUSTER-server-0"

set -a
# shellcheck source=../versions.env
source "$ROOT/versions.env"
set +a

export KUBECONFIG="$CACHE/kubeconfig"
export PATH="$CACHE/bin:$PATH"

log() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# --- machine -----------------------------------------------------------------

# Prints "local" or "gpu". A present but failing nvidia-smi is an error: falling
# back to local on a T4 machine would hide a driver problem.
detect_machine() {
  local gpus
  # On the T4 machine this runs the CPU steps of M5 before anything uses the GPU.
  if [[ "${BERTH_MACHINE:-}" == local ]]; then
    echo local
    return
  fi
  [[ -z "${BERTH_MACHINE:-}" ]] || { echo "BERTH_MACHINE can only be 'local'" >&2; return 1; }
  if ! command -v nvidia-smi >/dev/null 2>&1; then
    echo local
    return
  fi
  gpus="$(nvidia-smi -L 2>&1)" || { echo "nvidia-smi failed: $gpus" >&2; return 1; }
  if grep -q 'Tesla T4' <<<"$gpus"; then
    echo gpu
  else
    echo "expected a Tesla T4, found: ${gpus:-nothing}" >&2
    return 1
  fi
}

# --- tools and downloads -----------------------------------------------------

sha_ok() { [[ -f "$1" ]] && echo "$2  $1" | sha256sum --check --status; }

# fetch URL SHA256 DEST: download unless DEST already matches the checksum.
fetch() {
  local url="$1" sha="$2" dest="$3"
  if sha_ok "$dest" "$sha"; then return; fi
  info "downloading $(basename "$dest")"
  curl -fsSL --retry 3 -o "$dest.tmp" "$url"
  sha_ok "$dest.tmp" "$sha" || { rm -f "$dest.tmp"; die "checksum mismatch for $url"; }
  mv "$dest.tmp" "$dest"
}

ensure_tools() {
  local helm_tgz="$CACHE/bin/helm-$HELM_VERSION.tgz"
  mkdir -p "$CACHE"/{bin,images,models,charts}
  # vLLM writes as root and the mock as a user without rights. Never one file for both.
  mkdir -p "$CACHE"/compile-cache/{vllm,mock}
  chmod 777 "$CACHE"/compile-cache/{vllm,mock}
  fetch "https://github.com/k3d-io/k3d/releases/download/$K3D_VERSION/k3d-linux-amd64" \
    "$K3D_SHA256" "$CACHE/bin/k3d"
  fetch "https://dl.k8s.io/release/$KUBECTL_VERSION/bin/linux/amd64/kubectl" \
    "$KUBECTL_SHA256" "$CACHE/bin/kubectl"
  fetch "https://get.helm.sh/helm-$HELM_VERSION-linux-amd64.tar.gz" \
    "$HELM_SHA256" "$helm_tgz"
  if [[ "$("$CACHE/bin/helm" version --template '{{.Version}}' 2>/dev/null)" != "$HELM_VERSION" ]]; then
    tar -xzf "$helm_tgz" -C "$CACHE/bin" --strip-components=1 linux-amd64/helm
  fi
  chmod +x "$CACHE"/bin/{k3d,kubectl,helm}
}

# Weights are checked when they are downloaded, not on every run: hashing 1.5 GB
# each time would make a no-op studio-up slow.
ensure_models() {
  local files urls shas i pids=() pid entry
  read -ra files <<<"$MODEL_FILES"
  read -ra urls <<<"$MODEL_URLS"
  read -ra shas <<<"$MODEL_SHA256S"
  for i in "${!files[@]}"; do
    [[ -f "$CACHE/models/${files[i]}" ]] && continue
    fetch "${urls[i]}" "${shas[i]}" "$CACHE/models/${files[i]}" &
    pids+=("$!")
  done
  mkdir -p "$CACHE/models/$VLLM_MODEL"
  for entry in $VLLM_MODEL_FILES; do
    [[ -f "$CACHE/models/$VLLM_MODEL/${entry%%:*}" ]] && continue
    fetch "$VLLM_MODEL_URL/${entry%%:*}" "${entry#*:}" "$CACHE/models/$VLLM_MODEL/${entry%%:*}" &
    pids+=("$!")
  done
  for pid in "${pids[@]}"; do wait "$pid" || die "could not download a model"; done
}

# Reads every byte of the weights and the vLLM image, about 18 GB.
check_cache() {
  local files shas i entry
  read -ra files <<<"$MODEL_FILES"
  read -ra shas <<<"$MODEL_SHA256S"
  {
    for i in "${!files[@]}"; do echo "${shas[i]}  ${files[i]}"; done
    for entry in $VLLM_MODEL_FILES; do echo "${entry#*:}  $VLLM_MODEL/${entry%%:*}"; done
  } | (cd "$CACHE/models" && sha256sum --check) || return 1
  vllm_archive_ok || { echo "the vLLM archive is missing or is not $VLLM_DIGEST" >&2; return 1; }
  # In this format every blob is named after its own checksum.
  python3 - "$(archive_path "$VLLM_IMAGE")" <<'PY'
import hashlib, sys, tarfile

checked = 0
with tarfile.open(sys.argv[1]) as tar:
    for member in tar:
        if member.isfile() and member.name.startswith("blobs/sha256/"):
            with tar.extractfile(member) as blob:
                found = hashlib.file_digest(blob, "sha256").hexdigest()
            if found != member.name.rsplit("/", 1)[1]:
                sys.exit(f"damaged: {member.name}")
            checked += 1
print(f"vLLM image: {checked} blobs OK")
PY
}

# --- our own images ----------------------------------------------------------

# IMAGE:SOURCE FOLDER:KUSTOMIZATION THAT NAMES THE TAG
OWN_IMAGES=(
  berth-router:router:deploy/base
  mock-gpu:mock_gpu:deploy/overlays/local
)

# Hash of everything that goes into an image. Tests are not part of it.
source_tag() {
  (
    shopt -s nullglob
    cd "$ROOT/$1" || exit 1
    files=(Dockerfile requirements.txt)
    for file in */*.py; do [[ "$file" == tests/* ]] || files+=("$file"); done
    sha256sum "${files[@]}"
  ) | sha256sum | cut -c1-12
}

# deployed_tag IMAGE KUSTOMIZATION_DIR
deployed_tag() {
  sed -n "/name: $1\$/{n;s/.*newTag: *//p}" "$ROOT/$2/kustomization.yaml"
}

# Loads or builds the images that Git names, and archives them.
ensure_own_images() {
  local entry name dir kustomization tag image tar
  for entry in "${OWN_IMAGES[@]}"; do
    IFS=: read -r name dir kustomization <<<"$entry"
    tag="$(source_tag "$dir")"
    image="$name:$tag"
    tar="$(archive_path "$image")"
    [[ "$(deployed_tag "$name" "$kustomization")" == "$tag" ]] ||
      die "$kustomization names $name:$(deployed_tag "$name" "$kustomization") but the source is $tag. Run: make image-tags"
    if ! docker image inspect "$image" >/dev/null 2>&1; then
      if [[ -f "$tar" ]]; then
        docker load --quiet --input "$tar" >/dev/null
      else
        info "building $image"
        docker build --quiet --tag "$image" "$ROOT/$dir" >/dev/null
      fi
    fi
    if [[ ! -f "$tar" ]]; then
      rm -f "$CACHE/images/$name"_*.tar
      save_archive "$image"
    fi
    info "$image"
  done
}

# --- image archives ----------------------------------------------------------

# Full name as containerd reports it: grafana/grafana:1 -> docker.io/grafana/grafana:1
normalize_ref() {
  local ref="$1" first="${1%%/*}"
  if [[ "$ref" != */* ]]; then
    echo "docker.io/library/$ref"
  elif [[ "$first" != *.* && "$first" != *:* && "$first" != localhost ]]; then
    echo "docker.io/$ref"
  else
    echo "$ref"
  fi
}

archive_path() { echo "$CACHE/images/$(tr '/:@' '___' <<<"$1").tar"; }

# save_archive REF: write through a temporary file, so an interrupted save never
# leaves a truncated archive behind.
save_archive() {
  local tar
  tar="$(archive_path "$1")"
  docker save -o "$tar.tmp" "$1"
  mv "$tar.tmp" "$tar"
}

vllm_archive_ok() {
  local tar
  tar="$(archive_path "$VLLM_IMAGE")"
  # index.json is near the front of the file, so tar can stop early.
  [[ -f "$tar" ]] && tar --occurrence=1 -xOf "$tar" index.json | grep -qF "\"$VLLM_DIGEST\""
}

# vLLM's image is 11 GB. The node pulls it, not Docker, which would unpack a second copy
# and drop the digest. Needs a running cluster.
ensure_vllm_archive() {
  local tar ctr=(docker exec -i "$NODE" ctr --namespace k8s.io)
  if vllm_archive_ok; then return; fi
  tar="$(archive_path "$VLLM_IMAGE")"
  info "pulling and archiving $VLLM_IMAGE, 11 GB"
  "${ctr[@]}" content fetch --platform linux/amd64 \
    "docker.io/${VLLM_IMAGE%%:*}@$VLLM_DIGEST" >/dev/null
  "${ctr[@]}" images tag --force "docker.io/${VLLM_IMAGE%%:*}@$VLLM_DIGEST" "docker.io/$VLLM_IMAGE" >/dev/null
  "${ctr[@]}" images export --platform linux/amd64 - "docker.io/$VLLM_IMAGE" >"$tar.tmp"
  mv "$tar.tmp" "$tar"
}

ensure_archive() {
  if [[ "$1" == "$VLLM_IMAGE" ]]; then ensure_vllm_archive; return; fi
  [[ -f "$(archive_path "$1")" ]] && return
  info "pulling and archiving $1"
  docker image inspect "$1" >/dev/null 2>&1 || docker pull --quiet "$1" >/dev/null
  save_archive "$1"
}

# --- node image --------------------------------------------------------------

# Hash of everything that goes into a k3s-gpu build. File names are included but
# not their location, so moving the repo does not trigger a rebuild.
build_hash() {
  local dir="$1"
  shift
  { (cd "$dir" && sha256sum Dockerfile ./*.yaml 2>/dev/null); printf '%s\n' "$@"; } |
    sha256sum | cut -c1-12
}

# Sets NODE_IMAGE and makes sure Docker has it: already loaded, else the archive
# on the Studio disk, else pulled or built and then archived.
ensure_node_image() {
  local machine="$1" variant="${K3S_GPU_VARIANT:-current}" dir args=()
  if [[ "$machine" == local ]]; then
    NODE_IMAGE="berth/k3s:$K3S_TAG"
  elif [[ "$variant" == known-good ]]; then
    dir="$ROOT/images/known-good"
    NODE_IMAGE="k3s-gpu:known-good-$(build_hash "$dir")"
  elif [[ "$variant" == current ]]; then
    dir="$ROOT/images"
    args=("K3S_IMAGE=rancher/k3s:$K3S_TAG@$K3S_DIGEST"
      "CUDA_IMAGE=nvcr.io/nvidia/cuda:$CUDA_TAG@$CUDA_DIGEST"
      "NVIDIA_TOOLKIT_VERSION=$NVIDIA_TOOLKIT_VERSION")
    NODE_IMAGE="k3s-gpu:$(build_hash "$dir" "${args[@]}")"
  else
    die "K3S_GPU_VARIANT must be 'current' or 'known-good', got '$variant'"
  fi

  if docker image inspect "$NODE_IMAGE" >/dev/null 2>&1; then
    info "$NODE_IMAGE is already in Docker"
  elif [[ -f "$(archive_path "$NODE_IMAGE")" ]]; then
    info "loading $NODE_IMAGE from the Studio disk"
    docker load --quiet --input "$(archive_path "$NODE_IMAGE")" >/dev/null
  elif [[ "$machine" == local ]]; then
    # docker save drops digests, so check the digest at pull time and use a tag after.
    info "pulling rancher/k3s:$K3S_TAG"
    docker pull --quiet "rancher/k3s@$K3S_DIGEST" >/dev/null
    docker tag "rancher/k3s@$K3S_DIGEST" "$NODE_IMAGE"
  else
    info "building $NODE_IMAGE from $dir"
    docker build --tag "$NODE_IMAGE" "${args[@]/#/--build-arg=}" "$dir"
  fi
  [[ -f "$(archive_path "$NODE_IMAGE")" ]] || save_archive "$NODE_IMAGE"
}

# --- cluster -----------------------------------------------------------------

# render_cluster NODE_IMAGE GPUS: print the k3d config with its own hash filled in.
render_cluster() {
  local text
  text="$(sed -e "s|@NODE_IMAGE@|$1|" -e "s|@GPUS@|$2|" -e "s|@CACHE@|$CACHE|" \
    "$ROOT/deploy/k3d/cluster.yaml.tmpl")"
  echo "${text/@HASH@/$(sha256sum <<<"$text" | cut -c1-16)}"
}

config_hash() { sed -n 's/.*berth.config-hash=\([0-9a-f]*\).*/\1/p'; }

ensure_cluster() {
  local gpus="$1" config want have running
  config="$(render_cluster "$NODE_IMAGE" "$gpus")"
  want="$(config_hash <<<"$config")"
  have="$(docker inspect "$NODE" --format '{{index .Config.Labels "berth.config-hash"}}' 2>/dev/null || true)"
  running="$(docker inspect "$NODE" --format '{{.State.Running}}' 2>/dev/null || true)"

  if [[ "$have" == "$want" && "$running" == true ]]; then
    info "cluster is running with config $want"
  elif [[ "$have" == "$want" ]]; then
    info "cluster is stopped, starting it"
    k3d cluster start "$CLUSTER" --wait --timeout 180s
  else
    if [[ -n "$running" ]]; then
      info "config changed (${have:-none} -> $want), recreating the cluster"
    fi
    # Also clears leftovers of a half-created cluster.
    k3d cluster delete "$CLUSTER" >/dev/null 2>&1 || true
    k3d cluster create --config /dev/stdin <<<"$config"
  fi
  (umask 077 && k3d kubeconfig get "$CLUSTER" >"$KUBECONFIG.tmp" && mv "$KUBECONFIG.tmp" "$KUBECONFIG")
}

# --- cluster images ----------------------------------------------------------

node_images() {
  docker exec "$NODE" crictl images -o json | jq -r '.images[].repoTags[]?' | sort -u
}

# Pulls run side by side because they mostly wait on the network. Imports stay in
# sequence: they are disk-bound, and containerd serves the running cluster too.
import_images() {
  local ref have pid missing=() pids=()
  have="$(node_images)"
  for ref in "$@"; do
    grep -qxF "$(normalize_ref "$ref")" <<<"$have" || missing+=("$ref")
  done
  for ref in "${missing[@]}"; do
    ensure_archive "$ref" &
    pids+=("$!")
  done
  for pid in "${pids[@]}"; do wait "$pid" || die "could not pull or archive an image"; done
  for ref in "${missing[@]}"; do
    info "importing $ref"
    docker exec -i "$NODE" ctr --namespace k8s.io images import - \
      <"$(archive_path "$ref")" >/dev/null
  done
}

# k3s pulls its own images (pause, CoreDNS, ...) and no chart lists them. Keep a
# per-version list, taken from the running node, so the next cluster can import them.
system_list() { echo "$CACHE/images/system-${NODE_IMAGE//[\/:]/_}.list"; }

record_system_images() {
  local list ref
  list="$(system_list)"
  [[ -f "$list" ]] && return
  kube_images kube-system | sort -u >"$list.tmp"
  # The pause image backs every pod but is not in any pod spec.
  node_images | grep -E '/(mirrored-)?pause:' >>"$list.tmp"
  while read -r ref; do ensure_archive "$ref"; done <"$list.tmp"
  mv "$list.tmp" "$list"
}

kube_images() {
  kubectl get pods -n "$1" -o json |
    jq -r '.items[] | select(.spec.runtimeClassName == null) | .spec.containers[].image'
}

manifest_images() {
  sed -nE 's/^[[:space:]]*(- )?image:[[:space:]]*"?([^"[:space:]]+)"?[[:space:]]*$/\2/p' | sort -u
}

# --- charts --------------------------------------------------------------------

# All charts, for the image cache. Only argocd is installed from here; Argo CD installs
# the others from deploy/argocd/apps.
PLATFORM=(prometheus:monitoring grafana:monitoring keda:keda argocd:argocd)

# chart_var RELEASE FIELD, for example: chart_var keda VERSION
chart_var() { local v="${1^^}_$2"; echo "${!v}"; }

chart_file() { echo "$CACHE/charts/$(chart_var "$1" CHART)-$(chart_var "$1" VERSION).tgz"; }

ensure_chart() {
  local file sha
  file="$(chart_file "$1")"
  sha="$(chart_var "$1" SHA256)"
  if sha_ok "$file" "$sha"; then return; fi
  info "downloading chart $(basename "$file")"
  helm pull "$(chart_var "$1" CHART)" --repo "$(chart_var "$1" REPO)" \
    --version "$(chart_var "$1" VERSION)" --destination "$CACHE/charts"
  sha_ok "$file" "$sha" || { rm -f "$file"; die "checksum mismatch for chart $1"; }
}

render_chart() {
  helm template "$1" "$(chart_file "$1")" --namespace "$2" \
    --values "$ROOT/deploy/platform/$1.yaml"
}

release_hash() {
  { chart_var "$1" SHA256; cat "$ROOT/deploy/platform/$1.yaml"; } | sha256sum | cut -c1-16
}

# Prints "present" or "missing". Any error other than NotFound stops the run, so a
# failed lookup is never mistaken for a missing object. No --namespace here: some
# charts also put objects in kube-system, and kubectl rejects a mismatch.
release_objects() {
  local err
  if err="$(helm get manifest "$1" --namespace "$2" | kubectl get --filename - 2>&1 >/dev/null)"; then
    echo present
  elif grep -q NotFound <<<"$err" && ! grep -v NotFound <<<"$err" | grep -q .; then
    echo missing
  else
    die "cannot check the objects of $1: $err"
  fi
}

# "helm upgrade --install" writes a new revision on every run, so only call it
# when the chart, its values or the objects in the cluster are not as expected.
ensure_release() {
  local name="$1" ns="$2" want state have objects
  want="$(release_hash "$name")"
  state="$(helm list --namespace "$ns" --output json |
    jq -r --arg n "$name" '.[] | select(.name == $n) | .status')"
  if [[ "$state" == deployed ]]; then
    objects="$(release_objects "$name" "$ns")"
    have="$(helm get metadata "$name" --namespace "$ns" --output json | jq -r '.labels["berth-hash"] // ""')"
    if [[ "$have" != "$want" ]]; then
      info "$name: chart or values changed, upgrading"
    elif [[ "$objects" == missing ]]; then
      info "$name: objects are missing, repairing"
    else
      info "$name: up to date"
      return
    fi
  elif [[ "$state" == pending-* ]]; then
    info "$name: a previous run was interrupted, reinstalling"
    helm uninstall "$name" --namespace "$ns" --wait
  else
    info "$name: installing"
  fi
  helm upgrade "$name" "$(chart_file "$name")" --install --namespace "$ns" --create-namespace \
    --values "$ROOT/deploy/platform/$name.yaml" --labels "berth-hash=$want" --timeout 5m >/dev/null
}

# --- Git and Argo CD ---------------------------------------------------------

# Argo CD reads GitHub, not this disk. Print the pushed commit of this branch, or stop
# if deploy/ differs from it: the cluster would then run something else than expected.
pushed_revision() {
  local branch remote
  branch="$(git -C "$ROOT" branch --show-current)"
  [[ -n "$branch" ]] || die "check out a branch first, Argo CD needs one to follow"
  git -C "$ROOT" fetch --quiet origin "$branch" || die "branch $branch is not on GitHub. Push it first"
  remote="$(git -C "$ROOT" rev-parse FETCH_HEAD)"
  if ! git -C "$ROOT" diff --quiet "$remote" -- deploy ||
    [[ -n "$(git -C "$ROOT" ls-files --others --exclude-standard -- deploy)" ]]; then
    die "deploy/ differs from $branch on GitHub. Commit and push (or pull) first"
  fi
  echo "$remote"
}

# render_root BRANCH OVERLAY
render_root() { sed -e "s|@REVISION@|$1|" -e "s|@OVERLAY@|$2|" "$ROOT/deploy/argocd/root.yaml.tmpl"; }

ensure_grafana_secret() {
  kubectl get namespace monitoring >/dev/null 2>&1 || kubectl create namespace monitoring
  kubectl get secret grafana-admin -n monitoring >/dev/null 2>&1 ||
    head -c 24 /dev/urandom | base64 | tr -d '\n' |
    kubectl create secret generic grafana-admin -n monitoring \
      --from-literal=admin-user=admin --from-file=admin-password=/dev/stdin
}

APPS=(root prometheus grafana keda berth)

# apps_behind COMMIT: Applications that are not yet synced and healthy at that commit.
# "Synced" alone may still describe the commit before.
apps_behind() {
  kubectl get applications -n argocd -o json | jq -r --arg want "$1" --arg names "${APPS[*]}" '
    (.items | map({(.metadata.name): .}) | add // {}) as $apps
    | $names | split(" ")[] | . as $name | $apps[$name] as $a
    | (($a.status.sync.revisions // []) + [$a.status.sync.revision // ""]) as $seen
    | if ($seen | index($want)) == null then "\($name) old-commit"
      elif $a.status.sync.status != "Synced" then "\($name) \($a.status.sync.status)"
      elif $a.status.health.status != "Healthy" then "\($name) \($a.status.health.status)"
      else empty end'
}

# A killed test can leave KEDA paused at zero. Git does not have this annotation, so
# Argo CD would not remove it, and requests would never wake the GPU.
clear_gpu_pause() {
  local mark="autoscaling.keda.sh/paused-replicas" found
  found="$(kubectl get scaledobject vllm -n berth --ignore-not-found -o json 2>/dev/null |
    jq -r --arg mark "$mark" '.metadata.annotations[$mark] // ""')" || true
  [[ -n "$found" ]] || return 0
  info "removing a leftover pause of the GPU"
  kubectl annotate scaledobject vllm -n berth "$mark-" >/dev/null
}

# gpu_deployment: from the manifests on stdin, the Deployment "vllm" with zero replicas.
gpu_deployment() {
  awk 'BEGIN { RS = "---\n" }
    /(^|\n)kind: Deployment\n/ && /\n  name: vllm\n/ { sub(/\nspec:\n/, "\nspec:\n  replicas: 0\n"); print }'
}

# Git leaves the replica count out, because KEDA owns it, and Kubernetes then starts one pod
# for a new Deployment. On the T4 that pod held the GPU for ten minutes without any traffic.
# So create the Deployment at zero before Argo CD does. Argo CD takes it over, and leaves the
# count alone. Only for a new cluster: later the count is KEDA's.
ensure_gpu_at_zero() {
  local found manifest
  found="$(kubectl get deployment vllm -n berth --ignore-not-found -o name)" || return 1
  [[ -z "$found" ]] || return 0
  manifest="$(kubectl kustomize "$ROOT/deploy/overlays/$1" | gpu_deployment)"
  [[ -n "$manifest" ]] || { echo "no Deployment vllm in the $1 overlay" >&2; return 1; }
  info "creating the GPU Deployment with no pod"
  kubectl get namespace berth >/dev/null 2>&1 || kubectl create namespace berth >/dev/null || return 1
  kubectl create --filename - <<<"$manifest" >/dev/null
}

# Asks for a refresh instead of waiting up to three minutes for the next poll.
wait_synced() {
  local behind name state last="" deadline=$((SECONDS + 900))
  while behind="$(apps_behind "$1")" && [[ -n "$behind" ]]; do
    if ((SECONDS > deadline)); then echo "$behind" >&2; return 1; fi
    if [[ "$behind" != "$last" ]]; then info "waiting for: $(paste -sd, <<<"$behind")"; last="$behind"; fi
    while read -r name state; do
      [[ "$state" == old-commit ]] || continue
      kubectl annotate application "$name" -n argocd argocd.argoproj.io/refresh=normal --overwrite >/dev/null 2>&1 || true
    done <<<"$behind"
    sleep 3
  done
  info "${APPS[*]}: synced and healthy at ${1:0:7}"
}

# --- readiness and reminders -------------------------------------------------

diagnose() {
  echo "--- pods that are not ready" >&2
  kubectl get pods -A --no-headers 2>&1 | grep -vE ' (Completed|([0-9]+)/\2 +Running) ' >&2 || true
  echo "--- recent warnings" >&2
  kubectl get events -A --field-selector type=Warning --sort-by=.lastTimestamp 2>&1 | tail -15 >&2
}

wait_ready() {
  local ns kind
  kubectl wait node --all --for=condition=Ready --timeout=120s >/dev/null || return 1
  # k3s creates its own Deployments a little after the API server is up.
  kubectl wait deployment/coredns -n kube-system --for=create --timeout=120s >/dev/null || return 1
  for ns in kube-system monitoring keda argocd berth; do
    for kind in $(kubectl get deployments,statefulsets,daemonsets -n "$ns" -o name); do
      kubectl rollout status "$kind" -n "$ns" --timeout=300s >/dev/null || return 1
    done
  done
  kubectl wait apiservice/v1beta1.external.metrics.k8s.io \
    --for=condition=Available --timeout=120s >/dev/null
}

# Once per cluster, before Argo CD deploys vLLM: that pod would hold the only GPU.
# Argo CD takes over the device plugin afterwards, from the same file.
ensure_gpu() {
  local mark="berth/gpu-smoke"
  if [[ "$(kubectl get node "$NODE" -o json | jq -r --arg m "$mark" '.metadata.annotations[$m] // ""')" == passed ]]; then
    info "the GPU already passed its smoke test on this cluster"
    return
  fi
  kubectl wait runtimeclass/nvidia --for=create --timeout=120s >/dev/null || return 1
  if [[ "${K3S_GPU_VARIANT:-current}" != known-good ]]; then
    kubectl apply --filename "$ROOT/deploy/overlays/gpu/device-plugin.yaml" >/dev/null || return 1
  fi
  kubectl get namespace berth >/dev/null 2>&1 || kubectl create namespace berth >/dev/null
  gpu_smoke || return 1
  kubectl annotate node "$NODE" "$mark=passed" >/dev/null
}

# Needs exactly one allocatable GPU, then proves a pod can use it and frees it.
gpu_smoke() {
  local gpus="" pod="$ROOT/deploy/smoke/nvidia-smi.yaml" rc=0
  for _ in $(seq 60); do
    gpus="$(kubectl get nodes -o jsonpath='{.items[*].status.allocatable.nvidia\.com/gpu}')"
    [[ "$gpus" == 1 ]] && break
    sleep 2
  done
  [[ "$gpus" == 1 ]] || { echo "expected 1 allocatable GPU, found '${gpus:-0}'" >&2; return 1; }
  # A new namespace gets its default service account a moment later.
  kubectl wait serviceaccount/default -n berth --for=create --timeout=60s >/dev/null || return 1
  kubectl delete --filename "$pod" --ignore-not-found --wait >/dev/null
  kubectl apply --filename "$pod" >/dev/null
  kubectl wait --filename "$pod" --for=jsonpath='{.status.phase}'=Succeeded --timeout=180s >/dev/null || rc=1
  kubectl logs --namespace berth pod/nvidia-smi-smoke || true
  kubectl delete --filename "$pod" --wait >/dev/null
  return "$rc"
}

push_reminder() {
  local dirty ahead
  dirty="$(git -C "$ROOT" status --porcelain | wc -l)"
  ahead="$(git -C "$ROOT" rev-list --count HEAD --not --remotes)"
  if ((dirty > 0 || ahead > 0)); then
    printf '\nREMINDER: %s uncommitted file(s) and %s unpushed commit(s).\n' "$dirty" "$ahead"
    echo "A machine switch may lose the local .git folder. Push before you switch."
  fi
}
