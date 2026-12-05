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

from app.config import (
    SCENARIO_PRESETS,
    SEED_SCRIPT_PATH,
    VALID_PRESET_IDS,
    WORKLOAD_NAMESPACE,
    get_demo_mode,
    resolve_kubeconfig_path,
)
from app.demo_generator import generate_synthetic_cluster
from app.diagnostics import (
    ClusterDiagnosticIndex,
    build_workloads_and_diagnoses,
    diagnose_workload,
)
from app.k8s_client import AsyncK8sClient, WatchExpiredError
from app.k8s_parser import ParsedNode, ParsedPod, parse_k8s_node, parse_k8s_pod
from app.manifests import render_node, render_pod, render_workload
from app.metrics import (
    StaticClusterMetrics,
    compose_cluster_metrics,
    compute_static_cluster_metrics,
)
from app.schemas import (
    ClusterMetrics,
    ClusterSnapshot,
    HealthResponse,
    NodeSnapshot,
    ScenarioApplyResponse,
    ScenarioPresetInfo,
    ScenariosResponse,
    WorkloadDiagnosis,
    WorkloadItem,
    YamlManifestResponse,
)
from app.simulator import TickSimulationResult, VectorizedUtilizationSimulator
from app.slot_mapper import build_node_snapshot

logger = logging.getLogger("kube_sim.state")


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

        # Status flags
        self._cluster_connected: bool = False
        self._using_demo_data: bool = False
        self._active_preset: str | None = None
        self._seeding_in_progress: bool = False
        self._last_seed_error: str | None = None
        self._seq: int = 0

        # Compiled structural state
        self._parsed_nodes_by_name: dict[str, ParsedNode] = {}
        self._node_rack_by_name: dict[str, str] = {}
        self._nodes: list[NodeSnapshot] = []
        self._workloads: list[WorkloadItem] = []
        self._workloads_by_id: dict[str, WorkloadItem] = {}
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
        self._ws_clients: set[WebSocket] = set()

        # Initialize empty compiled state (or demo fallback if enabled)
        demo_mode = get_demo_mode()
        if demo_mode in {"fallback", "only"}:
            nodes, pods = generate_synthetic_cluster("default-500")
            self._raw_nodes = nodes
            self._raw_pods = pods
            self._using_demo_data = True
            self._active_preset = "default-500"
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
    ) -> ClusterSnapshot:
        """Directly load raw K8s Node and Pod dicts and compile snapshot synchronously."""
        self._raw_nodes = dict(raw_nodes)
        self._raw_pods = dict(raw_pods)
        self._cluster_connected = cluster_connected
        self._using_demo_data = not cluster_connected
        self._active_preset = active_preset
        self._compile_structural_state()
        return self.get_snapshot()

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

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
            node_snapshots.append(snap)
            all_bindings.append(bindings)

        diag_index = ClusterDiagnosticIndex(node_snapshots, parsed_nodes_by_name)
        workloads, wl_pods_lookup = build_workloads_and_diagnoses(
            parsed_pods, diag_index, node_rack_by_name
        )
        static_metrics = compute_static_cluster_metrics(node_snapshots, diag_index, workloads)
        sim_result = self._simulator.rebuild_topology(node_snapshots, all_bindings)
        latest_metrics = compose_cluster_metrics(static_metrics, sim_result)

        self._parsed_nodes_by_name = parsed_nodes_by_name
        self._node_rack_by_name = node_rack_by_name
        self._nodes = node_snapshots
        self._workloads = workloads
        self._workloads_by_id = {w.workloadId: w for w in workloads}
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
            seedingInProgress=self._seeding_in_progress,
            lastSeedError=self._last_seed_error,
        )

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

    def yaml_for_workload(
        self, workload_id: str, include_managed_fields: bool = False
    ) -> YamlManifestResponse:
        wl = self._workloads_by_id.get(workload_id)
        if wl is None:
            raise HTTPException(
                status_code=404, detail=f"Workload '{workload_id}' not found in cluster state"
            )
        _, parsed_pods = self._wl_pods_lookup[workload_id]
        raw_pods = [self._raw_pods[p.name] for p in parsed_pods if p.name in self._raw_pods]
        return render_workload(wl, raw_pods, include_managed_fields)

    async def apply_scenario(self, preset_id: str) -> ScenarioApplyResponse:
        if preset_id not in VALID_PRESET_IDS:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid preset_id '{preset_id}'. Must be one of {sorted(VALID_PRESET_IDS)}",
            )
        if self._seeding_in_progress:
            raise HTTPException(
                status_code=409,
                detail="Scenario seeding is already in progress",
            )

        demo_mode = get_demo_mode()
        kubeconfig_path = resolve_kubeconfig_path()

        # If connected to live KWOK and scripts/seed.sh is available, invoke real seeder
        if self._cluster_connected and SEED_SCRIPT_PATH.exists() and kubeconfig_path.exists():
            self._seeding_in_progress = True
            self._last_seed_error = None
            msg = f"Seeding KWOK cluster with scenario '{preset_id}'..."
            await self._broadcast_seeding_status(True, preset_id, msg)
            self._seed_task = asyncio.create_task(
                self._run_seed_subprocess(preset_id, kubeconfig_path),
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
            await self._broadcast_seeding_status(True, preset_id, msg)
            self._seed_task = asyncio.create_task(
                self._run_synthetic_seed(preset_id),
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

    async def _run_synthetic_seed(self, preset_id: str) -> None:
        try:
            await asyncio.sleep(0.05)
            nodes, pods = generate_synthetic_cluster(preset_id)
            self._raw_nodes = nodes
            self._raw_pods = pods
            self._active_preset = preset_id
            self._using_demo_data = True
            self._seeding_in_progress = False
            self._compile_structural_state()
            await self._broadcast_seeding_status(
                False, preset_id, f"Scenario '{preset_id}' loaded"
            )
            await self._broadcast_snapshot()
        except Exception as exc:
            self._last_seed_error = str(exc)
            self._seeding_in_progress = False
            await self._broadcast_seeding_status(
                False, preset_id, f"Synthetic seed failed: {exc}"
            )

    async def _run_seed_subprocess(self, preset_id: str, kubeconfig_path: Any) -> None:
        env = {**os.environ, "KUBECONFIG": str(kubeconfig_path)}
        try:
            proc = await asyncio.create_subprocess_exec(
                "/bin/bash",
                str(SEED_SCRIPT_PATH),
                "--preset",
                preset_id,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            _, stderr_bytes = await proc.communicate()
            if proc.returncode == 0:
                self._active_preset = preset_id
                self._seeding_in_progress = False
                self._dirty_event.set()
                await self._broadcast_seeding_status(
                    False, preset_id, f"Scenario '{preset_id}' applied"
                )
            else:
                err_text = stderr_bytes.decode("utf-8", errors="replace").strip()
                short_err = err_text[-400:] if err_text else f"Exit code {proc.returncode}"
                self._last_seed_error = short_err
                self._seeding_in_progress = False
                await self._broadcast_seeding_status(
                    False, preset_id, f"Seed failed: {short_err}"
                )
        except Exception as exc:
            self._last_seed_error = str(exc)
            self._seeding_in_progress = False
            await self._broadcast_seeding_status(False, preset_id, f"Seed error: {exc}")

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
    ) -> None:
        if not self._ws_clients:
            return
        payload = {
            "type": "seeding_status",
            "seedingInProgress": in_progress,
            "presetId": preset_id,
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
                await client.close()
                break
            except Exception as exc:
                was_connected = self._cluster_connected
                self._cluster_connected = False
                if was_connected:
                    logger.warning("Lost connection to K8s cluster (%s); retrying every 2s", exc)
                    if get_demo_mode() == "fallback":
                        nodes, pods = generate_synthetic_cluster(self._active_preset or "default-500")
                        self._raw_nodes = nodes
                        self._raw_pods = pods
                        self._using_demo_data = True
                    self._compile_structural_state()
                    await self._broadcast_snapshot()
                await client.close()
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=2.0)
                except TimeoutError:
                    pass

    async def _initial_k8s_sync_and_watch(self, client: AsyncK8sClient) -> None:
        node_items, nodes_rv = await client.list_collection("/api/v1/nodes")
        try:
            pod_items, pods_rv = await client.list_collection(
                f"/api/v1/namespaces/{WORKLOAD_NAMESPACE}/pods"
            )
        except Exception:
            pod_items, pods_rv = [], ""

        preset = await client.get_namespace_active_preset(WORKLOAD_NAMESPACE)

        self._raw_nodes = {
            str(item["metadata"]["name"]): item
            for item in node_items
            if item.get("metadata", {}).get("name")
        }
        self._raw_pods = {
            str(item["metadata"]["name"]): item
            for item in pod_items
            if item.get("metadata", {}).get("name")
        }
        self._cluster_connected = True
        self._using_demo_data = False
        if preset:
            self._active_preset = preset

        self._compile_structural_state()
        await self._broadcast_snapshot()

        watch_tasks = [
            asyncio.create_task(
                self._watch_resource_loop(client, "/api/v1/nodes", nodes_rv, is_node=True),
                name="k8s-watch-nodes",
            ),
            asyncio.create_task(
                self._watch_resource_loop(
                    client,
                    f"/api/v1/namespaces/{WORKLOAD_NAMESPACE}/pods",
                    pods_rv,
                    is_node=False,
                ),
                name="k8s-watch-pods",
            ),
            asyncio.create_task(
                self._watch_namespace_preset_loop(client),
                name="k8s-watch-ns",
            ),
        ]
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
        is_node: bool,
    ) -> None:
        rv = initial_rv
        target_store = self._raw_nodes if is_node else self._raw_pods
        while not self._stop_event.is_set():
            try:
                if not rv:
                    items, rv = await client.list_collection(path)
                    target_store.clear()
                    for item in items:
                        name = (item.get("metadata") or {}).get("name")
                        if name:
                            target_store[str(name)] = item
                    self._dirty_event.set()

                async for ev_type, obj, new_rv in client.watch_collection(path, rv):
                    rv = new_rv
                    if ev_type == "BOOKMARK":
                        continue
                    name = (obj.get("metadata") or {}).get("name")
                    if not name:
                        continue
                    key = str(name)
                    if ev_type in {"ADDED", "MODIFIED"}:
                        target_store[key] = obj
                        self._dirty_event.set()
                    elif ev_type == "DELETED":
                        if key in target_store:
                            del target_store[key]
                            self._dirty_event.set()
            except WatchExpiredError:
                # 410 Gone: reset resourceVersion so next iteration performs full LIST
                rv = ""
            except asyncio.CancelledError:
                raise

    async def _watch_namespace_preset_loop(self, client: AsyncK8sClient) -> None:
        rv = ""
        while not self._stop_event.is_set():
            try:
                preset = await client.get_namespace_active_preset(WORKLOAD_NAMESPACE)
                if preset != self._active_preset and preset is not None:
                    self._active_preset = preset
                    self._dirty_event.set()

                _, rv = await client.list_collection("/api/v1/namespaces")
                async for ev_type, obj, new_rv in client.watch_collection(
                    "/api/v1/namespaces",
                    rv,
                    field_selector=f"metadata.name={WORKLOAD_NAMESPACE}",
                ):
                    rv = new_rv
                    if ev_type in {"ADDED", "MODIFIED"}:
                        annotations = (obj.get("metadata") or {}).get("annotations") or {}
                        new_preset = annotations.get("kube-sim.io/active-preset")
                        if new_preset and str(new_preset) != self._active_preset:
                            self._active_preset = str(new_preset)
                            self._dirty_event.set()
            except WatchExpiredError:
                rv = ""
            except asyncio.CancelledError:
                raise
