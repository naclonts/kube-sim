from __future__ import annotations

import json
import unittest

from kube_sim_seeder.scenarios import VALID_PRESETS, WORKLOAD_NAMESPACE, generate_scenario

REQUIRED_NODE_LABELS = {
    "kubernetes.io/os",
    "kubernetes.io/arch",
    "kubernetes.io/hostname",
    "topology.kubernetes.io/zone",
    "kube-sim.io/spine",
    "topology.kubernetes.io/rack",
    "kube-sim.io/node-pool",
    "kube-sim.io/network-tier",
    "nvidia.com/gpu.present",
    "nvidia.com/gpu.product",
    "nvidia.com/gpu.memory",
    "nvidia.com/gpu.count",
    "kube-sim.io/gpu-mode",
    "nvidia.com/mig.strategy",
    "kube-sim.io/nvlink-domain-size",
    "kube-sim.io/hourly-cost-usd",
}


class TestScenarioBlueprints(unittest.TestCase):
    def test_all_presets_satisfy_contract(self) -> None:
        expected_nodes = {
            "empty": 0,
            "default-500": 500,
            "fragmented-hotspot": 500,
            "stress-2500": 2500,
            "stress-5000": 5000,
        }
        for preset in VALID_PRESETS:
            plan = generate_scenario(preset)
            self.assertEqual(len(plan.nodes), expected_nodes[preset])

            node_caps: dict[str, dict[str, int]] = {}
            for node in plan.nodes:
                self.assertEqual(node.annotations.get("kwok.x-k8s.io/node"), "fake")
                self.assertTrue(REQUIRED_NODE_LABELS.issubset(node.labels.keys()))
                if node.labels["kube-sim.io/gpu-mode"] == "mig":
                    layout = json.loads(node.annotations["kube-sim.io/mig-layout"])
                    self.assertEqual(len(layout), 8)
                elif node.labels["kube-sim.io/gpu-mode"] == "time-sliced":
                    self.assertEqual(node.annotations.get("kube-sim.io/time-slice-replicas"), "4")

                parsed_cap: dict[str, int] = {}
                for k, v in node.capacity.items():
                    parsed_cap[k] = int(v[:-2]) if v.endswith("Gi") else int(v)
                node_caps[node.name] = parsed_cap

            # Verify no duplicate pod names & no baseline node over-commitment
            all_pods = (
                plan.baseline_running_pods
                + plan.scheduled_running_pods
                + plan.pending_gang_pods
                + plan.unschedulable_pods
            )
            names = [p["metadata"]["name"] for p in all_pods]
            self.assertEqual(len(names), len(set(names)))

            used: dict[str, dict[str, int]] = {n.name: {} for n in plan.nodes}
            for pod in plan.baseline_running_pods:
                self.assertEqual(pod["metadata"]["namespace"], WORKLOAD_NAMESPACE)
                self.assertIn("kube-sim.io/workload-id", pod["metadata"]["labels"])
                self.assertIn("kube-sim.io/util-profile", pod["metadata"]["annotations"])
                nn = pod["spec"]["nodeName"]
                reqs = pod["spec"]["containers"][0]["resources"]["requests"]
                limits = pod["spec"]["containers"][0]["resources"]["limits"]
                self.assertEqual(reqs, limits)
                for k, v in reqs.items():
                    val = int(v[:-2]) if v.endswith("Gi") else int(v)
                    used[nn][k] = used[nn].get(k, 0) + val

            for nn, u in used.items():
                for k, val in u.items():
                    self.assertLessEqual(val, node_caps[nn][k], f"{preset}: {nn} overcommitted {k}")

            # Verify all 5 unschedulable pathology archetypes are represented
            if preset == "empty":
                self.assertFalse(all_pods)
                continue
            unsched_ids = {
                p["metadata"]["labels"]["kube-sim.io/workload-id"]
                for p in plan.unschedulable_pods
            }
            for tag in ("frag", "nvlink", "cpustrand", "ramstrand", "mig", "topo", "exhaust"):
                self.assertTrue(
                    any(tag in wid for wid in unsched_ids),
                    f"Missing pathology '{tag}' in preset {preset}",
                )


if __name__ == "__main__":
    unittest.main()
