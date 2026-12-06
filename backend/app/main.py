"""FastAPI entrypoint for kube-sim backend bridge, simulator, and diagnostics engine."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import orjson
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import Response

from app.schemas import (
    ClusterSnapshot,
    HealthResponse,
    ScenarioApplyRequest,
    ScenarioApplyResponse,
    ScenarioFile,
    ScenarioNodeCreate,
    ScenariosResponse,
    SchedulingStrategyId,
    ScoringProfileId,
    WorkloadCreated,
    WorkloadCreateRequest,
    WorkloadDiagnosis,
    WorkloadPreview,
    YamlManifestResponse,
)
from app.state_manager import ClusterStateManager


class FastORJSONResponse(Response):
    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        return orjson.dumps(content)


def create_app(state_manager: ClusterStateManager | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        mgr = state_manager if state_manager is not None else ClusterStateManager()
        app.state.manager = mgr
        await mgr.start()
        try:
            yield
        finally:
            await mgr.stop()

    app = FastAPI(
        title="kube-sim Backend",
        version="0.1.0",
        default_response_class=FastORJSONResponse,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=1000)

    def _mgr(request: Request) -> ClusterStateManager:
        return request.app.state.manager  # type: ignore[no-any-return]

    @app.get("/api/health", response_model=HealthResponse)
    async def get_health(request: Request) -> HealthResponse:
        return _mgr(request).get_health()

    @app.get("/api/snapshot", response_model=ClusterSnapshot)
    async def get_snapshot(request: Request) -> ClusterSnapshot:
        return await _mgr(request).refresh_snapshot()

    @app.get("/api/scenarios", response_model=ScenariosResponse)
    async def get_scenarios(request: Request) -> ScenariosResponse:
        return _mgr(request).get_scenarios()

    @app.get("/api/scenarios/export", response_model=ScenarioFile)
    async def export_scenario(request: Request) -> ScenarioFile:
        return _mgr(request).export_scenario()

    @app.post("/api/scenarios/import", response_model=ClusterSnapshot)
    async def import_scenario(saved: ScenarioFile, request: Request) -> ClusterSnapshot:
        return await _mgr(request).import_scenario(saved)

    @app.post("/api/nodes", response_model=ClusterSnapshot)
    async def create_node(node: ScenarioNodeCreate, request: Request) -> ClusterSnapshot:
        return await _mgr(request).create_scenario_node(node)

    @app.delete("/api/nodes/{node_name}", response_model=ClusterSnapshot)
    async def remove_node(node_name: str, request: Request) -> ClusterSnapshot:
        return await _mgr(request).remove_scenario_node(node_name)

    @app.post("/api/scenarios/{preset_id}/apply", response_model=ScenarioApplyResponse)
    @app.post("/api/scenarios/{preset_id}", response_model=ScenarioApplyResponse)
    async def apply_scenario(
        preset_id: str, request: Request, options: ScenarioApplyRequest | None = None,
        strategy: SchedulingStrategyId | None = None, scoringProfile: ScoringProfileId | None = None,
    ) -> ScenarioApplyResponse:
        options = options or ScenarioApplyRequest()
        return await _mgr(request).apply_scenario(preset_id, ScenarioApplyRequest(
            strategy=options.strategy or strategy, scoringProfile=options.scoringProfile or scoringProfile
        ))

    @app.post("/api/strategy/apply", response_model=ScenarioApplyResponse)
    async def apply_strategy(options: ScenarioApplyRequest, request: Request) -> ScenarioApplyResponse:
        return await _mgr(request).apply_strategy(options)

    @app.post("/api/workloads/preview", response_model=WorkloadPreview)
    async def preview_workload(workload: WorkloadCreateRequest, request: Request) -> WorkloadPreview:
        return _mgr(request).preview_workload(workload)

    @app.post("/api/workloads", status_code=201, response_model=WorkloadCreated)
    async def create_workload(workload: WorkloadCreateRequest, request: Request) -> WorkloadCreated:
        return await _mgr(request).create_workload(workload)

    @app.delete("/api/workloads/{workload_id}", response_model=ClusterSnapshot)
    async def delete_workload(workload_id: str, request: Request) -> ClusterSnapshot:
        return await _mgr(request).delete_workload(workload_id)

    @app.get("/api/diagnose/{workload_id}", response_model=WorkloadDiagnosis)
    async def get_workload_diagnosis(workload_id: str, request: Request) -> WorkloadDiagnosis:
        return _mgr(request).diagnose(workload_id)

    @app.get("/api/yaml/node/{node_name}", response_model=YamlManifestResponse)
    async def get_node_yaml(
        node_name: str, request: Request, include_managed_fields: bool = False
    ) -> YamlManifestResponse:
        return _mgr(request).yaml_for_node(node_name, include_managed_fields)

    @app.get("/api/yaml/pod/{pod_name}", response_model=YamlManifestResponse)
    async def get_pod_yaml(
        pod_name: str, request: Request, include_managed_fields: bool = False
    ) -> YamlManifestResponse:
        return _mgr(request).yaml_for_pod(pod_name, include_managed_fields)

    @app.get("/api/yaml/workload/{workload_id}", response_model=YamlManifestResponse)
    async def get_workload_yaml(
        workload_id: str, request: Request, include_managed_fields: bool = False
    ) -> YamlManifestResponse:
        return await _mgr(request).yaml_for_workload(workload_id, include_managed_fields)

    @app.get("/api/yaml/workload/{workload_id}/related", response_model=YamlManifestResponse)
    async def get_related_workload_yaml(
        workload_id: str, request: Request, api_version: str, kind: str, name: str,
        include_managed_fields: bool = False,
    ) -> YamlManifestResponse:
        return _mgr(request).yaml_for_scheduling_object(workload_id, api_version, kind, name, include_managed_fields)

    @app.websocket("/ws/stream")
    async def ws_stream(websocket: WebSocket) -> None:
        mgr: ClusterStateManager = websocket.app.state.manager
        await mgr.register_ws_client(websocket)
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            mgr.unregister_ws_client(websocket)

    return app


app = create_app()
