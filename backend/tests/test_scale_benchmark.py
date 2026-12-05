"""5,000-node stress benchmark verifying <5ms NumPy step and <20ms full tick latency."""

from __future__ import annotations

import time

from app.demo_generator import generate_synthetic_cluster
from app.state_manager import ClusterStateManager


def test_5000_node_tick_and_xray_performance() -> None:
    nodes, pods = generate_synthetic_cluster("stress-5000")
    assert len(nodes) == 5000

    mgr = ClusterStateManager(enable_background_loops=False)
    snap = mgr.load_raw_cluster_state(
        nodes, pods, cluster_connected=True, active_preset="stress-5000"
    )

    assert snap.metrics.nodeCount == 5000
    assert snap.metrics.totalGpuEquivalents > 20000
    assert snap.metrics.idleHoardedGpus > 0

    # Check utilization profile realism across lines
    idle_lines = [
        l for n in snap.nodes for l in n.gpuLines if l.allocated and l.utilProfile == "idle-hoarder"
    ]
    compute_lines = [
        l for n in snap.nodes for l in n.gpuLines if l.allocated and l.utilProfile == "compute-bound"
    ]
    assert idle_lines and all(0.0 <= l.computeUtilPct <= 7.0 for l in idle_lines)
    assert compute_lines and all(74.0 <= l.computeUtilPct <= 99.5 for l in compute_lines)

    # Warmup tick
    mgr.step_simulation(dt=1.0)

    # Benchmark 10 pure NumPy simulation steps
    t0 = time.perf_counter()
    for _ in range(10):
        sim_res = mgr._simulator.step(dt=1.0)
    numpy_avg_ms = ((time.perf_counter() - t0) / 10.0) * 1000.0

    # Benchmark 10 full ticks (NumPy step + ClusterMetrics + 5,000 NodeUtilTuples + JSON serialization)
    t1 = time.perf_counter()
    tick_payload = ""
    for _ in range(10):
        sim_res, metrics = mgr.step_simulation(dt=1.0)
        tick_payload = mgr._serialize_tick_message(sim_res, metrics)
    full_tick_avg_ms = ((time.perf_counter() - t1) / 10.0) * 1000.0

    # Benchmark 5,000-node X-Ray diagnosis
    t2 = time.perf_counter()
    diag = mgr.diagnose("wl-unsched-frag-h100")
    xray_ms = (time.perf_counter() - t2) * 1000.0

    assert len(diag.nodeEvaluations) == 5000
    assert numpy_avg_ms < 5.0, f"Expected <5ms NumPy step, got {numpy_avg_ms:.2f}ms"
    assert full_tick_avg_ms < 20.0, f"Expected <20ms full tick, got {full_tick_avg_ms:.2f}ms"
    assert len(tick_payload.encode("utf-8")) < 358_400, (
        f"Expected <350 KiB uncompressed tick payload, got {len(tick_payload.encode('utf-8'))} B"
    )
    print(
        f"\n[5,000-node benchmark] numpy_step={numpy_avg_ms:.2f}ms, "
        f"full_serialized_tick={full_tick_avg_ms:.2f}ms ({len(tick_payload) / 1024:.1f} KiB), "
        f"xray_5000_nodes={xray_ms:.2f}ms"
    )
