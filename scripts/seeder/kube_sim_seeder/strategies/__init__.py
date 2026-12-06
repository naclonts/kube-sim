from kube_sim_seeder.strategies.k8s_native import KubernetesNativeStrategy
from kube_sim_seeder.strategies.kueue import KueueStrategy
from kube_sim_seeder.strategies.raw import RawStrategy


STRATEGIES = {
    driver.strategy_id: driver
    for driver in (KueueStrategy(), KubernetesNativeStrategy(), RawStrategy())
}
