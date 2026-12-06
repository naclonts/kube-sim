"""Runtime configuration, canonical paths, and scenario preset metadata."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_KUBECONFIG_PATH = REPO_ROOT / ".kwok" / "clusters" / "kube-sim" / "kubeconfig.yaml"
LEGACY_KUBECONFIG_PATH = REPO_ROOT / ".kwok" / "clusters" / "kube-sim" / "kubeconfig"
SEED_SCRIPT_PATH = REPO_ROOT / "scripts" / "seed.sh"
WORKLOAD_NAMESPACE = "kube-sim-workloads"

BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8765


@dataclass(frozen=True, slots=True)
class PresetSpec:
    preset_id: str
    title: str
    node_count: int
    description: str


SCENARIO_PRESETS: tuple[PresetSpec, ...] = (
    PresetSpec(
        preset_id="empty",
        title="Empty Cluster",
        node_count=0,
        description="Start with no nodes or workloads and add nodes as needed.",
    ),
    PresetSpec(
        preset_id="default-500",
        title="Balanced 500-Node Fleet",
        node_count=500,
        description=(
            "4 Spines x 20 Racks across H100, A100 (whole & MIG), L40S, L4 shared, "
            "and CPU pools with ~1,100 running pods and multi-archetype queue pressure."
        ),
    ),
    PresetSpec(
        preset_id="fragmented-hotspot",
        title="Fragmented & Stranded Hotspot (500 Nodes)",
        node_count=500,
        description=(
            "Heavy post-churn GPU fragmentation (scattered 1-2 free GPUs and split NVLink islands), "
            "CPU/RAM stranding on L40S nodes, and high idle-hoarder allocation waste."
        ),
    ),
    PresetSpec(
        preset_id="stress-2500",
        title="Scale Fleet (2,500 Nodes)",
        node_count=2500,
        description=(
            "8 Spines x 64 Racks scale preset with 2,500 nodes across all 6 hardware pools "
            "and ~4,500 running pods."
        ),
    ),
    PresetSpec(
        preset_id="stress-5000",
        title="Hyperscale Stress Fleet (5,000 Nodes)",
        node_count=5000,
        description=(
            "10 Spines x 125 Racks maximum scale preset with 5,000 nodes, ~8,000 running pods, "
            "and ~30,000+ simulated GPU/MIG/shared lines."
        ),
    ),
)

VALID_PRESET_IDS: frozenset[str] = frozenset(p.preset_id for p in SCENARIO_PRESETS)

SKU_DISPLAY_ORDER: tuple[str, ...] = (
    "NVIDIA-H100-80GB",
    "NVIDIA-A100-80GB",
    "NVIDIA-L40S-48GB",
    "NVIDIA-L4-24GB",
)


def resolve_kubeconfig_path() -> Path:
    """Resolve KUBECONFIG from environment or return canonical KWOK kubeconfig path."""
    env_val = os.environ.get("KUBECONFIG", "").strip()
    if env_val:
        for part in env_val.split(os.pathsep):
            candidate = part.strip()
            if candidate:
                p = Path(candidate).expanduser()
                if p.exists():
                    return p
        first = env_val.split(os.pathsep)[0].strip()
        if first:
            return Path(first).expanduser()
    if DEFAULT_KUBECONFIG_PATH.exists():
        return DEFAULT_KUBECONFIG_PATH
    if LEGACY_KUBECONFIG_PATH.exists():
        return LEGACY_KUBECONFIG_PATH
    return DEFAULT_KUBECONFIG_PATH


def get_demo_mode() -> str:
    """Return demo mode setting: 'off', 'fallback', or 'only'.

    KUBE_SIM_DEMO_MODE=1 / true / fallback -> synthetic fallback until live K8s connects.
    KUBE_SIM_DEMO_MODE=only / force        -> stay in synthetic mode (useful for isolated tests).
    unset / 0 / false                      -> off (live K8s only, resilient disconnected state).
    """
    raw = os.environ.get("KUBE_SIM_DEMO_MODE", "").strip().lower()
    if raw in {"only", "force"}:
        return "only"
    if raw in {"1", "true", "yes", "on", "fallback", "auto"}:
        return "fallback"
    return "off"
