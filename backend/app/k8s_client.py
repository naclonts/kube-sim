"""Async httpx Kubernetes client and NDJSON watch stream helper."""

from __future__ import annotations

import base64
import json
import ssl
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import yaml


class WatchExpiredError(Exception):
    """Raised when Kubernetes watch returns 410 Gone (expired resourceVersion)."""


class AsyncK8sClient:
    """Lightweight, non-blocking async Kubernetes REST & Watch client built on httpx."""

    def __init__(self, kubeconfig_path: Path) -> None:
        self._kubeconfig_path = kubeconfig_path
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._client: httpx.AsyncClient | None = None
        self._base_url: str = ""

    async def connect(self) -> None:
        """Parse kubeconfig, configure TLS/auth, and verify apiserver reachability."""
        await self.close()

        if not self._kubeconfig_path.exists():
            raise FileNotFoundError(f"Kubeconfig not found: {self._kubeconfig_path}")

        cfg = yaml.safe_load(self._kubeconfig_path.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            raise ValueError("Invalid kubeconfig YAML")

        current_ctx_name = cfg.get("current-context")
        contexts = cfg.get("contexts") or []
        ctx_entry = next(
            (c.get("context") for c in contexts if c.get("name") == current_ctx_name),
            contexts[0].get("context") if contexts else None,
        )
        if not ctx_entry:
            raise ValueError("No context found in kubeconfig")

        cluster_name = ctx_entry.get("cluster")
        user_name = ctx_entry.get("user")

        cluster_info = next(
            (c.get("cluster") for c in (cfg.get("clusters") or []) if c.get("name") == cluster_name),
            None,
        )
        if not cluster_info or not cluster_info.get("server"):
            raise ValueError("No cluster server URL found in kubeconfig")

        user_info = next(
            (u.get("user") for u in (cfg.get("users") or []) if u.get("name") == user_name),
            {},
        ) or {}

        self._base_url = str(cluster_info["server"]).rstrip("/")
        cfg_dir = self._kubeconfig_path.parent

        self._temp_dir = tempfile.TemporaryDirectory(prefix="kube-sim-ssl-")
        tmp_root = Path(self._temp_dir.name)

        insecure = bool(cluster_info.get("insecure-skip-tls-verify", False))
        if insecure:
            ssl_ctx = ssl._create_unverified_context()
        else:
            ca_file: Path | None = None
            if cluster_info.get("certificate-authority-data"):
                ca_bytes = base64.b64decode(cluster_info["certificate-authority-data"])
                ca_file = tmp_root / "ca.crt"
                ca_file.write_bytes(ca_bytes)
            elif cluster_info.get("certificate-authority"):
                raw_ca = Path(cluster_info["certificate-authority"])
                ca_file = raw_ca if raw_ca.is_absolute() else (cfg_dir / raw_ca)

            if ca_file and ca_file.exists():
                ssl_ctx = ssl.create_default_context(cafile=str(ca_file))
            else:
                ssl_ctx = ssl._create_unverified_context()

        cert_path: Path | None = None
        key_path: Path | None = None
        if user_info.get("client-certificate-data") and user_info.get("client-key-data"):
            cert_path = tmp_root / "client.crt"
            key_path = tmp_root / "client.key"
            cert_path.write_bytes(base64.b64decode(user_info["client-certificate-data"]))
            key_path.write_bytes(base64.b64decode(user_info["client-key-data"]))
        elif user_info.get("client-certificate") and user_info.get("client-key"):
            raw_cert = Path(user_info["client-certificate"])
            raw_key = Path(user_info["client-key"])
            cert_path = raw_cert if raw_cert.is_absolute() else (cfg_dir / raw_cert)
            key_path = raw_key if raw_key.is_absolute() else (cfg_dir / raw_key)

        if cert_path and key_path and cert_path.exists() and key_path.exists():
            ssl_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))

        headers: dict[str, str] = {"Accept": "application/json"}
        token = user_info.get("token")
        if not token and user_info.get("tokenFile"):
            tf = Path(user_info["tokenFile"])
            tf = tf if tf.is_absolute() else (cfg_dir / tf)
            if tf.exists():
                token = tf.read_text(encoding="utf-8").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            verify=ssl_ctx,
            headers=headers,
            timeout=httpx.Timeout(connect=3.0, read=45.0, write=10.0, pool=10.0),
        )

        # Verify connectivity against /livez or /version
        resp = await self._client.get("/version")
        resp.raise_for_status()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None

    def _require_client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("K8s client is not connected")
        return self._client

    async def list_collection(self, path: str) -> tuple[list[dict[str, Any]], str]:
        """Perform a full LIST on `path`, returning (items, resourceVersion)."""
        client = self._require_client()
        resp = await client.get(path)
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("items") or []
        rv = str((payload.get("metadata") or {}).get("resourceVersion") or "")
        return items, rv

    async def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        merge_patch: bool = False,
        allow_not_found: bool = False,
    ) -> dict[str, Any] | None:
        headers = {"Content-Type": "application/merge-patch+json"} if merge_patch else None
        response = await self._require_client().request(
            method, path, json=body, params=params, headers=headers
        )
        if allow_not_found and response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    async def get_namespace_active_preset(self, namespace: str) -> str | None:
        """Read kube-sim.io/active-preset annotation from the workload namespace if it exists."""
        client = self._require_client()
        resp = await client.get(f"/api/v1/namespaces/{namespace}")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        meta = resp.json().get("metadata") or {}
        annotations = meta.get("annotations") or {}
        val = annotations.get("kube-sim.io/active-preset")
        return str(val) if val else None

    async def watch_collection(
        self,
        path: str,
        resource_version: str,
        field_selector: str | None = None,
    ) -> AsyncIterator[tuple[str, dict[str, Any], str]]:
        """Stream watch events yielding (event_type, obj, latest_resource_version)."""
        client = self._require_client()
        params: dict[str, str] = {
            "watch": "true",
            "allowWatchBookmarks": "true",
            "timeoutSeconds": "240",
        }
        if resource_version:
            params["resourceVersion"] = resource_version
        if field_selector:
            params["fieldSelector"] = field_selector

        watch_timeout = httpx.Timeout(connect=5.0, read=260.0, write=10.0, pool=10.0)
        async with client.stream("GET", path, params=params, timeout=watch_timeout) as resp:
            if resp.status_code == 410:
                raise WatchExpiredError("HTTP 410 Gone on watch stream")
            resp.raise_for_status()
            current_rv = resource_version
            async for line in resp.aiter_lines():
                if not line:
                    continue
                event = json.loads(line)
                ev_type = str(event.get("type") or "")
                obj = event.get("object") or {}
                if ev_type == "ERROR":
                    code = obj.get("code")
                    if code == 410 or "Expired" in str(obj.get("reason", "")):
                        raise WatchExpiredError("Watch resourceVersion expired (410 Gone)")
                    raise RuntimeError(f"K8s watch error event: {obj}")
                meta = obj.get("metadata") or {}
                if meta.get("resourceVersion"):
                    current_rv = str(meta["resourceVersion"])
                yield ev_type, obj, current_rv
