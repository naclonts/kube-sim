# kube-sim Backend

FastAPI + NumPy + Async Kubernetes watcher backend for `kube-sim`.

## Quick Start

```bash
uv sync
uv run uvicorn app.main:app --host 127.0.0.1 --port 8765
```

## Tests

```bash
uv run pytest
```
