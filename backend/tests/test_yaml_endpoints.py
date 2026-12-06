from __future__ import annotations

import copy
from typing import Any

import httpx
import yaml
from fastapi.testclient import TestClient

from app.demo_generator import generate_synthetic_cluster
from app.k8s_parser import parse_k8s_pod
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
        wl_body = YamlManifestResponse.model_validate(r.json())
        assert wl_body.kind == "Workload"
        assert wl_body.name == "wl-unsched-frag-h100"
        assert "kube-sim.io/v1alpha1" not in wl_body.yaml
        assert "gangScheduling" not in wl_body.yaml
        assert "spec.gangScheduling" not in wl_body.highlights
        docs = list(yaml.safe_load_all(wl_body.yaml))
        assert len(docs) > 0
        assert all(d["kind"] == "Pod" and d["apiVersion"] == "v1" for d in docs)
        names = [d["metadata"]["name"] for d in docs]
        assert names == sorted(names)


def test_workload_owner_reference_resolution_and_grouping() -> None:
    nodes, _ = generate_synthetic_cluster("default-500", override_node_count=12)
    node_name = next(iter(nodes))

    def _make_replica_pod(suffix: str) -> dict[str, Any]:
        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": f"llama-infer-7f8c9d6b5-{suffix}",
                "namespace": "kube-sim-workloads",
                "labels": {"app": "llama-infer", "pod-template-hash": "7f8c9d6b5"},
                "ownerReferences": [
                    {
                        "apiVersion": "apps/v1",
                        "kind": "ReplicaSet",
                        "name": "llama-infer-7f8c9d6b5",
                        "controller": True,
                    }
                ],
                "managedFields": [{"manager": "kube-controller-manager"}],
            },
            "spec": {
                "nodeName": node_name,
                "containers": [
                    {
                        "name": "vllm",
                        "resources": {"requests": {"cpu": "4", "memory": "16Gi"}},
                    }
                ],
            },
            "status": {"phase": "Running"},
        }

    pod_b = _make_replica_pod("zzzzz")
    pod_a = _make_replica_pod("aaaaa")
    job_pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": "nightly-eval-x9k2p",
            "namespace": "kube-sim-workloads",
            "ownerReferences": [
                {"apiVersion": "batch/v1", "kind": "Job", "name": "nightly-eval", "controller": True}
            ],
        },
        "spec": {"containers": [{"name": "eval", "resources": {"requests": {"cpu": "2"}}}]},
        "status": {"phase": "Pending"},
    }

    parsed_a = parse_k8s_pod(pod_a)
    parsed_job = parse_k8s_pod(job_pod)
    assert parsed_a is not None and parsed_a.workload_id == "llama-infer"
    assert parsed_job is not None and parsed_job.workload_id == "nightly-eval"

    raw_pods = {
        pod_b["metadata"]["name"]: pod_b,
        pod_a["metadata"]["name"]: pod_a,
        job_pod["metadata"]["name"]: job_pod,
    }
    mgr = ClusterStateManager(enable_background_loops=False)
    snap = mgr.load_raw_cluster_state(nodes, raw_pods, cluster_connected=True, active_preset=None)
    wl_ids = {w.workloadId: w for w in snap.workloads}
    assert "llama-infer" in wl_ids and wl_ids["llama-infer"].totalPods == 2
    assert "nightly-eval" in wl_ids and wl_ids["nightly-eval"].totalPods == 1

    rs_manifest: dict[str, Any] = {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "metadata": {
            "name": "llama-infer-7f8c9d6b5",
            "namespace": "kube-sim-workloads",
            "labels": {"app": "llama-infer", "pod-template-hash": "7f8c9d6b5"},
            "ownerReferences": [
                {
                    "apiVersion": "apps/v1",
                    "kind": "Deployment",
                    "name": "llama-infer",
                    "controller": True,
                }
            ],
            "managedFields": [{"manager": "deployment-controller"}],
        },
        "spec": {"replicas": 2, "template": {"metadata": {"labels": {"app": "llama-infer"}}}},
    }
    deploy_manifest: dict[str, Any] = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "llama-infer",
            "namespace": "kube-sim-workloads",
            "labels": {"app": "llama-infer"},
            "managedFields": [{"manager": "kubectl-client-side-apply"}],
        },
        "spec": {
            "replicas": 2,
            "template": {
                "metadata": {"labels": {"app": "llama-infer"}},
                "spec": {"containers": [{"name": "vllm"}]},
            },
        },
    }

    class _FakeK8sClient:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.paths: list[str] = []

        async def request(
            self, method: str, path: str, *, allow_not_found: bool = False, **_: Any
        ) -> dict[str, Any] | None:
            assert method == "GET" and allow_not_found is True
            self.paths.append(path)
            if self.fail:
                raise httpx.ConnectError("apiserver unreachable")
            table = {
                "/apis/apps/v1/namespaces/kube-sim-workloads/replicasets/llama-infer-7f8c9d6b5": rs_manifest,
                "/apis/apps/v1/namespaces/kube-sim-workloads/deployments/llama-infer": deploy_manifest,
            }
            return copy.deepcopy(table.get(path))

    fake_client = _FakeK8sClient()
    mgr._k8s_client = fake_client  # type: ignore[assignment]

    with TestClient(create_app(state_manager=mgr)) as client:
        r = client.get("/api/yaml/workload/llama-infer")
        assert r.status_code == 200
        body = YamlManifestResponse.model_validate(r.json())
        assert "kube-sim.io/v1alpha1" not in body.yaml
        assert "spec.gangScheduling" not in body.highlights
        assert "spec.replicas" in body.highlights
        assert "spec.template" in body.highlights

        docs = list(yaml.safe_load_all(body.yaml))
        assert [d["kind"] for d in docs] == ["Deployment", "ReplicaSet", "Pod", "Pod"]
        assert [d["metadata"]["name"] for d in docs] == [
            "llama-infer",
            "llama-infer-7f8c9d6b5",
            "llama-infer-7f8c9d6b5-aaaaa",
            "llama-infer-7f8c9d6b5-zzzzz",
        ]
        assert all("managedFields" not in d["metadata"] for d in docs)

        r_mf = client.get("/api/yaml/workload/llama-infer?include_managed_fields=true")
        docs_mf = list(yaml.safe_load_all(r_mf.json()["yaml"]))
        assert all("managedFields" in d["metadata"] for d in docs_mf)

        # Missing owner (404 -> None) or apiserver HTTPError degrades cleanly to Pod manifests
        r_job = client.get("/api/yaml/workload/nightly-eval")
        assert r_job.status_code == 200
        job_docs = list(yaml.safe_load_all(r_job.json()["yaml"]))
        assert [d["kind"] for d in job_docs] == ["Pod"]

        fake_client.fail = True
        r_degraded = client.get("/api/yaml/workload/llama-infer")
        assert r_degraded.status_code == 200
        degraded_docs = list(yaml.safe_load_all(r_degraded.json()["yaml"]))
        assert [d["kind"] for d in degraded_docs] == ["Pod", "Pod"]


def test_yaml_unknown_ids_404() -> None:
    client, *_ = _client()
    with client:
        for kind in ("node", "pod", "workload"):
            assert client.get(f"/api/yaml/{kind}/does-not-exist").status_code == 404
