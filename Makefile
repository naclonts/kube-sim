SHELL := /usr/bin/env bash
REPO_ROOT := $(CURDIR)
KUBECONFIG ?= $(REPO_ROOT)/.kwok/clusters/kube-sim/kubeconfig.yaml
PRESET ?= default-500
STRATEGY ?= kueue
SCORING ?= spread
RESEED ?= 0
KEEP_CLUSTER ?= 0
UV_CACHE_DIR := $(REPO_ROOT)/.cache/uv

.PHONY: help run stop install-kwok cluster-up cluster-down cluster-status seed \
        backend backend-dev ui ui-dev test

help:
	@echo "kube-sim developer commands:"
	@echo "  make run [PRESET=...] [STRATEGY=...] [SCORING=...] [RESEED=1]  Start full stack"
	@echo "  make stop                         Stop UI, Backend, and pause KWOK cluster processes"
	@echo "  make install-kwok                 Download kwokctl & kwok v0.8.0 into ./bin/"
	@echo "  make cluster-up                   Create/start Docker KWOK cluster 'kube-sim'"
	@echo "  make cluster-down                 Delete KWOK cluster 'kube-sim'"
	@echo "  make cluster-status               Show live KWOK cluster & workload status"
	@echo "  make seed [PRESET=...] [STRATEGY=kueue|k8s-native|raw] [SCORING=spread|binpack]"
	@echo "  make backend / backend-dev        Run FastAPI backend bridge on http://127.0.0.1:8765"
	@echo "  make ui / ui-dev                  Run Vite web visualizer on http://127.0.0.1:5173"
	@echo "  make test                         Run seeder, backend, and UI test suites"

run:
	PRESET="$(PRESET)" STRATEGY="$(STRATEGY)" SCORING="$(SCORING)" RESEED="$(RESEED)" KEEP_CLUSTER="$(KEEP_CLUSTER)" "$(REPO_ROOT)/scripts/run.sh"

stop:
	"$(REPO_ROOT)/scripts/stop.sh"

install-kwok:
	"$(REPO_ROOT)/scripts/install-kwok.sh"

cluster-up:
	"$(REPO_ROOT)/scripts/cluster.sh" up

cluster-down:
	"$(REPO_ROOT)/scripts/cluster.sh" down

cluster-status:
	"$(REPO_ROOT)/scripts/cluster.sh" status

seed:
	"$(REPO_ROOT)/scripts/seed.sh" --preset "$(PRESET)" --strategy "$(STRATEGY)" --scoring "$(SCORING)"

backend backend-dev:
	@export KUBECONFIG="$(KUBECONFIG)" UV_CACHE_DIR="$(UV_CACHE_DIR)"; \
	if [[ -x "$(REPO_ROOT)/backend/.venv/bin/uvicorn" ]]; then \
		cd "$(REPO_ROOT)/backend" && exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8765 --reload; \
	else \
		cd "$(REPO_ROOT)/backend" && exec uv run uvicorn app.main:app --host 127.0.0.1 --port 8765 --reload; \
	fi

ui ui-dev:
	npm --prefix "$(REPO_ROOT)/ui" run dev

test:
	"$(REPO_ROOT)/scripts/seeder/.venv/bin/python" -m unittest discover -s "$(REPO_ROOT)/scripts/seeder/tests" -p "test_*.py"
	@if [[ -x "$(REPO_ROOT)/backend/.venv/bin/pytest" ]]; then \
		cd "$(REPO_ROOT)/backend" && .venv/bin/pytest -o cache_dir="$(REPO_ROOT)/.cache/pytest"; \
	elif [[ -f "$(REPO_ROOT)/backend/pyproject.toml" ]]; then \
		UV_CACHE_DIR="$(UV_CACHE_DIR)" uv run --project "$(REPO_ROOT)/backend" pytest -o cache_dir="$(REPO_ROOT)/.cache/pytest"; \
	fi
	npm_config_cache="$(REPO_ROOT)/.cache/npm" npm --prefix "$(REPO_ROOT)/ui" run typecheck
	npm_config_cache="$(REPO_ROOT)/.cache/npm" npm --prefix "$(REPO_ROOT)/ui" run test
