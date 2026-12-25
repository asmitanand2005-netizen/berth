"""Check that Grafana serves the dashboard in Git and that every panel has data.

Send the router some requests first: a TTFT quantile needs recent ones.
"""

import atexit
import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench"))
from cluster import CACHE, ROOT, kubectl  # noqa: E402

secret = json.loads(kubectl("get", "secret/grafana-admin", "-o", "json", namespace="monitoring"))[
    "data"
]
login = tuple(base64.b64decode(secret[k]).decode() for k in ("admin-user", "admin-password"))
forward = subprocess.Popen(
    [CACHE / "bin/kubectl", "port-forward", "-n", "monitoring", "svc/grafana", ":80"],
    env=os.environ | {"KUBECONFIG": str(CACHE / "kubeconfig")},
    stdout=subprocess.PIPE,
    text=True,
)
atexit.register(forward.terminate)
# "Forwarding from 127.0.0.1:PORT -> 3000"
port = forward.stdout.readline().split(" -> ")[0].rsplit(":", 1)[1]


def grafana(path: str) -> dict:
    return httpx.get(f"http://127.0.0.1:{port}{path}", auth=login).raise_for_status().json()


wanted = json.loads((ROOT / "deploy/dashboard/berth.json").read_text())
served = grafana("/api/dashboards/uid/berth")["dashboard"]
assert served["panels"] == wanted["panels"], "Grafana serves another dashboard than Git has"
empty = []
for panel in wanted["panels"]:
    for target in panel["targets"]:
        query = target["expr"].replace("$__rate_interval", "10m")
        path = f"/api/datasources/proxy/uid/prometheus/api/v1/query?query={quote(query)}"
        series = grafana(path)["data"]["result"]
        values = {s["metric"].get("backend", "-"): s["value"][1] for s in series}
        print(f"{panel['title']} / {target['legendFormat']}: {values}")
        if not any(value != "NaN" for value in values.values()):
            empty.append(target["expr"])
assert not empty, f"no data for {empty}"
print("DASHBOARD CHECKS PASSED")
