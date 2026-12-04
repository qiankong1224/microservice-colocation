#!/usr/bin/env python3
"""Co-location experiment with three mock-LLM agents as plain pods.

Layouts: same  = all three pods on node1
         split = a,b on node1 and c on node2
Agents talk over the pod network via per-role ClusterIP services, so the only
difference between layouts is whether the peer is local or remote.
"""
import argparse
import json
import subprocess
import time
import uuid
from pathlib import Path

KC = ["kubectl", "--kubeconfig=/etc/kubernetes/admin.conf"]
IMG = ("docker.io/library/python:3.12-slim@sha256:"
       "5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016")
PORTS = {"a": 9200, "b": 9201, "c": 9202}
NS = None  # selected only by main, never a shared fixed namespace


def k(*args, timeout=120, check=True):
    p = subprocess.run(KC + list(args), capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        raise SystemExit("kubectl %s failed: %s %s" % (" ".join(args), p.stdout, p.stderr))
    return (p.stdout + p.stderr).strip()


def apply(obj):
    p = subprocess.run(KC + ["apply", "-f", "-"], input=json.dumps(obj),
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise SystemExit("apply failed: %s %s" % (p.stdout, p.stderr))
    return (p.stdout + p.stderr).strip()


def configmap(agent_src):
    return {"apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": "agent-code", "namespace": NS},
            "data": {"agent.py": open(agent_src).read()}}


def pod(role, node, llm_ms=25):
    nxt = {"a": "http://agent-b:9201", "b": "http://agent-c:9202", "c": ""}
    return {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": "agent-" + role, "namespace": NS,
                     "labels": {"app": "agent", "role": role}},
        "spec": {
            "nodeSelector": {"cloudlab-node": node},
            "containers": [{
                "name": "agent",
                "image": IMG,
                "imagePullPolicy": "IfNotPresent",
                "command": ["python3", "/code/agent.py",
                            "--role", role, "--port", str(PORTS[role]),
                            "--next", nxt[role],
                            "--llm-ms", str(llm_ms), "--rounds", "60", "--payload-kb", "32"],
                "ports": [{"containerPort": PORTS[role]}],
                "resources": {"requests": {"cpu": "500m", "memory": "256Mi"}},
                "volumeMounts": [{"name": "code", "mountPath": "/code"}],
            }],
            "volumes": [{"name": "code", "configMap": {"name": "agent-code"}}],
        },
    }


def service(role):
    return {"apiVersion": "v1", "kind": "Service",
            "metadata": {"name": "agent-" + role, "namespace": NS},
            "spec": {"selector": {"app": "agent", "role": role},
                     "ports": [{"port": PORTS[role], "targetPort": PORTS[role]}]}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--layout", choices=["same", "split"], required=True)
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--llm-ms", type=int, default=25)
    ap.add_argument("--payload-kb", type=int, default=32)
    ap.add_argument("--agent-src", default=str(Path(__file__).with_name("agent.py")))
    ap.add_argument("--context", required=True)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--out", default="/tmp/pods-result.json")
    args = ap.parse_args()

    global NS, KC
    NS = "coloc-pods-" + uuid.uuid4().hex[:12]
    KC += ["--context", args.context]
    k("create", "namespace", NS)
    try:
        experiment(args)
    finally:
        if not args.keep:
            k("delete", "namespace", NS, "--wait=false")


def experiment(args):

    nodes = {"a": "node1", "b": "node1",
             "c": "node1" if args.layout == "same" else "node2"}
    apply(configmap(args.agent_src))
    for role in ("a", "b", "c"):
        apply(service(role))

    results = []
    for rep in range(args.reps):
        k("delete", "pod", "agent-a", "agent-b", "agent-c", "-n", NS,
          "--ignore-not-found")
        for role in ("a", "b", "c"):
            apply(pod(role, nodes[role], args.llm_ms))
        k("wait", "--for=condition=Ready", "pod", "agent-a", "agent-b", "agent-c",
          "-n", NS, "--timeout=180s", check=True)
        actual = json.loads(k("get", "pods", "-n", NS, "-o", "json"))["items"]
        actual_nodes = {p["metadata"]["name"].removeprefix("agent-"): p["spec"]["nodeName"] for p in actual}
        if actual_nodes != nodes:
            raise RuntimeError("Pod placement differs from requested layout")
        time.sleep(2)
        trigger = ("import json,urllib.request;d=json.dumps({'rounds':%d,'payload_kb':%d}).encode();"
                   "r=urllib.request.Request('http://127.0.0.1:%d/start',data=d,"
                   "headers={'Content-Type':'application/json'});"
                   "print(urllib.request.urlopen(r,timeout=600).read().decode())"
                   % (args.rounds, args.payload_kb, PORTS["a"]))
        out = k("exec", "-n", NS, "agent-a", "--", "python3", "-c", trigger, timeout=700)
        line = [l for l in out.splitlines() if l.strip().startswith("{")]
        rec = {"layout": args.layout, "rep": rep, "nodes": nodes, "rounds": args.rounds,
               "llm_ms": args.llm_ms, "payload_kb": args.payload_kb}
        if line:
            rec.update(json.loads(line[-1]))
        else:
            raise RuntimeError("Missing Pod agent result")
        print("RESULT", json.dumps(rec), flush=True)
        results.append(rec)

    with open(args.out, "w") as f:
        json.dump(results, f, indent=2)
    if not args.keep:
        k("delete", "pod", "agent-a", "agent-b", "agent-c", "-n", NS,
          "--ignore-not-found")
    print("WROTE", args.out)


if __name__ == "__main__":
    main()
