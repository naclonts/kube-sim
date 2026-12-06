# Handoff: KWOK `v0.8.0` Docker Cutover & Pluggable Scheduling Strategies

## 1. What Is Completed & Verified (Green Tests & Build)

1. **Removed Fake `kube-sim.io/v1alpha1 Workload` YAML & Added Real `ownerReferences` Support**
   - `backend/app/manifests.py`, `backend/app/state_manager.py`, `backend/app/main.py`, `backend/app/k8s_parser.py`, `ui/src/components/YamlInspectorDrawer.tsx`.
   - `GET /api/yaml/workload/{workload_id}` no longer synthesizes a fake `kube-sim.io/v1alpha1` `Workload` header or fake `spec.gangScheduling`. It renders real Kubernetes manifests only (`Deployment` / `ReplicaSet` / `Job` resolved via `ownerReferences` when present, followed by constituent `v1/Pod` manifests).
   - `parse_k8s_pod` now groups `Deployment`/`ReplicaSet`/`Job` pods automatically by owner name when `kube-sim.io/workload-id` is omitted.
   - Covered by unit tests in `backend/tests/test_yaml_endpoints.py` and `ui/src/test/workloadsYaml.test.tsx`.

2. **Upgraded KWOK to `v0.8.0` & Configured Unified Docker Control Plane (`v1.36.1` + `Kueue` + `JobSet`)**
   - `scripts/install-kwok.sh`, `Makefile`, `README.md`, `docs/ARCHITECTURE.md` bumped to KWOK `v0.8.0` (bundles Kubernetes `v1.36.1`, `kueue v0.18.1`, and `jobset v0.12.0`).
   - `infra/kwok/kwokctl-config.yaml` + `infra/kwok/kube-scheduler-config.yaml` + `scripts/cluster.sh` cut over to **`--runtime=docker`**:
     - Enables both K8s `v1.36.1` native gang scheduling (`scheduling.k8s.io/v1alpha2=true`, `GenericWorkload=true,GangScheduling=true,WorkloadWithJob=true`), `kueue`, and `jobset` in one unified cluster (`ClusterProfile = "default"`), plus `default-scheduler` (`LeastAllocated` spread) and `binpack-scheduler` (`MostAllocated` bin-pack) profiles.
     - Fixed the `--runtime=docker` kubeconfig path across `scripts/cluster.sh`, `scripts/seed.sh`, `scripts/seeder/kube_sim_seeder/cli.py`, and `backend/app/config.py` to use host `.kwok/clusters/kube-sim/kubeconfig.yaml` without overwriting container-mounted `.kwok/clusters/kube-sim/kubeconfig`.
     - `scripts/cluster.sh up` bootstraps `PriorityClass`es (`kube-sim-{critical,high,normal,spot}`) and waits for Kueue/JobSet CRDs & webhooks.

3. **Full Architecture Plan & Initial Frontend Wire Types**
   - Full implementation spec saved in [`docs/SCHEDULING_STRATEGIES_PLAN.md`](./SCHEDULING_STRATEGIES_PLAN.md) with all product decisions confirmed:
     1. Default strategy: **`kueue`** (with `k8s-native` and `raw` selectable).
     2. Include **`Spread` vs `Bin-Pack`** node-scoring toggle now.
     3. Seed the **3-queue Kueue Cohort** (`cq-training`, `cq-inference`, `cq-opportunistic` in cohort `"gpu-fleet"` with borrowing & preemption).
     4. Include interactive **Evict / Delete Workload** (`DELETE /api/workloads/{workload_id}`) in UI & backend.
   - `ui/src/types/cluster.ts`, `ui/src/api/client.ts`, `ui/src/utils/format.ts`, and `ui/src/mock/offlineSimulator.ts` already include the new strategy/queue/eviction TypeScript interfaces, API helpers (`applyScenarioPreset` options + `deleteWorkload`), and `QUOTA_QUEUED` / `PREEMPTED` formatting metadata.

---

## 2. What Remains to Implement Next Session

Follow Sections 4–8 of [`docs/SCHEDULING_STRATEGIES_PLAN.md`](./SCHEDULING_STRATEGIES_PLAN.md) across three clean parallel work packages:

1. **Seeder Strategy Drivers (`scripts/seeder/`, `scripts/seed.sh`, `scripts/run.sh`)**:
   - Add `--strategy <kueue|k8s-native|raw>` (default `kueue`) and `--scoring <spread|binpack>` (default `spread`) to `scripts/seed.sh` & `scripts/seeder/kube_sim_seeder/cli.py`.
   - Remove remaining static `spec.schedulingGates: [{"name": "kube-sim.io/gang-quorum"}]` from `scripts/seeder/kube_sim_seeder/scenarios.py`.
   - Implement `scripts/seeder/kube_sim_seeder/strategies/{kueue,k8s_native,raw}.py`:
     - `kueue`: seed `kueue.x-k8s.io/v1beta2` `Topology` (`kube-sim-fabric`), 6 `ResourceFlavor`s, 3-queue cohort (`cq-training`, `cq-inference`, `cq-opportunistic` + matching `LocalQueue`s), and `batch/v1 Job` / `jobset.x-k8s.io/v1alpha2 JobSet` workloads with TAS annotations.
     - `k8s-native`: seed `scheduling.k8s.io/v1alpha2` `Workload` + `PodGroup` (`gang.minCount`) + `batch/v1 Job` (`spec.schedulingGroup.podGroupName`) + `Deployment`s.
     - `raw`: seed `Job`s/`Deployment`s without `PodGroup` or `queue-name` to demonstrate partial-gang deadlocks.

2. **Backend Watchers, Diagnostics & Eviction API (`backend/`)**:
   - Add `SchedulingStrategyId`, `ScoringProfileId`, `QueueSummary`, `QUOTA_QUEUED`, `PREEMPTED`, and strategy fields to `backend/app/schemas.py`.
   - Watch `Jobs`, `JobSets`, `scheduling.k8s.io/v1alpha2 PodGroups`, and `kueue.x-k8s.io/v1beta2 Workloads`/`ClusterQueues` in `backend/app/state_manager.py` (including synthesizing virtual pod blueprints for suspended 0-pod Kueue `Job`s so X-Ray node-fit works on queued jobs).
   - Extend `yaml_for_workload` to include `PodGroup` / K8s `Workload` / Kueue `Workload` manifests.
   - Pass `--strategy` & `--scoring` in `POST /api/scenarios/{preset_id}/apply`, implement `DELETE /api/workloads/{workload_id}`, and sync Kueue `ClusterQueue` nominal quota on `POST/DELETE /api/nodes`.

3. **Frontend Strategy Controls, Queue Strip & Eviction UX (`ui/`)**:
   - Wire `activeStrategy`, `scoringProfile`, `queues`, and `evictWorkload(workloadId)` in `ui/src/store/clusterStore.ts` and `ui/src/mock/offlineSimulator.ts` (tightening the optional `?` fields in `ui/src/types/cluster.ts` back to required once populated).
   - Add the Strategy (`Kueue` | `K8s Native Gang` | `Raw`) & Scoring (`Spread` | `Bin-Pack`) controls in `ui/src/components/ScenarioControls.tsx` / `TopHeaderBar.tsx`.
   - Add the Kueue 3-queue cohort quota strip, `Partial Deadlock` / queue admission badges, and one-click **Evict Workload** button in `ui/src/components/WorkloadsPanel.tsx` & `WorkloadsFocusView.tsx`.
   - Run full-stack live verification (`./scripts/cluster.sh up` + seeding all 3 strategies + testing live gang unblocking on workload eviction / node add).
