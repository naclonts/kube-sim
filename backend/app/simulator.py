"""1 Hz Vectorized NumPy Utilization Simulator (<5 ms for 5,000 nodes / 35,000 GPU lines)."""

from __future__ import annotations

import zlib
from dataclasses import dataclass

import numpy as np

from app.k8s_parser import ParsedPod
from app.schemas import NodeSnapshot, NodeUtilTuple

PROFILE_COMPUTE_BOUND = 0
PROFILE_BURSTY_INFERENCE = 1
PROFILE_IDLE_HOARDER = 2
PROFILE_CPU_BOTTLENECKED = 3
PROFILE_VRAM_HEAVY = 4
PROFILE_CPU_ETL = 5

PROFILE_NAME_TO_ID: dict[str, int] = {
    "compute-bound": PROFILE_COMPUTE_BOUND,
    "bursty-inference": PROFILE_BURSTY_INFERENCE,
    "idle-hoarder": PROFILE_IDLE_HOARDER,
    "idle-notebook": PROFILE_IDLE_HOARDER,
    "idle": PROFILE_IDLE_HOARDER,
    "cpu-bottlenecked": PROFILE_CPU_BOTTLENECKED,
    "dataloader-bottleneck": PROFILE_CPU_BOTTLENECKED,
    "vram-heavy": PROFILE_VRAM_HEAVY,
    "cpu-etl": PROFILE_CPU_ETL,
    "cpu-service": PROFILE_CPU_ETL,
    "cpu-preprocess": PROFILE_CPU_ETL,
}

# Vectorized parameter lookup tables indexed by profile ID (0..5)
_GPU_MEAN = np.array([88.0, 28.0, 2.2, 33.0, 48.0, 0.0], dtype=np.float32)
_GPU_WAVE_AMP = np.array([2.8, 9.0, 0.6, 9.5, 2.5, 0.0], dtype=np.float32)
_GPU_OU_STD = np.array([3.5, 4.5, 1.1, 2.2, 3.5, 0.0], dtype=np.float32)
_GPU_MIN = np.array([74.0, 18.0, 0.0, 22.0, 36.0, 0.0], dtype=np.float32)
_GPU_MAX = np.array([99.5, 92.0, 7.0, 44.0, 62.0, 0.0], dtype=np.float32)

_VRAM_MEAN = np.array([85.0, 65.0, 18.0, 55.0, 93.0, 0.0], dtype=np.float32)
_VRAM_OU_STD = np.array([2.0, 2.8, 0.7, 1.5, 1.4, 0.0], dtype=np.float32)
_VRAM_MIN = np.array([78.0, 56.0, 15.0, 50.0, 89.0, 0.0], dtype=np.float32)
_VRAM_MAX = np.array([93.0, 75.0, 21.0, 60.0, 98.0, 0.0], dtype=np.float32)

_CPU_MEAN = np.array([0.58, 0.36, 0.03, 0.96, 0.35, 0.92], dtype=np.float32)
_CPU_OU_STD = np.array([0.06, 0.08, 0.008, 0.022, 0.04, 0.035], dtype=np.float32)
_CPU_MIN = np.array([0.38, 0.18, 0.01, 0.90, 0.22, 0.80], dtype=np.float32)
_CPU_MAX = np.array([0.82, 0.85, 0.06, 1.00, 0.50, 1.00], dtype=np.float32)

_RAM_MEAN = np.array([0.72, 0.62, 0.22, 0.80, 0.70, 0.88], dtype=np.float32)
_RAM_OU_STD = np.array([0.03, 0.035, 0.015, 0.03, 0.025, 0.03], dtype=np.float32)
_RAM_MIN = np.array([0.58, 0.48, 0.16, 0.70, 0.60, 0.78], dtype=np.float32)
_RAM_MAX = np.array([0.88, 0.78, 0.28, 0.92, 0.82, 0.97], dtype=np.float32)


def _deterministic_unit_float(key: str, salt: int = 0) -> float:
    h = zlib.crc32(key.encode("utf-8"), salt) & 0xFFFFFFFF
    return h / 4294967296.0


@dataclass(slots=True)
class TickSimulationResult:
    node_cpu_util_pct: np.ndarray        # float32[N]
    node_ram_util_pct: np.ndarray        # float32[N]
    node_gpu_compute_pct: np.ndarray     # float32[N]
    node_gpu_vram_pct: np.ndarray        # float32[N]
    node_is_idle_hoarded: np.ndarray     # bool[N]
    line_compute_pct: np.ndarray         # float32[L]
    line_vram_pct: np.ndarray            # float32[L]
    cluster_gpu_compute_pct: float
    cluster_gpu_vram_pct: float
    cluster_cpu_util_pct: float
    cluster_ram_util_pct: float
    idle_hoarded_gpus: float
    sku_compute_util_pct: dict[str, float]


class VectorizedUtilizationSimulator:
    """Smooth Ornstein-Uhlenbeck + wave + Poisson burst simulator over flat NumPy arrays."""

    def __init__(self, seed: int = 42) -> None:
        self._rng = np.random.default_rng(seed)
        self._sim_time_s: float = 0.0

        # Node arrays [N]
        self._node_count: int = 0
        self._node_slices: list[tuple[str, int, int]] = []
        self._node_cpu_cap = np.zeros(0, dtype=np.float32)
        self._node_ram_cap = np.zeros(0, dtype=np.float32)
        self._node_has_pods = np.zeros(0, dtype=bool)
        self._node_gpu_eq_total = np.zeros(0, dtype=np.float32)
        self._node_vram_cap_total = np.zeros(0, dtype=np.float32)
        self._node_sku_idx = np.zeros(0, dtype=np.int32)
        self._sku_names: list[str] = []
        self._sku_total_gpus = np.zeros(0, dtype=np.float32)

        # Pod arrays [P]
        self._pod_count: int = 0
        self._pod_names: list[str] = []
        self._pod_node_idx = np.zeros(0, dtype=np.int32)
        self._pod_profile_id = np.zeros(0, dtype=np.int32)
        self._pod_cpu_req = np.zeros(0, dtype=np.float32)
        self._pod_ram_req = np.zeros(0, dtype=np.float32)
        self._pod_phase = np.zeros(0, dtype=np.float32)
        self._pod_freq = np.zeros(0, dtype=np.float32)
        self._pod_ou_gpu = np.zeros(0, dtype=np.float32)
        self._pod_ou_vram = np.zeros(0, dtype=np.float32)
        self._pod_ou_cpu = np.zeros(0, dtype=np.float32)
        self._pod_ou_ram = np.zeros(0, dtype=np.float32)
        self._pod_burst = np.zeros(0, dtype=np.float32)

        # Line arrays [L]
        self._line_count: int = 0
        self._line_node_idx = np.zeros(0, dtype=np.int32)
        self._line_pod_idx = np.zeros(0, dtype=np.int32)
        self._line_allocated = np.zeros(0, dtype=bool)
        self._line_profile_id = np.zeros(0, dtype=np.int32)
        self._line_gpu_eq = np.zeros(0, dtype=np.float32)
        self._line_vram_cap = np.zeros(0, dtype=np.float32)
        self._line_micro_offset = np.zeros(0, dtype=np.float32)

        self._total_cluster_gpu_eq: float = 0.0
        self._total_cluster_vram_mib: float = 0.0
        self._total_cluster_cpu_cores: float = 0.0
        self._total_cluster_ram_mib: float = 0.0

        self._last_result: TickSimulationResult | None = None

    @property
    def last_result(self) -> TickSimulationResult | None:
        return self._last_result

    def rebuild_topology(
        self,
        nodes: list[NodeSnapshot],
        node_pod_bindings: list[list[tuple[ParsedPod, list[int]]]],
    ) -> TickSimulationResult:
        """Compile flat contiguous NumPy arrays for [N] nodes, [P] bound pods, and [L] lines."""
        prev_state: dict[str, tuple[float, float, float, float, float]] = {}
        for i, p_name in enumerate(self._pod_names):
            prev_state[p_name] = (
                float(self._pod_ou_gpu[i]),
                float(self._pod_ou_vram[i]),
                float(self._pod_ou_cpu[i]),
                float(self._pod_ou_ram[i]),
                float(self._pod_burst[i]),
            )

        n_count = len(nodes)
        self._node_count = n_count

        node_slices: list[tuple[str, int, int]] = []
        cpu_caps = np.empty(n_count, dtype=np.float32)
        ram_caps = np.empty(n_count, dtype=np.float32)
        has_pods = np.empty(n_count, dtype=bool)
        gpu_eq_totals = np.empty(n_count, dtype=np.float32)
        vram_cap_totals = np.empty(n_count, dtype=np.float32)
        sku_idx_arr = np.full(n_count, -1, dtype=np.int32)
        sku_map: dict[str, int] = {}
        sku_names: list[str] = []

        pod_names: list[str] = []
        pod_node_indices: list[int] = []
        pod_profiles: list[int] = []
        pod_cpu_reqs: list[float] = []
        pod_ram_reqs: list[float] = []
        pod_phases: list[float] = []
        pod_freqs: list[float] = []
        ou_gpu_list: list[float] = []
        ou_vram_list: list[float] = []
        ou_cpu_list: list[float] = []
        ou_ram_list: list[float] = []
        burst_list: list[float] = []

        line_node_indices: list[int] = []
        line_pod_indices: list[int] = []
        line_allocated_flags: list[bool] = []
        line_profile_ids: list[int] = []
        line_gpu_eqs: list[float] = []
        line_vram_caps: list[float] = []
        line_offsets: list[float] = []

        line_cursor = 0
        pod_cursor = 0

        for n_idx, node in enumerate(nodes):
            n_lines = node.gpuLines
            cnt = len(n_lines)
            node_slices.append((node.name, line_cursor, line_cursor + cnt))
            cpu_caps[n_idx] = max(1e-3, node.cpuCapacityCores)
            ram_caps[n_idx] = max(1e-3, node.ramCapacityMiB)
            has_pods[n_idx] = node.podCount > 0
            gpu_eq_totals[n_idx] = node.totalGpuEquivalents
            vram_cap_totals[n_idx] = sum(l.vramCapacityMiB for l in n_lines)

            if node.gpuProduct != "NONE" and node.totalGpuEquivalents > 0:
                s_idx = sku_map.get(node.gpuProduct)
                if s_idx is None:
                    s_idx = len(sku_names)
                    sku_map[node.gpuProduct] = s_idx
                    sku_names.append(node.gpuProduct)
                sku_idx_arr[n_idx] = s_idx

            local_line_to_pod = [-1] * cnt
            local_line_to_prof = [0] * cnt

            for pod, assigned_local_indices in node_pod_bindings[n_idx]:
                p_idx = pod_cursor
                pod_cursor += 1
                prof_id = PROFILE_NAME_TO_ID.get(
                    pod.util_profile,
                    PROFILE_CPU_ETL if pod.gpu_request == 0 else PROFILE_COMPUTE_BOUND,
                )
                pod_names.append(pod.name)
                pod_node_indices.append(n_idx)
                pod_profiles.append(prof_id)
                pod_cpu_reqs.append(pod.cpu_cores)
                pod_ram_reqs.append(pod.ram_mib)
                pod_phases.append(_deterministic_unit_float(pod.name, 1) * (2.0 * np.pi))
                pod_freqs.append(0.08 + _deterministic_unit_float(pod.name, 2) * 0.18)

                prev = prev_state.get(pod.name)
                if prev is not None:
                    ou_gpu_list.append(prev[0])
                    ou_vram_list.append(prev[1])
                    ou_cpu_list.append(prev[2])
                    ou_ram_list.append(prev[3])
                    burst_list.append(prev[4])
                else:
                    ou_gpu_list.append((_deterministic_unit_float(pod.name, 3) - 0.5) * 1.2)
                    ou_vram_list.append((_deterministic_unit_float(pod.name, 4) - 0.5) * 1.0)
                    ou_cpu_list.append((_deterministic_unit_float(pod.name, 5) - 0.5) * 1.0)
                    ou_ram_list.append((_deterministic_unit_float(pod.name, 6) - 0.5) * 1.0)
                    init_burst = (
                        42.0
                        if (prof_id == PROFILE_BURSTY_INFERENCE and _deterministic_unit_float(pod.name, 7) < 0.35)
                        else 0.0
                    )
                    burst_list.append(init_burst)

                for local_idx in assigned_local_indices:
                    if 0 <= local_idx < cnt:
                        local_line_to_pod[local_idx] = p_idx
                        local_line_to_prof[local_idx] = prof_id

            for l_i, line in enumerate(n_lines):
                line_node_indices.append(n_idx)
                p_id = local_line_to_pod[l_i]
                line_pod_indices.append(p_id)
                line_allocated_flags.append(line.allocated and p_id >= 0)
                line_profile_ids.append(local_line_to_prof[l_i])
                line_gpu_eqs.append(line.gpuEquivalent)
                line_vram_caps.append(float(line.vramCapacityMiB))
                line_offsets.append(
                    (_deterministic_unit_float(f"{node.name}:{line.lineId}", 9) - 0.5) * 2.4
                )

            line_cursor += cnt

        self._node_slices = node_slices
        self._node_cpu_cap = cpu_caps
        self._node_ram_cap = ram_caps
        self._node_has_pods = has_pods
        self._node_gpu_eq_total = gpu_eq_totals
        self._node_vram_cap_total = vram_cap_totals
        self._node_sku_idx = sku_idx_arr
        self._sku_names = sku_names
        if sku_names:
            valid_mask = sku_idx_arr >= 0
            self._sku_total_gpus = np.bincount(
                sku_idx_arr[valid_mask],
                weights=gpu_eq_totals[valid_mask],
                minlength=len(sku_names),
            ).astype(np.float32)
        else:
            self._sku_total_gpus = np.zeros(0, dtype=np.float32)

        self._pod_count = pod_cursor
        self._pod_names = pod_names
        self._pod_node_idx = np.array(pod_node_indices, dtype=np.int32)
        self._pod_profile_id = np.array(pod_profiles, dtype=np.int32)
        self._pod_cpu_req = np.array(pod_cpu_reqs, dtype=np.float32)
        self._pod_ram_req = np.array(pod_ram_reqs, dtype=np.float32)
        self._pod_phase = np.array(pod_phases, dtype=np.float32)
        self._pod_freq = np.array(pod_freqs, dtype=np.float32)
        self._pod_ou_gpu = np.array(ou_gpu_list, dtype=np.float32)
        self._pod_ou_vram = np.array(ou_vram_list, dtype=np.float32)
        self._pod_ou_cpu = np.array(ou_cpu_list, dtype=np.float32)
        self._pod_ou_ram = np.array(ou_ram_list, dtype=np.float32)
        self._pod_burst = np.array(burst_list, dtype=np.float32)

        self._line_count = line_cursor
        self._line_node_idx = np.array(line_node_indices, dtype=np.int32)
        self._line_pod_idx = np.array(line_pod_indices, dtype=np.int32)
        self._line_allocated = np.array(line_allocated_flags, dtype=bool)
        self._line_profile_id = np.array(line_profile_ids, dtype=np.int32)
        self._line_gpu_eq = np.array(line_gpu_eqs, dtype=np.float32)
        self._line_vram_cap = np.array(line_vram_caps, dtype=np.float32)
        self._line_micro_offset = np.array(line_offsets, dtype=np.float32)

        self._total_cluster_gpu_eq = float(np.sum(gpu_eq_totals))
        self._total_cluster_vram_mib = float(np.sum(vram_cap_totals))
        self._total_cluster_cpu_cores = float(np.sum(cpu_caps)) if n_count > 0 else 0.0
        self._total_cluster_ram_mib = float(np.sum(ram_caps)) if n_count > 0 else 0.0

        res = self.step(dt=0.0)
        self.apply_to_nodes(nodes, res)
        return res

    def step(self, dt: float = 1.0) -> TickSimulationResult:
        """Advance simulated clock by `dt` seconds using vectorized SIMD operations."""
        n_count = self._node_count
        if n_count == 0:
            empty = TickSimulationResult(
                node_cpu_util_pct=np.zeros(0, dtype=np.float32),
                node_ram_util_pct=np.zeros(0, dtype=np.float32),
                node_gpu_compute_pct=np.zeros(0, dtype=np.float32),
                node_gpu_vram_pct=np.zeros(0, dtype=np.float32),
                node_is_idle_hoarded=np.zeros(0, dtype=bool),
                line_compute_pct=np.zeros(0, dtype=np.float32),
                line_vram_pct=np.zeros(0, dtype=np.float32),
                cluster_gpu_compute_pct=0.0,
                cluster_gpu_vram_pct=0.0,
                cluster_cpu_util_pct=0.0,
                cluster_ram_util_pct=0.0,
                idle_hoarded_gpus=0.0,
                sku_compute_util_pct={},
            )
            self._last_result = empty
            return empty

        self._sim_time_s += dt
        t = self._sim_time_s
        p_count = self._pod_count
        l_count = self._line_count

        if p_count > 0 and dt > 0.0:
            theta = 0.28
            decay = max(0.0, 1.0 - theta * dt)
            noise_scale = np.float32(np.sqrt(2.0 * theta * dt))
            noise = self._rng.standard_normal((4, p_count), dtype=np.float32)
            self._pod_ou_gpu = self._pod_ou_gpu * decay + noise_scale * noise[0]
            self._pod_ou_vram = self._pod_ou_vram * (1.0 - 0.15 * dt) + np.float32(0.45 * np.sqrt(dt)) * noise[1]
            self._pod_ou_cpu = self._pod_ou_cpu * decay + noise_scale * noise[2]
            self._pod_ou_ram = self._pod_ou_ram * (1.0 - 0.12 * dt) + np.float32(0.40 * np.sqrt(dt)) * noise[3]

            # Update Poisson bursts for bursty-inference pods
            is_bursty = self._pod_profile_id == PROFILE_BURSTY_INFERENCE
            if np.any(is_bursty):
                self._pod_burst *= np.float32(max(0.0, 1.0 - 0.32 * dt))
                rolls = self._rng.random(p_count, dtype=np.float32)
                trigger = is_bursty & (rolls < (0.16 * dt))
                if np.any(trigger):
                    spikes = self._rng.uniform(34.0, 62.0, size=p_count).astype(np.float32)
                    self._pod_burst = np.where(trigger, np.maximum(self._pod_burst, spikes), self._pod_burst)

        if p_count > 0:
            prof = self._pod_profile_id
            wave = np.sin(t * self._pod_freq + self._pod_phase, dtype=np.float32)

            pod_gpu = (
                _GPU_MEAN[prof]
                + _GPU_WAVE_AMP[prof] * wave
                + _GPU_OU_STD[prof] * self._pod_ou_gpu
                + self._pod_burst
            )
            pod_gpu = np.clip(pod_gpu, _GPU_MIN[prof], _GPU_MAX[prof])

            pod_vram = _VRAM_MEAN[prof] + _VRAM_OU_STD[prof] * self._pod_ou_vram
            pod_vram = np.clip(pod_vram, _VRAM_MIN[prof], _VRAM_MAX[prof])

            burst_cpu_boost = np.where(
                prof == PROFILE_BURSTY_INFERENCE,
                self._pod_burst * np.float32(0.0055),
                np.float32(0.0),
            )
            pod_cpu_frac = _CPU_MEAN[prof] + burst_cpu_boost + _CPU_OU_STD[prof] * self._pod_ou_cpu
            pod_cpu_frac = np.clip(pod_cpu_frac, _CPU_MIN[prof], _CPU_MAX[prof])

            pod_ram_frac = _RAM_MEAN[prof] + _RAM_OU_STD[prof] * self._pod_ou_ram
            pod_ram_frac = np.clip(pod_ram_frac, _RAM_MIN[prof], _RAM_MAX[prof])

            pod_cpu_used = self._pod_cpu_req * pod_cpu_frac
            pod_ram_used = self._pod_ram_req * pod_ram_frac

            node_cpu_used = np.bincount(
                self._pod_node_idx, weights=pod_cpu_used, minlength=n_count
            ).astype(np.float32)
            node_ram_used = np.bincount(
                self._pod_node_idx, weights=pod_ram_used, minlength=n_count
            ).astype(np.float32)
        else:
            pod_gpu = np.zeros(0, dtype=np.float32)
            pod_vram = np.zeros(0, dtype=np.float32)
            node_cpu_used = np.zeros(n_count, dtype=np.float32)
            node_ram_used = np.zeros(n_count, dtype=np.float32)

        # Subtle daemon baseline on active nodes (0.8% CPU, 1.5% RAM), 0.3% idle kubelet heartbeat
        base_cpu_pct = np.where(self._node_has_pods, np.float32(0.8), np.float32(0.3))
        base_ram_pct = np.where(self._node_has_pods, np.float32(1.5), np.float32(0.8))

        node_cpu_pct = np.clip((node_cpu_used / self._node_cpu_cap) * 100.0 + base_cpu_pct, 0.0, 100.0)
        node_ram_pct = np.clip((node_ram_used / self._node_ram_cap) * 100.0 + base_ram_pct, 0.0, 100.0)

        if l_count > 0 and p_count > 0:
            safe_p_idx = np.maximum(self._line_pod_idx, 0)
            l_prof = self._line_profile_id
            jitter = np.where(
                l_prof == PROFILE_IDLE_HOARDER,
                self._line_micro_offset * np.float32(0.25),
                self._line_micro_offset,
            )
            raw_line_comp = np.clip(pod_gpu[safe_p_idx] + jitter, _GPU_MIN[l_prof], _GPU_MAX[l_prof])
            raw_line_vram = np.clip(
                pod_vram[safe_p_idx] + self._line_micro_offset * np.float32(0.3),
                _VRAM_MIN[l_prof],
                _VRAM_MAX[l_prof],
            )
            line_compute_pct = np.where(self._line_allocated, raw_line_comp, np.float32(0.0))
            line_vram_pct = np.where(self._line_allocated, raw_line_vram, np.float32(0.0))

            weighted_comp = line_compute_pct * self._line_gpu_eq
            weighted_vram = line_vram_pct * self._line_vram_cap

            node_comp_sum = np.bincount(
                self._line_node_idx, weights=weighted_comp, minlength=n_count
            ).astype(np.float32)
            node_vram_sum = np.bincount(
                self._line_node_idx, weights=weighted_vram, minlength=n_count
            ).astype(np.float32)

            node_gpu_comp_pct = np.where(
                self._node_gpu_eq_total > 0,
                np.clip(node_comp_sum / np.maximum(self._node_gpu_eq_total, 1e-6), 0.0, 100.0),
                np.float32(0.0),
            )
            node_gpu_vram_pct = np.where(
                self._node_vram_cap_total > 0,
                np.clip(node_vram_sum / np.maximum(self._node_vram_cap_total, 1e-6), 0.0, 100.0),
                np.float32(0.0),
            )

            hoarded_mask = self._line_allocated & (line_compute_pct < 15.0)
            idle_hoarded_gpus = float(np.sum(self._line_gpu_eq[hoarded_mask]))
            node_hoarded_counts = np.bincount(
                self._line_node_idx[hoarded_mask], minlength=n_count
            )
            node_is_idle_hoarded = node_hoarded_counts > 0

            cluster_gpu_comp = (
                float(np.sum(weighted_comp)) / self._total_cluster_gpu_eq
                if self._total_cluster_gpu_eq > 0
                else 0.0
            )
            cluster_gpu_vram = (
                float(np.sum(weighted_vram)) / self._total_cluster_vram_mib
                if self._total_cluster_vram_mib > 0
                else 0.0
            )

            sku_comp_dict: dict[str, float] = {}
            if self._sku_names:
                valid_sku = self._node_sku_idx >= 0
                sku_weighted = np.bincount(
                    self._node_sku_idx[valid_sku],
                    weights=node_comp_sum[valid_sku],
                    minlength=len(self._sku_names),
                )
                for idx, s_name in enumerate(self._sku_names):
                    denom = float(self._sku_total_gpus[idx])
                    sku_comp_dict[s_name] = round(float(sku_weighted[idx]) / denom, 2) if denom > 0 else 0.0
        else:
            line_compute_pct = np.zeros(l_count, dtype=np.float32)
            line_vram_pct = np.zeros(l_count, dtype=np.float32)
            node_gpu_comp_pct = np.zeros(n_count, dtype=np.float32)
            node_gpu_vram_pct = np.zeros(n_count, dtype=np.float32)
            node_is_idle_hoarded = np.zeros(n_count, dtype=bool)
            idle_hoarded_gpus = 0.0
            cluster_gpu_comp = 0.0
            cluster_gpu_vram = 0.0
            sku_comp_dict = {s_name: 0.0 for s_name in self._sku_names}

        cluster_cpu_pct = (
            float(np.sum(node_cpu_pct * self._node_cpu_cap)) / self._total_cluster_cpu_cores
            if self._total_cluster_cpu_cores > 0
            else 0.0
        )
        cluster_ram_pct = (
            float(np.sum(node_ram_pct * self._node_ram_cap)) / self._total_cluster_ram_mib
            if self._total_cluster_ram_mib > 0
            else 0.0
        )

        res = TickSimulationResult(
            node_cpu_util_pct=node_cpu_pct,
            node_ram_util_pct=node_ram_pct,
            node_gpu_compute_pct=node_gpu_comp_pct,
            node_gpu_vram_pct=node_gpu_vram_pct,
            node_is_idle_hoarded=node_is_idle_hoarded,
            line_compute_pct=line_compute_pct,
            line_vram_pct=line_vram_pct,
            cluster_gpu_compute_pct=round(cluster_gpu_comp, 2),
            cluster_gpu_vram_pct=round(cluster_gpu_vram, 2),
            cluster_cpu_util_pct=round(cluster_cpu_pct, 2),
            cluster_ram_util_pct=round(cluster_ram_pct, 2),
            idle_hoarded_gpus=round(idle_hoarded_gpus, 2),
            sku_compute_util_pct=sku_comp_dict,
        )
        self._last_result = res
        return res

    def build_node_util_tuples(self, res: TickSimulationResult | None = None) -> list[NodeUtilTuple]:
        """Construct compact 1 Hz NodeUtilTuple list (<350 KB/s at 5,000 nodes)."""
        r = res or self._last_result
        if r is None or self._node_count == 0:
            return []

        cpu_list: list[int] = np.rint(r.node_cpu_util_pct).astype(np.int32).tolist()
        ram_list: list[int] = np.rint(r.node_ram_util_pct).astype(np.int32).tolist()
        comp_list: list[int] = np.rint(r.line_compute_pct).astype(np.int32).tolist()
        vram_list: list[int] = np.rint(r.line_vram_pct).astype(np.int32).tolist()

        slices = self._node_slices
        return [
            (name, cpu_list[i], ram_list[i], comp_list[s:e], vram_list[s:e])  # type: ignore[misc]
            for i, (name, s, e) in enumerate(slices)
        ]

    def apply_to_nodes(
        self,
        nodes: list[NodeSnapshot],
        res: TickSimulationResult | None = None,
    ) -> None:
        """Patch NodeSnapshot and GpuLine objects in-place with latest simulated utilization."""
        r = res or self._last_result
        if r is None or not nodes:
            return

        cpu_list: list[float] = np.round(r.node_cpu_util_pct.astype(np.float64), 1).tolist()
        ram_list: list[float] = np.round(r.node_ram_util_pct.astype(np.float64), 1).tolist()
        gpu_comp_list: list[float] = np.round(r.node_gpu_compute_pct.astype(np.float64), 1).tolist()
        gpu_vram_list: list[float] = np.round(r.node_gpu_vram_pct.astype(np.float64), 1).tolist()
        hoard_list: list[bool] = r.node_is_idle_hoarded.tolist()
        line_comp_list: list[float] = np.round(r.line_compute_pct.astype(np.float64), 1).tolist()
        line_vram_list: list[float] = np.round(r.line_vram_pct.astype(np.float64), 1).tolist()

        for i, node in enumerate(nodes):
            node.cpuUtilPct = cpu_list[i]
            node.ramUtilPct = ram_list[i]
            node.avgGpuComputeUtilPct = gpu_comp_list[i]
            node.avgGpuVramUtilPct = gpu_vram_list[i]
            node.isIdleHoarded = hoard_list[i]
            _, start, _ = self._node_slices[i]
            for offset, line in enumerate(node.gpuLines):
                idx = start + offset
                line.computeUtilPct = line_comp_list[idx]
                line.vramUtilPct = line_vram_list[idx]
