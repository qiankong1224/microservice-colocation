"""Resolve which physical node each AX task's actor actually landed on.

Evidence chain (same one deploy.py verify uses):
  ax-server log event {"name": <task>, "msg": "task successfully resumed",
                       "workerIP": "<ip>:<port>"}
  -> worker Pod IP -> Pod spec.nodeName

No inference from configuration: only the recorded placement event counts.
"""
import json
import subprocess

KC = ["kubectl", "--kubeconfig=/etc/kubernetes/admin.conf"]


def _run(args):
    p = subprocess.run(KC + args, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=120)
    if p.returncode != 0:
        raise RuntimeError("%s -> %s" % (" ".join(args), (p.stderr or p.stdout)[-300:]))
    return p.stdout


def worker_map():
    """worker pod IP -> {pod, node}"""
    pods = json.loads(_run(["-n", "ate-workers", "get", "pods", "-o", "json"]))
    out = {}
    for p in pods["items"]:
        if p["metadata"].get("deletionTimestamp"):
            continue
        ip = p["status"].get("podIP")
        if not ip:
            continue
        ready = any(c["type"] == "Ready" and c["status"] == "True"
                    for c in p["status"].get("conditions", []))
        if not ready:
            continue
        out[ip] = {"pod": p["metadata"]["name"],
                   "node": p["spec"].get("nodeName"),
                   "ready": ready}
    return out


def task_nodes(tasks, since="30m"):
    """task name -> {worker_ip, worker_pod, node} based on the latest resume event."""
    by_ip = worker_map()
    logs = _run(["-n", "ax-system", "logs", "deploy/ax-server",
                 "--since=" + since, "--tail=10000"])
    latest = {}
    for line in logs.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        name = e.get("name")
        if name not in tasks or e.get("msg") != "task successfully resumed":
            continue
        ip = (e.get("workerIP") or "").split(":")[0]
        if not ip:
            continue
        latest[name] = {"worker_ip": ip,
                        "worker_pod": by_ip.get(ip, {}).get("pod"),
                        "node": by_ip.get(ip, {}).get("node")}
    for t in tasks:
        latest.setdefault(t, {"worker_ip": None, "worker_pod": None, "node": None})
    return latest


def check_layout(placement, layout):
    """Return (valid, reason). local => all tasks on one node; split => exactly two nodes."""
    nodes = [v.get("node") for v in placement.values()]
    if not nodes or any(n is None for n in nodes):
        return False, "placement unresolved for: %s" % [
            k for k, v in placement.items() if not v.get("node")]
    distinct = sorted(set(nodes))
    if layout == "local":
        ok = len(distinct) == 1
        return ok, "tasks on %s" % distinct
    if layout == "split":
        ok = len(distinct) == len(nodes) == 2
        return ok, "tasks on %s" % distinct
    return False, "unknown layout"
