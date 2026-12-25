#!/usr/bin/env bash
# Run studio-up on a healthy cluster and fail if anything in it changed.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../scripts/lib.sh
source "$here/../scripts/lib.sh"

snapshot() {
  docker inspect "$NODE" --format 'node {{.Id}} started {{.State.StartedAt}}'
  helm list -A -o json | jq -r '.[] | "helm \(.name) revision \(.revision)"' | sort
  kubectl get deployments,statefulsets,daemonsets,pods,services,configmaps,secrets,customresourcedefinitions,apiservices,namespaces,applications.argoproj.io,scaledobjects.keda.sh \
    -A -o json | python3 -I -c '
import hashlib, json, sys
for o in json.load(sys.stdin)["items"]:
    m = o["metadata"]
    body = json.dumps([o.get("spec"), o.get("data")], sort_keys=True).encode()
    # Argo CD raises the generation of an Application when it writes its status.
    if o["kind"] == "Application": m["generation"] = "-"
    print(o["kind"], m.get("namespace", "-") + "/" + m["name"], m["uid"],
          "gen=%s" % m.get("generation", "-"), hashlib.sha256(body).hexdigest()[:12])' | sort
}

before="$(snapshot)"
"$here/../scripts/studio-up.sh"
after="$(snapshot)"
echo
if diff <(echo "$before") <(echo "$after"); then
  echo "IDEMPOTENT: $(wc -l <<<"$before") items compared, none changed"
else
  echo "CHANGED: see the diff above" >&2
  exit 1
fi
