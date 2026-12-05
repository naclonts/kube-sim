from __future__ import annotations

import copy

import yaml
from fastapi.testclient import TestClient

from app.demo_generator import generate_synthetic_cluster
from app.main import create_app
from app.schemas import ClusterSnapshot, YamlManifestResponse
from app.state_manager import ClusterStateManager


def _client() -> tuple[TestClient, ClusterStateManager, dict, dict]:
    mgr = ClusterStateManager(enable_background_loops=False)
    nodes, pods = generate_synthetic_cluster("default-500", override_node_count=80)
    mgr.load_raw_cluster_state(nodes, pods, cluster_connected=True, active_preset="default-500")
    return TestClient(create_app(state_manager=mgr)), mgr, nodes, pods


def test_workload_pods_not_truncated() -> None:
    client, _, _, pods = _client()
    with client:
        snap = ClusterSnapshot.model_validate(client.get("/api/snapshot").json())
    biggest = max(len(w.pods) for w in snap.workloads)
    assert biggest > 0
    assert sum(len(w.pods) for w in snap.workloads) <= len(pods)


def test_node_pod_workload_yaml_and_managed_fields() -> None:
    client, mgr, nodes, pods = _client()
    node_name = next(iter(nodes))
    # inject managedFields to verify stripping
    mgr._raw_nodes[node_name].setdefault("metadata", {})["managedFields"] = [{"manager": "x"}]
    before = copy.deepcopy(mgr._raw_nodes[node_name])
    pod_name = next(iter(pods))
    mgr._raw_pods[pod_name].setdefault("metadata", {})["managedFields"] = [{"manager": "x"}]
    with client:
        r = client.get(f"/api/yaml/node/{node_name}")
        assert r.status_code == 200
        body = YamlManifestResponse.model_validate(r.json())
        assert body.kind == "Node" and body.name == node_name
        doc = yaml.safe_load(body.yaml)
        assert list(doc)[:2] == ["apiVersion", "kind"]
        assert "managedFields" not in doc["metadata"]
        assert "status.allocatable" in body.highlights

        r = client.get(f"/api/yaml/node/{node_name}?include_managed_fields=true")
        assert "managedFields" in yaml.safe_load(r.json()["yaml"])["metadata"]
        assert mgr._raw_nodes[node_name] == before  # never mutated

        r = client.get(f"/api/yaml/pod/{pod_name}")
        assert r.status_code == 200
        pod_doc = yaml.safe_load(r.json()["yaml"])
        assert pod_doc["kind"] == "Pod"
        assert "managedFields" not in pod_doc["metadata"]
        assert "spec.containers" in r.json()["highlights"]

        r = client.get("/api/yaml/workload/wl-unsched-frag-h100")
        assert r.status_code == 200
        docs = list(yaml.safe_load_all(r.json()["yaml"]))
        assert docs[0]["kind"] == "Workload"
        assert docs[0]["apiVersion"] == "kube-sim.io/v1alpha1"
        assert docs[0]["status"]["desiredPods"] >= len(docs) - 1
        assert all(d["kind"] == "Pod" for d in docs[1:])
        assert "spec.gangScheduling" in r.json()["highlights"]


def test_yaml_unknown_ids_404() -> None:
    client, *_ = _client()
    with client:
        for kind in ("node", "pod", "workload"):
            assert client.get(f"/api/yaml/{kind}/does-not-exist").status_code == 404
