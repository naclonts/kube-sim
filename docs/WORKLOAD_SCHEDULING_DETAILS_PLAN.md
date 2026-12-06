# Workload Scheduling Details

Help users answer two questions from the simulator’s workload view. Why is this workload waiting, and which Kubernetes objects explain that decision?

## Design

- Add a **Scheduling details** section to the expanded workload row. Keep the existing queue and admission badges as the quick summary. For Kueue workloads, show the condition, reason, and full controller message, including while the Job or JobSet is suspended and has no Pods. For admitted workloads, show the assigned ResourceFlavor per PodSet and topology placement when available.
- Show the related objects by kind and name, with actions to inspect their YAML. Start with the owning Job or JobSet, the Kueue Workload, and the LocalQueue and ClusterQueue it uses. Include ResourceFlavors when referenced by an admission assignment. Label the object **Kueue Workload** and use `workloads.kueue.x-k8s.io` in copyable commands so Kubernetes resolves the intended API group.
- Reuse the existing scheduling state and YAML inspector. The workload view already shows the selected Kueue message as `schedulerMessage` on pending rows. The workload YAML bundle can already include the controller, Kueue Workload, and LocalQueue. Start by exposing the condition and its source object together, then add the queue and flavor drill-down. Native gang workloads can use the same section for their PodGroup and scheduling condition.

## Verification

- Use `train-jobset1` or an equivalent JobSet asking for whole GPUs with an ineligible MIG pool. The expanded row should show `QuotaReserved=False` and the insufficient-quota message directly from Kueue. In the live example, the leader requested three `nvidia.com/gpu` and `rf-a100-mig` had zero quota for that resource. Confirm the details appear before any Pods exist.
- Open the Kueue Workload YAML and verify its API group, object name, and status match the row. Check an admitted workload for its assigned flavor and a workload without Kueue data for graceful omission of the Kueue details.
