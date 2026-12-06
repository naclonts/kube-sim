"""Central cluster state manager: K8s watch sync, 500ms debounce, 1 Hz tick, and WS broadcast."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import defaultdict
from typing import Any

import orjson
from fastapi import HTTPException, WebSocket
from httpx import HTTPError, HTTPStatusError

from app import scenario_cluster, workload_creation
from app.config import (
    SCENARIO_PRESETS,
    SEED_SCRIPT_PATH,
    VALID_PRESET_IDS,
    WORKLOAD_NAMESPACE,
    get_demo_mode,
    resolve_kubeconfig_path,
)
from app.demo_generator import generate_synthetic_cluster, make_scenario_node
from app.diagnostics import (
    ClusterDiagnosticIndex,
    build_workloads_and_diagnoses,
    diagnose_workload,
)
from app.k8s_client import AsyncK8sClient, WatchExpiredError
from app.k8s_parser import ParsedNode, ParsedPod, parse_k8s_node, parse_k8s_pod
from app.manifests import render_node, render_pod, render_scheduling_object, render_workload
from app.metrics import (
    StaticClusterMetrics,
    compose_cluster_metrics,
    compute_static_cluster_metrics,
)
from app.scenario_files import (
    build_scenario_file,
    is_simulator_node,
    is_simulator_pod,
    validate_scenario_file,
)
from app.scheduling import (
    CONTROLLER_COLLECTIONS,
    QUEUE_LABEL,
    NATIVE_API,
    RESOURCES,
    STRATEGIES,
    WORKLOAD_LABEL,
    WorkloadScheduling,
    build_scheduling_state,
    object_labels,
    object_meta,
    resource_store,
    summarize_queues,
)
from app.schemas import (
    ClusterMetrics,
    ClusterSnapshot,
    HealthResponse,
    NodeSnapshot,
    ScenarioApplyRequest,
    ScenarioApplyResponse,
    ScenarioFile,
    ScenarioNodeCreate,
    ScenarioPresetInfo,
    ScenariosResponse,
    SchedulingStrategyId,
    ScoringProfileId,
    WorkloadDiagnosis,
    WorkloadCreated,
    WorkloadCreateRequest,
    WorkloadItem,
    WorkloadPreview,
    YamlManifestResponse,
)
from app.simulator import TickSimulationResult, VectorizedUtilizationSimulator
from app.slot_mapper import build_node_snapshot

logger = logging.getLogger("kube_sim.state")

_KIND_TO_PLURAL: dict[str, str] = {
    "ReplicationController": "replicationcontrollers",
    "ReplicaSet": "replicasets",
    "Deployment": "deployments",
    "StatefulSet": "statefulsets",
    "DaemonSet": "daemonsets",
    "Job": "jobs",
    "CronJob": "cronjobs",
    "PodGroup": "podgroups",
    "PyTorchJob": "pytorchjobs",
    "TFJob": "tfjobs",
    "MPIJob": "mpijobs",
    "RayJob": "rayjobs",
    "RayCluster": "rayclusters",
    "LeaderWorkerSet": "leaderworkersets",
    "JobSet": "jobsets",
}


def _owner_resource_path(api_version: str, kind: str, namespace: str, name: str) -> str:
    plural = _KIND_TO_PLURAL.get(kind)
    if plural is None:
        low = kind.lower()
        if low.endswith(("s", "x", "z", "ch", "sh")):
            plural = f"{low}es"
        elif low.endswith("y") and len(low) > 1 and low[-2] not in "aeiou":
            plural = f"{low[:-1]}ies"
        else:
            plural = f"{low}s"
    if "/" in api_version:
        return f"/apis/{api_version}/namespaces/{namespace}/{plural}/{name}"
    return f"/api/{api_version}/namespaces/{namespace}/{plural}/{name}"


def _extract_owner_refs(raw_obj: dict[str, Any], default_ns: str) -> list[tuple[str, str, str, str]]:
    meta = raw_obj.get("metadata") or {}
    ns = str(meta.get("namespace") or default_ns)
    refs = [r for r in (meta.get("ownerReferences") or []) if isinstance(r, dict)]
    refs.sort(key=lambda r: 0 if r.get("controller") is True else 1)
    out: list[tuple[str, str, str, str]] = []
    for ref in refs:
        api_version = str(ref.get("apiVersion") or "").strip()
        kind = str(ref.get("kind") or "").strip()
        name = str(ref.get("name") or "").strip()
        if api_version and kind and name:
            out.append((ns, api_version, kind, name))
    return out


def _now_ms() -> int:
    return int(time.time() * 1000)


class ClusterStateManager:
    """Coordinates live K8s watch state, vectorized 1 Hz simulation, diagnostics, and WebSockets."""

    def __init__(self, enable_background_loops: bool = True) -> None:
        self._enable_background_loops = enable_background_loops
        self._simulator = VectorizedUtilizationSimulator(seed=42)

        # Raw Kubernetes objects keyed by metadata.name
        self._raw_nodes: dict[str, dict[str, Any]] = {}
        self._raw_pods: dict[str, dict[str, Any]] = {}
        self._scheduling_resources: dict[str, dict[str, dict[str, Any]]] = {
            name: {} for name in RESOURCES
        }

        # Status flags
        self._cluster_connected: bool = False
        self._using_demo_data: bool = False
        self._active_preset: str | None = None
        self._active_strategy: SchedulingStrategyId = "kueue"
        self._scoring_profile: ScoringProfileId = "spread"
        self._last_applied_preset: str | None = None
        self._seeding_in_progress: bool = False
        self._last_seed_error: str | None = None
        self._seq: int = 0

        # Compiled structural state
        self._parsed_nodes_by_name: dict[str, ParsedNode] = {}
        self._node_rack_by_name: dict[str, str] = {}
        self._nodes: list[NodeSnapshot] = []
        self._workloads: list[WorkloadItem] = []
        self._workloads_by_id: dict[str, WorkloadItem] = {}
        self._workload_scheduling: dict[str, WorkloadScheduling] = {}
        self._wl_pods_lookup: dict[str, tuple[ParsedPod, list[ParsedPod]]] = {}
        self._diag_index = ClusterDiagnosticIndex([], {})
        self._static_metrics: StaticClusterMetrics | None = None
        self._latest_metrics: ClusterMetrics | None = None
        self._nodes_sim_synced: bool = True
        self._active_pod_count: int = 0

        # Async coordination
        self._dirty_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._bg_tasks: list[asyncio.Task[Any]] = []
        self._seed_task: asyncio.Task[Any] | None = None
        self._scenario_lock = asyncio.Lock()
        self._k8s_client: AsyncK8sClient | None = None
        self._ws_clients: set[WebSocket] = set()

        # Initialize empty compiled state (or demo fallback if enabled)
        demo_mode = get_demo_mode()
        if demo_mode in {"fallback", "only"}:
            self._load_demo_preset("default-500")
        self._compile_structural_state()

    async def start(self) -> None:
        """Launch K8s watcher, 500ms structural debounce compiler, and 1 Hz tick loops."""
        if not self._enable_background_loops:
            return
        self._stop_event.clear()
        self._bg_tasks = [
            asyncio.create_task(self._tick_loop(), name="kube-sim-tick-loop"),
            asyncio.create_task(self._debounce_rebuild_loop(), name="kube-sim-debounce-loop"),
        ]
        if get_demo_mode() != "only":
            self._bg_tasks.append(
                asyncio.create_task(self._k8s_supervisor_loop(), name="kube-sim-k8s-supervisor")
            )

    async def stop(self) -> None:
        """Cleanly cancel background tasks and close active WebSockets."""
        self._stop_event.set()
        for task in self._bg_tasks:
            task.cancel()
        if self._seed_task and not self._seed_task.done():
            self._seed_task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()

    def load_raw_cluster_state(
        self,
        raw_nodes: dict[str, dict[str, Any]],
        raw_pods: dict[str, dict[str, Any]],
        *,
        cluster_connected: bool = True,
        active_preset: str | None = "default-500",
        active_strategy: SchedulingStrategyId = "kueue",
        scoring_profile: ScoringProfileId = "spread",
        scheduling_resources: dict[str, list[dict[str, Any]]] | None = None,
    ) -> ClusterSnapshot:
        """Directly load raw K8s Node and Pod dicts and compile snapshot synchronously."""
        self._raw_nodes = dict(raw_nodes)
        self._raw_pods = dict(raw_pods)
        self._cluster_connected = cluster_connected
        self._using_demo_data = not cluster_connected
        self._active_preset = active_preset
        self._last_applied_preset = active_preset
        self._active_strategy = active_strategy
        self._scoring_profile = scoring_profile
        for name, (_, version, kind) in RESOURCES.items():
            cache = self._scheduling_resources[name]
            cache.clear()
            cache.update(resource_store(
                (scheduling_resources or {}).get(name, []), api_version=version, kind=kind
            ))
        self._compile_structural_state()
        return self.get_snapshot()

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _load_demo_preset(self, preset_id: str) -> None:
        self._raw_nodes, self._raw_pods = generate_synthetic_cluster(preset_id)
        self._using_demo_data = True
        self._active_preset = preset_id
        self._last_applied_preset = preset_id
        for cache in self._scheduling_resources.values():
            cache.clear()
        for pod in list(self._raw_pods.values()):
            meta = object_meta(pod)
            labels = object_labels(pod)
            workload_id = labels[WORKLOAD_LABEL]
            if not workload_id.startswith("wl-gang-llama"):
                continue
            if self._active_strategy == "kueue":
                self._raw_pods.pop(meta["name"])
                self._scheduling_resources["jobs"].setdefault(workload_id, {
                    "apiVersion": "batch/v1", "kind": "Job",
                    "metadata": {
                        "name": workload_id, "namespace": WORKLOAD_NAMESPACE,
                        "creationTimestamp": meta["creationTimestamp"],
                        "labels": {**labels, QUEUE_LABEL: "lq-training"},
                    },
                    "spec": {
                        "suspend": True, "parallelism": int(labels["kube-sim.io/gang-size"]),
                        "template": {
                            "metadata": {"annotations": meta.get("annotations") or {}},
                            "spec": {**pod["spec"], "restartPolicy": "Never"},
                        },
                    },
                })
            elif self._active_strategy == "k8s-native":
                group_name = labels["kube-sim.io/gang-id"]
                pod["spec"]["schedulingGroup"] = {"podGroupName": group_name}
                self._scheduling_resources["podgroups"].setdefault(group_name, {
                    "apiVersion": NATIVE_API, "kind": "PodGroup",
                    "metadata": {"name": group_name, "namespace": WORKLOAD_NAMESPACE, "labels": labels},
                    "spec": {"schedulingPolicy": {"gang": {"minCount": int(labels["kube-sim.io/gang-size"])}}},
                    "status": {"conditions": [{"type": "PodGroupScheduled", "status": "False",
                                                "reason": "Unschedulable"}]},
                })

    def _compile_structural_state(self) -> None:
        """Rebuild NodeSnapshots, GpuLines, Diagnostics, StaticClusterMetrics, and NumPy arrays."""
        parsed_nodes: list[ParsedNode] = [
            parse_k8s_node(raw_n) for raw_n in self._raw_nodes.values()
        ]
        parsed_nodes.sort(key=lambda n: (n.spine, n.rack, n.name))

        parsed_nodes_by_name = {n.name: n for n in parsed_nodes}
        node_rack_by_name = {n.name: n.rack for n in parsed_nodes}

        parsed_pods: list[ParsedPod] = []
        bound_pods_by_node: dict[str, list[ParsedPod]] = defaultdict(list)

        for raw_p in self._raw_pods.values():
            p = parse_k8s_pod(raw_p)
            if p is None:
                continue
            parsed_pods.append(p)
            if p.phase == "Running" and p.node_name and p.node_name in parsed_nodes_by_name:
                bound_pods_by_node[p.node_name].append(p)

        node_snapshots: list[NodeSnapshot] = []
        all_bindings: list[list[tuple[ParsedPod, list[int]]]] = []

        for pnode in parsed_nodes:
            snap, bindings = build_node_snapshot(pnode, bound_pods_by_node.get(pnode.name, []))
            snap.simulatorManaged = is_simulator_node(self._raw_nodes.get(pnode.name, {}))
            node_snapshots.append(snap)
            all_bindings.append(bindings)

        diag_index = ClusterDiagnosticIndex(node_snapshots, parsed_nodes_by_name)
        scheduling, virtual_pods = build_scheduling_state(
            self._scheduling_resources, self._raw_pods, parsed_pods, self._active_strategy
        )
        workloads, wl_pods_lookup = build_workloads_and_diagnoses(
            [*parsed_pods, *virtual_pods], diag_index, node_rack_by_name, scheduling
        )
        static_metrics = compute_static_cluster_metrics(node_snapshots, diag_index, workloads)
        sim_result = self._simulator.rebuild_topology(node_snapshots, all_bindings)
        latest_metrics = compose_cluster_metrics(static_metrics, sim_result)

        self._parsed_nodes_by_name = parsed_nodes_by_name
        self._node_rack_by_name = node_rack_by_name
        self._nodes = node_snapshots
        self._workloads = workloads
        self._workloads_by_id = {w.workloadId: w for w in workloads}
        self._workload_scheduling = scheduling
        self._wl_pods_lookup = wl_pods_lookup
        self._diag_index = diag_index
        self._static_metrics = static_metrics
        self._latest_metrics = latest_metrics
        self._active_pod_count = len(parsed_pods)
        self._nodes_sim_synced = True
        self._next_seq()

    def step_simulation(self, dt: float = 1.0) -> tuple[TickSimulationResult, ClusterMetrics]:
        """Advance the 1 Hz NumPy simulator and compose updated ClusterMetrics."""
        sim_res = self._simulator.step(dt=dt)
        assert self._static_metrics is not None
        metrics = compose_cluster_metrics(self._static_metrics, sim_res)
        self._latest_metrics = metrics
        self._nodes_sim_synced = False
        self._next_seq()
        return sim_res, metrics

    def get_health(self) -> HealthResponse:
        return HealthResponse(
            status="ok",
            clusterConnected=self._cluster_connected,
            activePreset=self._active_preset,
            seedingInProgress=self._seeding_in_progress,
            nodeCount=len(self._nodes),
            podCount=self._active_pod_count,
            serverTimeMs=_now_ms(),
        )

    def get_snapshot(self) -> ClusterSnapshot:
        if not self._nodes_sim_synced:
            self._simulator.apply_to_nodes(self._nodes)
            self._nodes_sim_synced = True
        assert self._latest_metrics is not None
        return ClusterSnapshot(
            seq=self._seq,
            timestampMs=_now_ms(),
            clusterConnected=self._cluster_connected,
            activePreset=self._active_preset,
            seedingInProgress=self._seeding_in_progress,
            metrics=self._latest_metrics,
            nodes=self._nodes,
            workloads=self._workloads,
            activeStrategy=self._active_strategy,
            scoringProfile=self._scoring_profile,
            strategies=STRATEGIES,
            queues=summarize_queues(self._scheduling_resources["queues"],
                                    self._scheduling_resources["localqueues"])
            if self._active_strategy == "kueue" else [],
        )

    def get_scenarios(self) -> ScenariosResponse:
        return ScenariosResponse(
            presets=[
                ScenarioPresetInfo(
                    presetId=p.preset_id,
                    title=p.title,
                    nodeCount=p.node_count,
                    description=p.description,
                )
                for p in SCENARIO_PRESETS
            ],
            activePreset=self._active_preset,
            activeStrategy=self._active_strategy,
            scoringProfile=self._scoring_profile,
            strategies=STRATEGIES,
            seedingInProgress=self._seeding_in_progress,
            lastSeedError=self._last_seed_error,
        )

    def _require_scenario_ready(self) -> None:
        if self._seeding_in_progress:
            raise HTTPException(status_code=409, detail="Scenario seeding is in progress")
        if not (self._using_demo_data or self._k8s_client is not None):
            raise HTTPException(status_code=503, detail="KWOK cluster is not connected")

    def _sync_namespace(self, namespace: dict[str, Any]) -> None:
        annotations = object_meta(namespace).get("annotations") or {}
        preset = annotations.get("kube-sim.io/active-preset") or None
        strategy = annotations.get("kube-sim.io/active-strategy", "kueue")
        if strategy not in {"kueue", "k8s-native", "raw"}:
            strategy = "kueue"
        scoring = annotations.get("kube-sim.io/scoring-profile", "spread")
        if scoring not in {"spread", "binpack"}:
            scoring = "spread"
        if (preset, strategy, scoring) != (
            self._active_preset, self._active_strategy, self._scoring_profile
        ):
            self._active_preset, self._active_strategy, self._scoring_profile = preset, strategy, scoring
            if preset:
                self._last_applied_preset = preset
            self._dirty_event.set()

    async def _refresh_live_scenario(self, client: AsyncK8sClient) -> None:
        stores = [self._raw_nodes, self._raw_pods, *self._scheduling_resources.values()]
        before = [store.copy() for store in stores]
        (nodes, pods), namespace, scheduling = await asyncio.gather(
            scenario_cluster.read_cluster(client),
            client.request("GET", scenario_cluster.NAMESPACE_PATH, allow_not_found=True),
            asyncio.gather(*(self._list_resource(client, path, optional=True)
                             for path, _, _ in RESOURCES.values())),
        )
        if client is not self._k8s_client:
            raise HTTPException(status_code=503, detail="KWOK cluster disconnected during the change")
        listed = [resource_store(nodes), resource_store(pods)]
        listed.extend(
            resource_store(items, api_version=version, kind=kind)
            for (_, version, kind), (items, _) in zip(RESOURCES.values(), scheduling)
        )
        for store, original, fresh in zip(stores, before, listed):
            # A watch event may have updated or deleted an object while LIST was in flight.
            for name in original.keys() | fresh.keys():
                if store.get(name) is original.get(name):
                    if name in fresh:
                        store[name] = fresh[name]
                    else:
                        store.pop(name, None)
        self._sync_namespace(namespace or {})

    async def refresh_snapshot(self) -> ClusterSnapshot:
        client = self._k8s_client
        if client is None or self._seeding_in_progress or self._scenario_lock.locked():
            return self.get_snapshot()
        async with self._scenario_lock:
            try:
                await self._refresh_live_scenario(client)
            except (HTTPError, HTTPException) as exc:
                logger.debug("Could not refresh snapshot from Kubernetes: %s", exc)
                return self.get_snapshot()
            return await self._publish_scenario()

    async def _publish_scenario(self) -> ClusterSnapshot:
        self._compile_structural_state()
        await self._broadcast_snapshot()
        return self.get_snapshot()

    def export_scenario(self) -> ScenarioFile:
        self._require_scenario_ready()
        if self._scenario_lock.locked():
            raise HTTPException(status_code=409, detail="A scenario change is in progress")
        try:
            return build_scenario_file(
                self._active_preset, list(self._raw_nodes.values()), list(self._raw_pods.values())
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def _k8s_mutation_error(self, exc: HTTPError) -> HTTPException:
        if isinstance(exc, HTTPStatusError):
            status = exc.response.status_code
            if status in {400, 404, 409, 422}:
                try:
                    message = exc.response.json().get("message")
                except ValueError:
                    message = None
                return HTTPException(status_code=status, detail=message or "KWOK rejected the change")
        logger.warning("KWOK scenario change failed: %s", exc)
        return HTTPException(status_code=503, detail="KWOK could not complete the scenario change")

    async def create_scenario_node(self, request: ScenarioNodeCreate) -> ClusterSnapshot:
        async with self._scenario_lock:
            self._require_scenario_ready()
            if request.name in self._raw_nodes:
                raise HTTPException(status_code=409, detail=f"Node {request.name} already exists")
            node = make_scenario_node(request.name, request.type)
            client = self._k8s_client
            if client is not None:
                try:
                    await scenario_cluster.create_node(client, node)
                    await scenario_cluster.mark_scenario(client, None)
                    await self._refresh_live_scenario(client)
                    await self._sync_live_queue_quota(client)
                except HTTPError as exc:
                    raise self._k8s_mutation_error(exc) from exc
            else:
                self._raw_nodes[request.name] = node
                self._active_preset = None
            return await self._publish_scenario()

    async def remove_scenario_node(self, name: str) -> ClusterSnapshot:
        async with self._scenario_lock:
            self._require_scenario_ready()
            client = self._k8s_client
            if client is not None:
                try:
                    await self._refresh_live_scenario(client)
                except HTTPError as exc:
                    raise self._k8s_mutation_error(exc) from exc
            node = self._raw_nodes.get(name)
            if node is None:
                raise HTTPException(status_code=404, detail=f"Node {name} was not found")
            if not is_simulator_node(node):
                raise HTTPException(status_code=409, detail=f"Node {name} is outside the simulator scope")
            pods = [
                pod for pod in self._raw_pods.values()
                if is_simulator_pod(pod) and (pod.get("spec") or {}).get("nodeName") == name
            ]

            if client is not None:
                try:
                    for pod in pods:
                        await scenario_cluster.delete_resource(client, scenario_cluster.POD_PATH, pod)
                    await scenario_cluster.delete_resource(client, scenario_cluster.NODE_PATH, node)
                    await scenario_cluster.mark_scenario(client, None)
                    await self._refresh_live_scenario(client)
                    await self._sync_live_queue_quota(client)
                except HTTPError as exc:
                    raise self._k8s_mutation_error(exc) from exc
            else:
                del self._raw_nodes[name]
                for pod in pods:
                    del self._raw_pods[pod["metadata"]["name"]]
                self._active_preset = None
            return await self._publish_scenario()

    async def _sync_live_queue_quota(self, client: AsyncK8sClient) -> None:
        if self._active_strategy != "kueue":
            return
        updated = await scenario_cluster.sync_queue_quotas(
            client, list(self._raw_nodes.values()), list(self._raw_pods.values()),
        )
        self._scheduling_resources["queues"].update(updated)

    async def delete_workload(self, workload_id: str) -> ClusterSnapshot:
        async with self._scenario_lock:
            self._require_scenario_ready()
            if workload_id not in self._workloads_by_id:
                raise HTTPException(status_code=404, detail=f"Workload '{workload_id}' was not found")
            _, pods = self._wl_pods_lookup[workload_id]
            raw_pods = [self._raw_pods[p.name] for p in pods if not p.virtual and p.name in self._raw_pods]
            controller = self._workload_scheduling[workload_id].controller
            client = self._k8s_client
            if client is None:
                for pod in raw_pods:
                    self._raw_pods.pop(object_meta(pod)["name"], None)
                for key in (*CONTROLLER_COLLECTIONS, "podgroups", "admissions"):
                    for name, obj in list(self._scheduling_resources[key].items()):
                        if obj is controller or object_labels(obj).get(WORKLOAD_LABEL) == workload_id:
                            self._scheduling_resources[key].pop(name)
                return await self._publish_scenario()

            try:
                owners = await self._fetch_workload_owners(raw_pods, strict=True)
                if controller and not any(
                    doc["kind"] == controller["kind"]
                    and object_meta(doc).get("name") == object_meta(controller).get("name")
                    for doc in owners
                ):
                    owners.append(controller)
                roots = []
                for obj in owners:
                    refs = (object_meta(obj).get("ownerReferences") or [])
                    if any(ref.get("kind") in {"Deployment", "JobSet", "Job", "CronJob"} for ref in refs):
                        continue
                    meta = object_meta(obj)
                    if obj["kind"] in {"Job", "JobSet", "Deployment"} and (
                        meta.get("namespace") or WORKLOAD_NAMESPACE
                    ) == WORKLOAD_NAMESPACE and object_labels(obj).get(WORKLOAD_LABEL) == workload_id:
                        roots.append(obj)
                standalone = [pod for pod in raw_pods if not object_meta(pod).get("ownerReferences")
                              and is_simulator_pod(pod)]
                if not roots and not standalone:
                    raise HTTPException(status_code=409, detail="Workload is outside the simulator scope")
                for obj in roots:
                    path = _owner_resource_path(
                        obj["apiVersion"], obj["kind"], WORKLOAD_NAMESPACE, object_meta(obj)["name"]
                    )
                    await scenario_cluster.delete_resource(
                        client, path.rsplit("/", 1)[0], obj, propagation_policy="Foreground"
                    )
                for pod in standalone:
                    await scenario_cluster.delete_resource(client, scenario_cluster.POD_PATH, pod)
                # Foreground deletes may still be cascading. Exclude the terminating
                # controller immediately and let the watchers follow its dependents.
                await self._refresh_live_scenario(client)
                await self._sync_live_queue_quota(client)
            except HTTPError as exc:
                raise self._k8s_mutation_error(exc) from exc
            return await self._publish_scenario()

    def preview_workload(self, request: WorkloadCreateRequest) -> WorkloadPreview:
        try:
            return workload_creation.preview_workload(request, self._active_strategy, self._scoring_profile)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    async def create_workload(self, request: WorkloadCreateRequest) -> WorkloadCreated:
        async with self._scenario_lock:
            self._require_scenario_ready()
            client = self._k8s_client
            if client is None:
                raise HTTPException(status_code=503, detail="Adding a workload requires a live KWOK cluster")
            try:
                manifests, _ = workload_creation.build_workload(
                    request, self._active_strategy, self._scoring_profile
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            name = manifests[-1]["metadata"]["name"]
            try:
                matching = await asyncio.gather(*(
                    client.request("GET", f"{RESOURCES[key][0]}/{name}", allow_not_found=True)
                    for key in CONTROLLER_COLLECTIONS
                ))
                if name in self._workloads_by_id or any(resource is not None for resource in matching):
                    raise HTTPException(status_code=409, detail=f"Workload '{name}' already exists")
                return WorkloadCreated(workloadId=await workload_creation.create_workload(client, manifests))
            except HTTPError as exc:
                raise self._k8s_mutation_error(exc) from exc

    async def import_scenario(self, saved: ScenarioFile) -> ClusterSnapshot:
        async with self._scenario_lock:
            self._require_scenario_ready()
            nodes, pods = validate_scenario_file(saved)
            client = self._k8s_client
            if client is None:
                self._raw_nodes = nodes
                self._raw_pods = pods
                self._active_preset = saved.activePreset
            else:
                try:
                    await self._restore_live_scenario(client, saved.activePreset, nodes, pods)
                except HTTPError as exc:
                    raise self._k8s_mutation_error(exc) from exc
            return await self._publish_scenario()

    async def _restore_live_scenario(
        self,
        client: AsyncK8sClient,
        preset: str | None,
        nodes: dict[str, dict[str, Any]],
        pods: dict[str, dict[str, Any]],
    ) -> None:
        current_nodes, current_pods = await scenario_cluster.read_cluster(client)
        try:
            current = build_scenario_file(self._active_preset, current_nodes, current_pods)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        backup_nodes, backup_pods = validate_scenario_file(current)
        await scenario_cluster.preflight_restore(client, nodes, pods, current_nodes, current_pods)
        try:
            await scenario_cluster.replace_cluster(
                client, nodes, pods, current_nodes, current_pods, preset
            )
        except (HTTPError, HTTPException):
            try:
                remaining_nodes, remaining_pods = await scenario_cluster.read_cluster(client)
                await scenario_cluster.replace_cluster(
                    client, backup_nodes, backup_pods, remaining_nodes, remaining_pods, current.activePreset
                )
                await self._refresh_live_scenario(client)
                await self._publish_scenario()
            except (HTTPError, HTTPException) as rollback_error:
                logger.exception("KWOK scenario recovery failed")
                raise HTTPException(
                    status_code=503, detail="Restore was interrupted and KWOK could not recover the previous scenario"
                ) from rollback_error
            raise
        await self._refresh_live_scenario(client)

    def diagnose(self, workload_id: str) -> WorkloadDiagnosis:
        wl = self._workloads_by_id.get(workload_id)
        if wl is None:
            raise HTTPException(
                status_code=404,
                detail=f"Workload '{workload_id}' not found in cluster state",
            )
        rep_pod, all_pods = self._wl_pods_lookup[workload_id]
        return diagnose_workload(
            workload=wl,
            rep_pod=rep_pod,
            all_workload_pods=all_pods,
            diag_index=self._diag_index,
            node_rack_by_name=self._node_rack_by_name,
        )

    def yaml_for_node(self, name: str, include_managed_fields: bool = False) -> YamlManifestResponse:
        raw = self._raw_nodes.get(name)
        if raw is None:
            raise HTTPException(status_code=404, detail=f"Node '{name}' not found in cluster state")
        return render_node(raw, include_managed_fields)

    def yaml_for_pod(self, name: str, include_managed_fields: bool = False) -> YamlManifestResponse:
        raw = self._raw_pods.get(name)
        if raw is None:
            raise HTTPException(status_code=404, detail=f"Pod '{name}' not found in cluster state")
        return render_pod(raw, include_managed_fields)

    def yaml_for_scheduling_object(
        self, workload_id: str, api_version: str, kind: str, name: str, include_managed_fields: bool = False
    ) -> YamlManifestResponse:
        scheduling = self._workload_scheduling.get(workload_id)
        if scheduling and workload_id in self._workloads_by_id:
            for obj in scheduling.related_objects:
                if (obj["apiVersion"], obj["kind"], object_meta(obj)["name"]) == (api_version, kind, name):
                    return render_scheduling_object(obj, include_managed_fields)
        raise HTTPException(status_code=404, detail=f"{kind} '{name}' is not available for workload '{workload_id}'")

    async def _fetch_workload_owners(
        self, raw_pods: list[dict[str, Any]], *, strict: bool = False
    ) -> list[dict[str, Any]]:
        client = self._k8s_client
        if client is None or not self._cluster_connected or self._using_demo_data:
            return []

        direct_keys: list[tuple[str, str, str, str]] = []
        seen_direct: set[tuple[str, str, str, str]] = set()
        for pod in raw_pods:
            for key in _extract_owner_refs(pod, WORKLOAD_NAMESPACE):
                if key not in seen_direct:
                    seen_direct.add(key)
                    direct_keys.append(key)

        if not direct_keys:
            return []

        async def _get_owner(key: tuple[str, str, str, str]) -> dict[str, Any] | None:
            ns, api_version, kind, name = key
            path = _owner_resource_path(api_version, kind, ns, name)
            try:
                obj = await client.request("GET", path, allow_not_found=True)
            except (HTTPError, RuntimeError):
                if strict:
                    raise
                return None
            if not isinstance(obj, dict):
                return None
            doc = dict(obj)
            doc.setdefault("apiVersion", api_version)
            doc.setdefault("kind", kind)
            return doc

        direct_docs: list[dict[str, Any]] = []
        fetched_keys: set[tuple[str, str, str, str]] = set()
        for key in direct_keys:
            doc = await _get_owner(key)
            if doc is not None:
                fetched_keys.add(key)
                direct_docs.append(doc)

        parent_docs: list[dict[str, Any]] = []
        for doc in direct_docs:
            doc_ns = str((doc.get("metadata") or {}).get("namespace") or WORKLOAD_NAMESPACE)
            for pkey in _extract_owner_refs(doc, doc_ns):
                if pkey in fetched_keys:
                    continue
                fetched_keys.add(pkey)
                pdoc = await _get_owner(pkey)
                if pdoc is not None:
                    parent_docs.append(pdoc)

        return [*parent_docs, *direct_docs]

    async def yaml_for_workload(
        self, workload_id: str, include_managed_fields: bool = False
    ) -> YamlManifestResponse:
        wl = self._workloads_by_id.get(workload_id)
        if wl is None:
            raise HTTPException(
                status_code=404, detail=f"Workload '{workload_id}' not found in cluster state"
            )
        _, parsed_pods = self._wl_pods_lookup[workload_id]
        raw_pods = [self._raw_pods[p.name] for p in parsed_pods if p.name in self._raw_pods]
        raw_owners = await self._fetch_workload_owners(raw_pods)
        scheduling = self._workload_scheduling[workload_id]
        if scheduling.controller and not any(
            doc["kind"] == scheduling.controller["kind"]
            and object_meta(doc).get("name") == object_meta(scheduling.controller).get("name")
            for doc in raw_owners
        ):
            raw_owners.insert(0, scheduling.controller)
        if scheduling.podgroup:
            group = scheduling.podgroup
            raw_owners.append(group)
            ref = (group.get("spec") or {}).get("podGroupTemplateRef") or {}
            name = (ref.get("workload") or {}).get("workloadName")
            if name and self._k8s_client is not None:
                try:
                    native_workload = await self._k8s_client.request(
                        "GET", _owner_resource_path(NATIVE_API, "Workload", WORKLOAD_NAMESPACE, name),
                        allow_not_found=True,
                    )
                except HTTPError:
                    native_workload = None
                if native_workload:
                    raw_owners.append({"apiVersion": NATIVE_API, "kind": "Workload", **native_workload})
        if scheduling.admission:
            raw_owners.append(scheduling.admission)
        if scheduling.queue_name:
            queue = self._scheduling_resources["localqueues"].get(scheduling.queue_name)
            if queue is not None:
                raw_owners.append(queue)
        return render_workload(wl, raw_pods, include_managed_fields, raw_owners=raw_owners)

    async def apply_strategy(self, options: ScenarioApplyRequest) -> ScenarioApplyResponse:
        preset = self._active_preset or self._last_applied_preset
        if preset is None:
            raise HTTPException(status_code=409, detail="Apply a scenario before switching strategy")
        return await self.apply_scenario(preset, options)

    async def apply_scenario(
        self, preset_id: str, options: ScenarioApplyRequest | None = None
    ) -> ScenarioApplyResponse:
        if preset_id not in VALID_PRESET_IDS:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid preset_id '{preset_id}'. Must be one of {sorted(VALID_PRESET_IDS)}",
            )
        if self._seeding_in_progress or self._scenario_lock.locked():
            raise HTTPException(
                status_code=409,
                detail="A scenario change is already in progress",
            )

        demo_mode = get_demo_mode()
        kubeconfig_path = resolve_kubeconfig_path()
        options = options or ScenarioApplyRequest()
        strategy = options.strategy or self._active_strategy
        scoring = options.scoringProfile or self._scoring_profile

        # If connected to live KWOK and scripts/seed.sh is available, invoke real seeder
        if self._cluster_connected and SEED_SCRIPT_PATH.exists() and kubeconfig_path.exists():
            self._seeding_in_progress = True
            self._last_seed_error = None
            msg = f"Applying '{preset_id}' with {strategy} and {scoring} scoring..."
            await self._broadcast_seeding_status(True, preset_id, msg, strategy, scoring)
            self._seed_task = asyncio.create_task(
                self._run_seed_subprocess(preset_id, kubeconfig_path, strategy, scoring),
                name=f"seed-{preset_id}",
            )
            return ScenarioApplyResponse(
                presetId=preset_id,
                seedingInProgress=True,
                message=msg,
            )

        # In demo mode, apply synthetic preset cleanly in memory
        if demo_mode in {"fallback", "only"} and not self._cluster_connected:
            self._seeding_in_progress = True
            self._last_seed_error = None
            msg = f"Applying synthetic scenario '{preset_id}' in demo mode..."
            await self._broadcast_seeding_status(True, preset_id, msg, strategy, scoring)
            self._seed_task = asyncio.create_task(
                self._run_synthetic_seed(preset_id, strategy, scoring),
                name=f"synthetic-seed-{preset_id}",
            )
            return ScenarioApplyResponse(
                presetId=preset_id,
                seedingInProgress=True,
                message=msg,
            )

        # Otherwise degrade gracefully with clear HTTP 503 error
        if not SEED_SCRIPT_PATH.exists():
            raise HTTPException(
                status_code=503,
                detail=f"Seeder script not yet available at {SEED_SCRIPT_PATH}",
            )
        raise HTTPException(
            status_code=503,
            detail=f"KWOK cluster is not connected (expected kubeconfig at {kubeconfig_path})",
        )

    async def _run_synthetic_seed(
        self, preset_id: str, strategy: SchedulingStrategyId, scoring: ScoringProfileId
    ) -> None:
        try:
            await asyncio.sleep(0.05)
            self._active_strategy = strategy
            self._scoring_profile = scoring
            self._load_demo_preset(preset_id)
            self._seeding_in_progress = False
            self._compile_structural_state()
            await self._broadcast_seeding_status(
                False, preset_id, f"Scenario '{preset_id}' loaded", strategy, scoring
            )
            await self._broadcast_snapshot()
        except Exception as exc:
            self._last_seed_error = str(exc)
            self._seeding_in_progress = False
            await self._broadcast_seeding_status(
                False, preset_id, f"Synthetic seed failed: {exc}", strategy, scoring
            )

    async def _run_seed_subprocess(
        self, preset_id: str, kubeconfig_path: Any,
        strategy: SchedulingStrategyId, scoring: ScoringProfileId,
    ) -> None:
        env = {**os.environ, "KUBECONFIG": str(kubeconfig_path)}
        try:
            proc = await asyncio.create_subprocess_exec(
                "/bin/bash",
                str(SEED_SCRIPT_PATH),
                "--preset",
                preset_id,
                "--strategy",
                strategy,
                "--scoring",
                scoring,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            _, stderr_bytes = await proc.communicate()
            if proc.returncode == 0:
                self._active_preset = preset_id
                self._last_applied_preset = preset_id
                self._active_strategy = strategy
                self._scoring_profile = scoring
                self._seeding_in_progress = False
                self._dirty_event.set()
                await self._broadcast_seeding_status(
                    False, preset_id, f"Scenario '{preset_id}' applied", strategy, scoring
                )
            else:
                err_text = stderr_bytes.decode("utf-8", errors="replace").strip()
                short_err = err_text[-400:] if err_text else f"Exit code {proc.returncode}"
                self._last_seed_error = short_err
                self._seeding_in_progress = False
                await self._broadcast_seeding_status(
                    False, preset_id, f"Seed failed: {short_err}", strategy, scoring
                )
        except Exception as exc:
            self._last_seed_error = str(exc)
            self._seeding_in_progress = False
            await self._broadcast_seeding_status(False, preset_id, f"Seed error: {exc}", strategy, scoring)

    async def register_ws_client(self, websocket: WebSocket) -> None:
        await websocket.accept()
        snap_payload = self._serialize_snapshot_message()
        await websocket.send_text(snap_payload)
        self._ws_clients.add(websocket)

    def unregister_ws_client(self, websocket: WebSocket) -> None:
        self._ws_clients.discard(websocket)

    def _serialize_snapshot_message(self) -> str:
        snap = self.get_snapshot()
        payload = {"type": "snapshot", "snapshot": snap.model_dump()}
        return orjson.dumps(payload).decode("utf-8")

    def _serialize_tick_message(
        self,
        sim_res: TickSimulationResult,
        metrics: ClusterMetrics,
    ) -> str:
        node_utils = self._simulator.build_node_util_tuples(sim_res)
        payload = {
            "type": "tick",
            "seq": self._seq,
            "timestampMs": _now_ms(),
            "clusterConnected": self._cluster_connected,
            "activePreset": self._active_preset,
            "activeStrategy": self._active_strategy,
            "scoringProfile": self._scoring_profile,
            "seedingInProgress": self._seeding_in_progress,
            "metrics": metrics.model_dump(),
            "nodeUtils": node_utils,
        }
        return orjson.dumps(payload).decode("utf-8")

    async def _broadcast_text(self, text: str) -> None:
        if not self._ws_clients:
            return
        clients = list(self._ws_clients)
        results = await asyncio.gather(
            *(ws.send_text(text) for ws in clients),
            return_exceptions=True,
        )
        for ws, res in zip(clients, results):
            if isinstance(res, Exception):
                self._ws_clients.discard(ws)

    async def _broadcast_snapshot(self) -> None:
        if not self._ws_clients:
            return
        await self._broadcast_text(self._serialize_snapshot_message())

    async def _broadcast_seeding_status(
        self,
        in_progress: bool,
        preset_id: str | None,
        message: str,
        strategy: SchedulingStrategyId,
        scoring: ScoringProfileId,
    ) -> None:
        if not self._ws_clients:
            return
        payload = {
            "type": "seeding_status",
            "seedingInProgress": in_progress,
            "presetId": preset_id,
            "strategyId": strategy,
            "scoringProfile": scoring,
            "message": message,
        }
        await self._broadcast_text(orjson.dumps(payload).decode("utf-8"))

    async def _tick_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.sleep(1.0)
                sim_res, metrics = self.step_simulation(dt=1.0)
                if self._ws_clients:
                    text = self._serialize_tick_message(sim_res, metrics)
                    await self._broadcast_text(text)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("Tick loop error: %s", exc)

    async def _debounce_rebuild_loop(self) -> None:
        """Coalesce bursts of K8s Node/Pod watch mutations at 500ms intervals."""
        while not self._stop_event.is_set():
            try:
                await self._dirty_event.wait()
                await asyncio.sleep(0.5)
                async with self._scenario_lock:
                    self._dirty_event.clear()
                    self._compile_structural_state()
                    await self._broadcast_snapshot()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("Debounce rebuild error: %s", exc)

    async def _k8s_supervisor_loop(self) -> None:
        """Connect to KUBECONFIG, sync initial LIST, maintain watch streams, retry every 2s on loss."""
        while not self._stop_event.is_set():
            kubeconfig_path = resolve_kubeconfig_path()
            client = AsyncK8sClient(kubeconfig_path)
            try:
                await client.connect()
                await self._initial_k8s_sync_and_watch(client)
            except asyncio.CancelledError:
                self._k8s_client = None
                await client.close()
                break
            except Exception as exc:
                was_connected = self._cluster_connected
                self._cluster_connected = False
                self._k8s_client = None
                if was_connected:
                    logger.warning("Lost connection to K8s cluster (%s); retrying every 2s", exc)
                    if get_demo_mode() == "fallback":
                        self._load_demo_preset(self._active_preset or "default-500")
                    self._compile_structural_state()
                    await self._broadcast_snapshot()
                await client.close()
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=2.0)
                except TimeoutError:
                    pass

    @staticmethod
    async def _list_resource(
        client: AsyncK8sClient, path: str, optional: bool
    ) -> tuple[list[dict[str, Any]], str]:
        try:
            return await client.list_collection(path)
        except HTTPStatusError as exc:
            if optional and exc.response.status_code == 404:
                return [], ""
            raise

    async def _initial_k8s_sync_and_watch(self, client: AsyncK8sClient) -> None:
        sources = [
            ("nodes", scenario_cluster.NODE_PATH, "", "", self._raw_nodes, False),
            ("pods", scenario_cluster.POD_PATH, "", "", self._raw_pods, True),
            *((name, path, version, kind, self._scheduling_resources[name], True)
              for name, (path, version, kind) in RESOURCES.items()),
        ]
        collections, (namespaces, ns_rv) = await asyncio.gather(
            asyncio.gather(*(self._list_resource(client, path, optional)
                             for _, path, _, _, _, optional in sources)),
            client.list_collection("/api/v1/namespaces"),
        )
        namespace = next((ns for ns in namespaces if object_meta(ns).get("name") == WORKLOAD_NAMESPACE), {})
        for (_, _, version, kind, store, _), (items, _) in zip(sources, collections):
            store.clear()
            store.update(resource_store(items, api_version=version, kind=kind))
        self._cluster_connected = True
        self._using_demo_data = False
        self._k8s_client = client
        self._sync_namespace(namespace)
        self._compile_structural_state()
        await self._broadcast_snapshot()

        watch_tasks = [
            asyncio.create_task(self._watch_resource_loop(
                client, path, rv, target_store=store, optional=optional, api_version=version, kind=kind
            ), name=f"k8s-watch-{name}")
            for (name, path, version, kind, store, optional), (_, rv) in zip(sources, collections)
        ]
        watch_tasks.append(asyncio.create_task(
            self._watch_namespace_preset_loop(client, ns_rv), name="k8s-watch-ns"
        ))
        try:
            done, pending = await asyncio.wait(
                watch_tasks, return_when=asyncio.FIRST_EXCEPTION
            )
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for t in done:
                exc = t.exception()
                if exc is not None:
                    raise exc
        finally:
            for t in watch_tasks:
                if not t.done():
                    t.cancel()

    async def _watch_resource_loop(
        self,
        client: AsyncK8sClient,
        path: str,
        initial_rv: str,
        *,
        target_store: dict[str, dict[str, Any]],
        optional: bool = False,
        api_version: str = "",
        kind: str = "",
    ) -> None:
        rv = initial_rv
        while not self._stop_event.is_set():
            try:
                if not rv:
                    items, rv = await client.list_collection(path)
                    target_store.clear()
                    target_store.update(resource_store(items, api_version=api_version, kind=kind))
                    self._dirty_event.set()

                async for ev_type, obj, new_rv in client.watch_collection(path, rv):
                    rv = new_rv
                    if ev_type == "BOOKMARK":
                        continue
                    name = object_meta(obj).get("name")
                    if not name:
                        continue
                    if ev_type in {"ADDED", "MODIFIED"}:
                        if kind:
                            obj = {"apiVersion": api_version, "kind": kind, **obj}
                        target_store[name] = obj
                        self._dirty_event.set()
                    elif ev_type == "DELETED":
                        current = target_store.get(name)
                        if current is not None and object_meta(current).get("uid") == object_meta(obj).get("uid"):
                            del target_store[name]
                            self._dirty_event.set()
                rv = ""
            except WatchExpiredError:
                rv = ""
            except HTTPStatusError as exc:
                if not optional or exc.response.status_code != 404:
                    raise
                if target_store:
                    target_store.clear()
                    self._dirty_event.set()
                rv = ""
                await asyncio.sleep(2)

    async def _watch_namespace_preset_loop(self, client: AsyncK8sClient, rv: str) -> None:
        while not self._stop_event.is_set():
            try:
                if not rv:
                    items, rv = await client.list_collection("/api/v1/namespaces")
                    namespace = next((ns for ns in items
                                      if object_meta(ns).get("name") == WORKLOAD_NAMESPACE), {})
                    self._sync_namespace(namespace)
                async for ev_type, obj, new_rv in client.watch_collection(
                    "/api/v1/namespaces",
                    rv,
                    field_selector=f"metadata.name={WORKLOAD_NAMESPACE}",
                ):
                    rv = new_rv
                    if ev_type in {"ADDED", "MODIFIED"}:
                        self._sync_namespace(obj)
                    elif ev_type == "DELETED":
                        self._sync_namespace({})
            except WatchExpiredError:
                rv = ""
