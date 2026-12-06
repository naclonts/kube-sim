from __future__ import annotations

import asyncio
import base64
import os
import ssl
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import orjson
import yaml


@dataclass
class KubeAuthConfig:
    server: str
    ssl_context: ssl.SSLContext
    headers: dict[str, str]
    temp_files: list[str]


def load_kubeconfig(kubeconfig_path: str) -> KubeAuthConfig:
    path = Path(kubeconfig_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Kubeconfig not found at {path}")

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    current_ctx_name = raw.get("current-context")
    contexts = {c["name"]: c["context"] for c in raw.get("contexts", [])}
    clusters = {c["name"]: c["cluster"] for c in raw.get("clusters", [])}
    users = {u["name"]: u["user"] for u in raw.get("users", [])}

    if not current_ctx_name and contexts:
        current_ctx_name = next(iter(contexts))
    if current_ctx_name not in contexts:
        raise ValueError(f"Context '{current_ctx_name}' not found in {path}")

    ctx = contexts[current_ctx_name]
    cluster = clusters[ctx["cluster"]]
    user = users.get(ctx.get("user", ""), {})

    base_dir = path.parent
    temp_files: list[str] = []

    def _resolve_file(file_key: str, data_key: str) -> str | None:
        if file_key in cluster or file_key in user:
            val = cluster.get(file_key) or user.get(file_key)
            p = Path(val)
            return str(p if p.is_absolute() else (base_dir / p).resolve())
        data_b64 = cluster.get(data_key) or user.get(data_key)
        if data_b64:
            fd, tmp_path = tempfile.mkstemp(prefix="kube-sim-tls-")
            with os.fdopen(fd, "wb") as fh:
                fh.write(base64.b64decode(data_b64))
            temp_files.append(tmp_path)
            return tmp_path
        return None

    ssl_ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    if cluster.get("insecure-skip-tls-verify"):
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
    else:
        ca_file = _resolve_file("certificate-authority", "certificate-authority-data")
        if ca_file:
            ssl_ctx.load_verify_locations(cafile=ca_file)

    cert_file = _resolve_file("client-certificate", "client-certificate-data")
    key_file = _resolve_file("client-key", "client-key-data")
    if cert_file and key_file:
        ssl_ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)

    headers: dict[str, str] = {}
    token = user.get("token")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    return KubeAuthConfig(
        server=cluster["server"].rstrip("/"),
        ssl_context=ssl_ctx,
        headers=headers,
        temp_files=temp_files,
    )


class AsyncK8sClient:
    """High-throughput async Kubernetes REST client tuned for 5,000-node KWOK seeding."""

    def __init__(self, kubeconfig_path: str, concurrency: int = 96) -> None:
        self._auth = load_kubeconfig(kubeconfig_path)
        self._sem = asyncio.Semaphore(concurrency)
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> "AsyncK8sClient":
        connector = aiohttp.TCPConnector(
            limit=128,
            limit_per_host=128,
            ssl=self._auth.ssl_context,
            keepalive_timeout=60.0,
            enable_cleanup_closed=True,
        )
        timeout = aiohttp.ClientTimeout(total=60.0, connect=10.0)
        self._session = aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            headers=self._auth.headers,
        )
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._session is not None:
            await self._session.close()
        for f in self._auth.temp_files:
            try:
                os.unlink(f)
            except OSError:
                pass

    async def request(
        self,
        method: str,
        path: str,
        *,
        body: Any | None = None,
        content_type: str = "application/json",
        allow_404: bool = False,
        allow_409: bool = False,
    ) -> Any:
        assert self._session is not None
        url = f"{self._auth.server}{path}"
        payload = orjson.dumps(body) if body is not None else None
        headers = {"Accept": "application/json"}
        if payload is not None:
            headers["Content-Type"] = content_type

        last_err: Exception | None = None
        for attempt in range(6):
            try:
                async with self._sem:
                    async with self._session.request(
                        method, url, data=payload, headers=headers
                    ) as resp:
                        raw = await resp.read()
                        if 200 <= resp.status < 300:
                            return orjson.loads(raw) if raw else {}
                        if resp.status == 404 and allow_404:
                            return None
                        if resp.status == 409 and allow_409:
                            return None
                        if resp.status in (429, 500, 502, 503, 504):
                            await asyncio.sleep(0.05 * (2**attempt))
                            continue
                        text = raw.decode("utf-8", errors="replace")
                        raise RuntimeError(
                            f"K8s API {method} {path} failed ({resp.status}): {text[:400]}"
                        )
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                last_err = exc
                await asyncio.sleep(0.05 * (2**attempt))
        raise RuntimeError(f"K8s API {method} {path} exhausted retries: {last_err}")

    async def ensure_namespace(self, namespace: str) -> None:
        existing = await self.request("GET", f"/api/v1/namespaces/{namespace}", allow_404=True)
        if existing is None:
            await self.request(
                "POST",
                "/api/v1/namespaces",
                body={
                    "apiVersion": "v1",
                    "kind": "Namespace",
                    "metadata": {"name": namespace},
                },
                allow_409=True,
            )

    async def delete_collection(self, path: str, *, selector: str = "") -> None:
        if selector:
            path = f"{path}?labelSelector={selector}"
        await self.request(
            "DELETE", path, allow_404=True,
            body={
                "apiVersion": "v1",
                "kind": "DeleteOptions",
                "propagationPolicy": "Background",
            },
        )
        for _ in range(120):
            remaining = await self.request("GET", path, allow_404=True)
            if remaining is None or not remaining.get("items"):
                return
            await asyncio.sleep(0.2)
        raise RuntimeError(f"Timed out deleting Kubernetes resources at {path}")

    async def wipe_workload_pods(self, namespace: str) -> None:
        await self.request(
            "DELETE",
            f"/api/v1/namespaces/{namespace}/pods?gracePeriodSeconds=0",
            body={
                "apiVersion": "meta.k8s.io/v1",
                "kind": "DeleteOptions",
                "gracePeriodSeconds": 0,
                "propagationPolicy": "Background",
            },
            allow_404=True,
        )
        for _ in range(80):
            resp = await self.request("GET", f"/api/v1/namespaces/{namespace}/pods")
            items = resp.get("items", [])
            if not items:
                return
            # Force-clear any lingering finalizers if needed
            stuck = [p["metadata"]["name"] for p in items if p.get("metadata", {}).get("finalizers")]
            if stuck:
                await asyncio.gather(
                    *[
                        self.request(
                            "PATCH",
                            f"/api/v1/namespaces/{namespace}/pods/{name}",
                            body={"metadata": {"finalizers": None}},
                            content_type="application/merge-patch+json",
                            allow_404=True,
                        )
                        for name in stuck
                    ]
                )
            await asyncio.sleep(0.15)
        raise RuntimeError(f"Timed out waiting for pods in {namespace} to terminate")

    async def wipe_fake_nodes(self) -> None:
        resp = await self.request("GET", "/api/v1/nodes")
        fake_names = [
            n["metadata"]["name"]
            for n in resp.get("items", [])
            if n.get("metadata", {}).get("annotations", {}).get("kwok.x-k8s.io/node") == "fake"
        ]
        if not fake_names:
            return

        # Delete via deleteCollection for kube-sim managed nodes + fallback individual delete
        await self.request(
            "DELETE",
            "/api/v1/nodes?labelSelector=kube-sim.io%2Fmanaged%3Dtrue&gracePeriodSeconds=0",
            body={
                "apiVersion": "meta.k8s.io/v1",
                "kind": "DeleteOptions",
                "gracePeriodSeconds": 0,
            },
            allow_404=True,
        )

        # Also delete any fake nodes lacking kube-sim.io/managed label
        resp = await self.request("GET", "/api/v1/nodes")
        remaining = [
            n["metadata"]["name"]
            for n in resp.get("items", [])
            if n.get("metadata", {}).get("annotations", {}).get("kwok.x-k8s.io/node") == "fake"
        ]
        if remaining:
            await asyncio.gather(
                *[
                    self.request(
                        "DELETE",
                        f"/api/v1/nodes/{name}?gracePeriodSeconds=0",
                        allow_404=True,
                    )
                    for name in remaining
                ]
            )

        for _ in range(80):
            resp = await self.request("GET", "/api/v1/nodes")
            left = [
                n["metadata"]["name"]
                for n in resp.get("items", [])
                if n.get("metadata", {}).get("annotations", {}).get("kwok.x-k8s.io/node") == "fake"
            ]
            if not left:
                return
            await asyncio.sleep(0.15)
        raise RuntimeError(f"Timed out deleting fake nodes ({len(left)} remaining)")
