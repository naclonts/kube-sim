"""Integration tests for FastAPI REST routes, GZip/CORS middleware, and WebSocket stream."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.demo_generator import generate_synthetic_cluster, make_scenario_node
from app.main import create_app
from app.schemas import ClusterSnapshot, HealthResponse, ScenariosResponse, WorkloadDiagnosis
from app.state_manager import ClusterStateManager


def test_rest_endpoints_gzip_cors_and_wire_contract() -> None:
    mgr = ClusterStateManager(enable_background_loops=False)
    nodes, pods = generate_synthetic_cluster("default-500", override_node_count=80)
    mgr.load_raw_cluster_state(nodes, pods, cluster_connected=True, active_preset="default-500")

    app = create_app(state_manager=mgr)
    with TestClient(app) as client:
        # 1. Health endpoint + CORS header
        r_health = client.get("/api/health", headers={"Origin": "http://127.0.0.1:5173"})
        assert r_health.status_code == 200
        assert r_health.headers.get("access-control-allow-origin") == "*"
        health = HealthResponse.model_validate(r_health.json())
        assert health.status == "ok"
        assert health.clusterConnected is True
        assert health.nodeCount == 80
        assert health.activePreset == "default-500"

        # 2. Snapshot endpoint + GZip compression + schema conformance
        r_snap = client.get("/api/snapshot", headers={"Accept-Encoding": "gzip"})
        assert r_snap.status_code == 200
        snap = ClusterSnapshot.model_validate(r_snap.json())
        assert len(snap.nodes) == 80
        # Deterministic node sort: (spine, rack, name)
        sort_keys = [(n.spine, n.rack, n.name) for n in snap.nodes]
        assert sort_keys == sorted(sort_keys)
        # Deterministic workload sort: Unschedulable -> Pending -> Running
        phase_rank = {"Unschedulable": 0, "Pending": 1, "Running": 2}
        wl_ranks = [phase_rank[w.phase] for w in snap.workloads]
        assert wl_ranks == sorted(wl_ranks)
        # Pod list is uncapped: every pod of a workload is listed
        assert all(len(w.pods) <= w.totalPods for w in snap.workloads)
        assert any(len(w.pods) > 0 for w in snap.workloads)
        # Metrics invariants
        assert sum(snap.metrics.unschedulableByCategory.values()) == snap.metrics.unschedulablePods
        assert snap.metrics.expectedFragmentedGpus >= snap.metrics.strandedGpus

        # 3. Scenarios endpoint + validation error handling
        r_scen = client.get("/api/scenarios")
        assert r_scen.status_code == 200
        scen = ScenariosResponse.model_validate(r_scen.json())
        assert [p.presetId for p in scen.presets] == [
            "empty",
            "default-500",
            "fragmented-hotspot",
            "stress-2500",
            "stress-5000",
        ]

        r_bad_preset = client.post("/api/scenarios/nonexistent-preset/apply")
        assert r_bad_preset.status_code == 400

        # 4. Diagnose endpoint (valid & 404)
        r_diag = client.get("/api/diagnose/wl-unsched-frag-h100")
        assert r_diag.status_code == 200
        diag = WorkloadDiagnosis.model_validate(r_diag.json())
        assert diag.workloadId == "wl-unsched-frag-h100"
        assert diag.failureCategory == "FRAGMENTED_GPU"
        assert len(diag.nodeEvaluations) == 80

        r_diag_404 = client.get("/api/diagnose/does-not-exist")
        assert r_diag_404.status_code == 404


def test_websocket_initial_snapshot_and_tick_frames() -> None:
    mgr = ClusterStateManager(enable_background_loops=False)
    nodes, pods = generate_synthetic_cluster("default-500", override_node_count=40)
    mgr.load_raw_cluster_state(nodes, pods, cluster_connected=True, active_preset="default-500")

    app = create_app(state_manager=mgr)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/stream") as ws:
            first_msg = json.loads(ws.receive_text())
            assert first_msg["type"] == "snapshot"
            snap = ClusterSnapshot.model_validate(first_msg["snapshot"])
            assert len(snap.nodes) == 40

            # Verify serialized tick structure matches NodeUtilTuple contract
            sim_res, metrics = mgr.step_simulation(dt=1.0)
            tick_json = mgr._serialize_tick_message(sim_res, metrics)
            tick_msg = json.loads(tick_json)
            assert tick_msg["type"] == "tick"
            assert len(tick_msg["nodeUtils"]) == 40
            first_tuple = tick_msg["nodeUtils"][0]
            assert len(first_tuple) == 5
            node_name, cpu_pct, ram_pct, comp_pcts, vram_pcts = first_tuple
            assert isinstance(node_name, str)
            assert 0.0 <= cpu_pct <= 100.0
            assert 0.0 <= ram_pct <= 100.0
            assert len(comp_pcts) == len(snap.nodes[0].gpuLines)
            assert len(vram_pcts) == len(snap.nodes[0].gpuLines)


def test_resilient_disconnected_startup_and_graceful_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBECONFIG", "/tmp/nonexistent-kube-sim-kubeconfig-test")
    monkeypatch.setenv("KUBE_SIM_DEMO_MODE", "0")

    mgr = ClusterStateManager(enable_background_loops=False)
    app = create_app(state_manager=mgr)
    with TestClient(app) as client:
        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        body = r_health.json()
        assert body["clusterConnected"] is False
        assert body["nodeCount"] == 0

        # Both /apply and direct /{preset_id} degrade gracefully with HTTP 503 when disconnected
        r_seed_1 = client.post("/api/scenarios/default-500/apply")
        assert r_seed_1.status_code == 503
        r_seed_2 = client.post("/api/scenarios/default-500")
        assert r_seed_2.status_code == 503


def test_empty_scenario_node_edits_and_import_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBE_SIM_DEMO_MODE", "only")
    mgr = ClusterStateManager(enable_background_loops=False)
    with TestClient(create_app(mgr)) as client:
        with client.websocket_connect("/ws/stream") as ws:
            assert json.loads(ws.receive_text())["type"] == "snapshot"
            assert client.post("/api/scenarios/empty/apply").status_code == 200
            assert json.loads(ws.receive_text())["seedingInProgress"]
            assert not json.loads(ws.receive_text())["seedingInProgress"]
            empty = json.loads(ws.receive_text())["snapshot"]
            assert empty["activePreset"] == "empty"
            assert empty["nodes"] == empty["workloads"] == []
            assert empty["metrics"]["nodeCount"] == 0

        assert client.post("/api/nodes", json={"name": "Bad Name", "type": "cpu-standard"}).status_code == 422
        created = client.post("/api/nodes", json={"name": "dev-01", "type": "h100-whole"})
        assert created.status_code == 200
        snapshot = created.json()
        assert snapshot["activePreset"] is None
        assert snapshot["metrics"]["nodeCount"] == 1
        assert snapshot["nodes"][0]["simulatorManaged"]
        assert snapshot["nodes"][0]["freeWholeGpus"] == 8
        assert client.post("/api/nodes", json={"name": "dev-01", "type": "cpu-standard"}).status_code == 409

        exported = client.get("/api/scenarios/export")
        assert exported.status_code == 200
        saved = exported.json()

        malformed = {**saved, "nodes": [saved["nodes"][0], saved["nodes"][0]]}
        assert client.post("/api/scenarios/import", json=malformed).status_code == 422
        assert client.get("/api/snapshot").json()["metrics"]["nodeCount"] == 1

        removed = client.delete("/api/nodes/dev-01")
        assert removed.status_code == 200
        assert removed.json()["nodes"] == []
        restored = client.post("/api/scenarios/import", json=saved)
        assert restored.status_code == 200
        assert restored.json()["nodes"] == snapshot["nodes"]


def test_scenario_round_trip_preserves_workloads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBE_SIM_DEMO_MODE", "only")
    mgr = ClusterStateManager(enable_background_loops=False)
    nodes, pods = generate_synthetic_cluster("default-500", override_node_count=40)
    original = mgr.load_raw_cluster_state(nodes, pods, cluster_connected=False)
    with TestClient(create_app(mgr)) as client:
        saved = client.get("/api/scenarios/export").json()
        assert len(saved["nodes"]) == 40
        assert len(saved["pods"]) == original.metrics.runningPods + original.metrics.pendingPods + original.metrics.unschedulablePods
        node_name = original.nodes[0].name
        removed = client.delete(f"/api/nodes/{node_name}").json()
        assert all(
            pod["nodeName"] != node_name
            for workload in removed["workloads"]
            for pod in workload["pods"]
        )
        restored = client.post("/api/scenarios/import", json=saved)
        assert restored.status_code == 200
        assert restored.json()["workloads"] == [workload.model_dump() for workload in original.workloads]


@pytest.mark.asyncio
async def test_demo_mode_scenario_switching_and_k8s_watch_410_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from collections.abc import AsyncIterator
    from typing import Any

    from app.demo_generator import _make_raw_node
    from app.k8s_client import WatchExpiredError

    # 1. Demo mode preset apply (default-500 -> fragmented-hotspot)
    monkeypatch.setenv("KUBE_SIM_DEMO_MODE", "only")
    mgr = ClusterStateManager(enable_background_loops=False)
    default_snap = mgr.get_snapshot()
    assert default_snap.nodeCount if hasattr(default_snap, "nodeCount") else len(default_snap.nodes) == 500
    assert default_snap.activePreset == "default-500"

    apply_resp = await mgr.apply_scenario("fragmented-hotspot")
    assert apply_resp.seedingInProgress is True
    if mgr._seed_task is not None:
        await mgr._seed_task

    hotspot_snap = mgr.get_snapshot()
    assert hotspot_snap.activePreset == "fragmented-hotspot"
    assert hotspot_snap.metrics.idleHoardedGpus > default_snap.metrics.idleHoardedGpus

    # 2. Verify K8s watch loop handles 410 Gone (WatchExpiredError), re-lists, and processes ADDED/DELETED
    class FakeK8sClient:
        def __init__(self) -> None:
            self.list_calls = 0
            self.watch_calls = 0

        async def list_collection(self, path: str) -> tuple[list[dict[str, Any]], str]:
            self.list_calls += 1
            n1 = _make_raw_node(
                name="watch-node-1",
                spine="spine-00",
                rack="rack-s00-r00",
                node_pool="h100-whole",
                network_tier="infiniband-ndr",
                cpu="192",
                memory="1536Gi",
                gpu_product="NVIDIA-H100-80GB",
                gpu_memory="81920",
                gpu_count=8,
                gpu_mode="whole",
                mig_strategy="none",
                nvlink_domain_size=8,
                hourly_cost="32.80",
                ext_resources={"nvidia.com/gpu": "8"},
            )
            return [n1], "101"

        async def watch_collection(
            self, path: str, rv: str, field_selector: str | None = None
        ) -> AsyncIterator[tuple[str, dict[str, Any], str]]:
            self.watch_calls += 1
            if self.watch_calls == 1:
                raise WatchExpiredError("410 Gone")
            n2 = _make_raw_node(
                name="watch-node-2",
                spine="spine-00",
                rack="rack-s00-r01",
                node_pool="cpu-standard",
                network_tier="eth-100g",
                cpu="128",
                memory="512Gi",
                gpu_product="NONE",
                gpu_memory="0",
                gpu_count=0,
                gpu_mode="none",
                mig_strategy="none",
                nvlink_domain_size=0,
                hourly_cost="1.80",
                ext_resources={},
            )
            yield ("BOOKMARK", {"metadata": {"resourceVersion": "102"}}, "102")
            yield ("ADDED", n2, "103")
            mgr._stop_event.set()

    mgr._raw_nodes.clear()
    mgr._stop_event.clear()
    fake_client = FakeK8sClient()
    await mgr._watch_resource_loop(
        fake_client, "/api/v1/nodes", "99", target_store=mgr._raw_nodes  # type: ignore[arg-type]
    )
    assert fake_client.list_calls == 1
    assert set(mgr._raw_nodes.keys()) == {"watch-node-1", "watch-node-2"}
    await asyncio.sleep(0)


async def test_suspended_kueue_jobset_appears_before_pods() -> None:
    import yaml
    from httpx import ASGITransport, AsyncClient

    mgr = ClusterStateManager(enable_background_loops=False)
    node = make_scenario_node("test-h100", "h100-whole")
    job_name = "queued-training"
    template = {
        "metadata": {"annotations": {"kueue.x-k8s.io/podset-required-topology": "kube-sim.io/spine"}},
        "spec": {
            "nodeSelector": {"kube-sim.io/node-pool": "h100-whole"},
            "tolerations": [{"operator": "Exists"}],
            "containers": [{
                "name": "gpu", "resources": {"requests": {"nvidia.com/gpu": "2", "cpu": "4", "memory": "8Gi"}},
            }],
        },
    }
    scheduling_resources = {
        "jobsets": [{
            "metadata": {"name": job_name, "uid": "jobset-uid", "namespace": "kube-sim-workloads",
                         "labels": {"kueue.x-k8s.io/queue-name": "lq-training"}},
            "spec": {
                "suspend": True,
                "replicatedJobs": [{"name": "workers", "replicas": 2,
                                    "template": {"spec": {"parallelism": 2, "template": template}}}],
            },
        }],
        "admissions": [{
            "metadata": {"name": "kueue-workload", "namespace": "kube-sim-workloads", "ownerReferences": [
                {"uid": "jobset-uid", "name": job_name, "kind": "JobSet"},
            ]},
            "spec": {"queueName": "lq-training", "podSets": [{"name": "workers", "count": 4}]},
            "status": {"conditions": [{
                "type": "QuotaReserved", "status": "False", "reason": "Pending",
                "lastTransitionTime": "2026-01-01T00:00:00Z",
                "message": "insufficient quota for nvidia.com/gpu in flavor rf-a100-mig",
            }]},
        }],
        "localqueues": [{"metadata": {"name": "lq-training"}, "spec": {"clusterQueue": "cq-training"}}],
        "queues": [{
            "metadata": {"name": "cq-training"},
            "spec": {"cohortName": "gpu-fleet", "resourceGroups": [{
                "flavors": [{"name": "rf-h100-whole", "resources": [
                    {"name": "nvidia.com/gpu", "nominalQuota": "8"},
                ]}],
            }]},
            "status": {"pendingWorkloads": 1, "flavorsUsage": [{"resources": [
                {"name": "nvidia.com/gpu", "total": "4", "borrowed": "1"},
            ]}]},
        }],
        "flavors": [{"metadata": {"name": "rf-h100-whole"}, "spec": {"nodeLabels": {
            "kube-sim.io/node-pool": "h100-whole",
        }}}],
    }
    nodes = {node["metadata"]["name"]: node}
    mgr.load_raw_cluster_state(nodes, {}, scheduling_resources=scheduling_resources)
    app = create_app(mgr)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            snapshot = (await client.get("/api/snapshot")).json()
            assert snapshot["activeStrategy"] == "kueue"
            workload, = snapshot["workloads"]
            assert workload["controllerKind"] == "JobSet"
            assert workload["admissionStatus"] == "QuotaQueued"
            assert workload["pendingPods"] == 4
            assert workload["pods"] == []
            assert workload["perPodGpuRequest"] == 2
            details = workload["schedulingDetails"]
            assert details["conditions"] == [{
                "type": "QuotaReserved", "status": "False", "reason": "Pending",
                "message": workload["schedulerMessage"],
            }]
            assert "insufficient quota" in details["conditions"][0]["message"]
            assert details["assignments"] == []
            assert [(item["kind"], item["name"]) for item in details["objects"]] == [
                ("JobSet", job_name), ("Workload", "kueue-workload"),
                ("LocalQueue", "lq-training"), ("ClusterQueue", "cq-training"),
            ]
            queue, = snapshot["queues"]
            assert queue["pendingWorkloads"] == 1
            assert queue["quotaGpuAllocated"] == 4
            assert queue["borrowedGpu"] == 1
            assert (await client.get("/api/health")).json()["podCount"] == 0

            diagnosis = (await client.get(f"/api/diagnose/{job_name}")).json()
            assert diagnosis["failureCategory"] == "QUOTA_QUEUED"
            assert diagnosis["fitNodeCount"] == 1
            manifest = (await client.get(f"/api/yaml/workload/{job_name}")).json()
            assert [doc["kind"] for doc in yaml.safe_load_all(manifest["yaml"])] == [
                "JobSet", "Workload", "LocalQueue",
            ]

            related_path = f"/api/yaml/workload/{job_name}/related"
            params = {"api_version": "kueue.x-k8s.io/v1beta2", "kind": "Workload", "name": "kueue-workload"}
            response = await client.get(related_path, params=params)
            assert response.status_code == 200
            doc = yaml.safe_load(response.json()["yaml"])
            assert doc["apiVersion"] == params["api_version"]
            assert doc["metadata"]["name"] == params["name"]
            assert doc["status"]["conditions"][0]["status"] == "False"
            assert (await client.get(related_path, params={**params, "api_version": "scheduling.k8s.io/v1alpha2"})).status_code == 404

            scheduling_resources["admissions"][0]["status"] = {
                "conditions": [{"type": "Admitted", "status": "True"}],
                "admission": {"clusterQueue": "cq-training", "podSetAssignments": [{
                    "name": "workers",
                    "flavors": {"nvidia.com/gpu": "rf-h100-whole"},
                    "topologyAssignment": {
                        "levels": ["topology.kubernetes.io/rack", "kubernetes.io/hostname"],
                        "slices": [{
                            "domainCount": 2,
                            "podCounts": {"universal": 2},
                            "valuesPerLevel": [
                                {"universal": "rack-1"},
                                {"individual": {"prefix": "node-", "roots": ["1", "2"], "suffix": "-gpu"}},
                            ],
                        }],
                    },
                }]},
            }
            mgr.load_raw_cluster_state(nodes, {}, scheduling_resources=scheduling_resources)
            workload, = (await client.get("/api/snapshot")).json()["workloads"]
            assert workload["admissionStatus"] == "Admitted"
            assignment, = workload["schedulingDetails"]["assignments"]
            assert assignment["flavors"] == {"nvidia.com/gpu": "rf-h100-whole"}
            assert assignment["topologyDomains"] == [
                {"count": 2, "values": ["rack-1", "node-1-gpu"]},
                {"count": 2, "values": ["rack-1", "node-2-gpu"]},
            ]
            params = {**params, "kind": "ResourceFlavor", "name": "rf-h100-whole"}
            response = await client.get(related_path, params=params)
            assert response.status_code == 200
            assert yaml.safe_load(response.json()["yaml"])["spec"]["nodeLabels"] == {
                "kube-sim.io/node-pool": "h100-whole",
            }


@pytest.mark.parametrize("delete_during_list", [False, True])
async def test_snapshot_refresh_drops_deleted_job(delete_during_list: bool) -> None:
    from collections.abc import AsyncIterator

    from httpx import ASGITransport, AsyncClient

    from app.scheduling import RESOURCES

    mgr = ClusterStateManager(enable_background_loops=False)
    job = {"metadata": {"name": "deleted-job", "uid": "job-uid"}, "spec": {"suspend": True}}
    mgr.load_raw_cluster_state({}, {}, scheduling_resources={"jobs": [job]})
    assert [w.workloadId for w in mgr.get_snapshot().workloads] == ["deleted-job"]

    class FakeClient:
        async def request(self, method: str, path: str, **kwargs: object) -> None:
            return None

        async def watch_collection(self, path: str, rv: str) -> AsyncIterator[tuple[str, dict, str]]:
            yield "DELETED", job, "102"
            mgr._stop_event.set()

        async def list_collection(self, path: str) -> tuple[list[dict], str]:
            if path == RESOURCES["jobs"][0] and delete_during_list:
                await mgr._watch_resource_loop(self, path, "101", target_store=mgr._scheduling_resources["jobs"])
                return [job], "101"
            return [], "102"

    mgr._k8s_client = FakeClient()
    app = create_app(mgr)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/snapshot")
            response.raise_for_status()
            assert response.json()["workloads"] == []
