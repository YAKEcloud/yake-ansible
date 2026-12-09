# clusterapi_cluster

This role creates a Kubernetes cluster on OpenStack using Cluster API (CAPO). It is used to provision the garden cluster that hosts the Gardener Operator.

## What this role does

1. Generates OpenStack credentials (`clouds.yaml`) and creates the corresponding Kubernetes secret.
2. Looks up the external network ID from OpenStack.
3. Creates an OpenStack SSH key pair and saves the private key to `/var/lib/yake/`.
4. Generates the cluster manifest using `clusterctl generate cluster` and applies it to the management cluster.
5. Waits for the Kubernetes API to become available and saves the kubeconfig.
6. Installs the selected CNI (Cilium or Calico).
7. Deploys the OpenStack Cloud Controller Manager (CCM) and Cinder CSI driver.

## Rolling out flavor/image changes

Cluster API only triggers a rollout of a `MachineDeployment`/`KubeadmControlPlane` when the *name* of the
referenced `OpenStackMachineTemplate` changes, not when the template's content changes, and labels/annotations
on the template are explicitly ignored for this comparison. To make in-place edits (e.g. bumping
`clusterapi_cluster_worker_machine_flavor` or a worker's `image_id`) actually roll the machines, this role derives
the `OpenStackMachineTemplate` name from a hash of its meaningful content (flavor, image, ssh key, root volume,
server group). Changing any of those values on a re-run produces a new template name, which CAPI picks up as a
required rollout automatically. The same applies to the `KubeadmConfigTemplate` of the workers (name
`<cluster>-md-<hash>`), so changes to NTP, proxy, hosts entries, registry mirrors or the CA roll out to the workers.

`clusterapi_cluster_kubernetes_version` does not need this trick, it's compared directly on
`KubeadmControlPlane`/`MachineDeployment` and already triggers a rollout on change.

Old, no-longer-referenced `OpenStackMachineTemplate` objects left behind after such a rollout (Cluster API doesn't
garbage-collect them outside of ClusterClass-managed clusters) are deleted automatically on every run: the role
compares what's currently in the cluster against the freshly generated manifest and removes anything under this
cluster's name that isn't referenced anymore, so the cluster always matches what `group_vars` describes. Templates
that a MachineSet with replicas still references (an old MachineSet of a paused rollout, for example) are kept until
the MachineSet has no replicas left. The same applies to `KubeadmConfigTemplate` objects. Disable
via `clusterapi_cluster_stale_machine_template_cleanup_enabled: false` if you'd rather clean these up manually.

## Requirements

- A management cluster with Cluster API and the CAPO provider initialized.
- The kubeconfig for the management cluster at `/var/lib/yake/kubeconfig.clusterapi`.
- A GardenLinux or Ubuntu Glance image uploaded to OpenStack.

## Variables

### OpenStack Credentials

| Variable | Default | Description |
|----------|---------|-------------|
| `clusterapi_cluster_openstack_auth_url` | `""` | Keystone URL. |
| `clusterapi_cluster_openstack_application_credential_id` | `""` | Application credential ID. |
| `clusterapi_cluster_openstack_application_credential_secret` | `""` | Application credential secret. |
| `clusterapi_cluster_openstack_domain_name` | `""` | OpenStack domain name. |
| `clusterapi_cluster_openstack_region_name` | `""` | OpenStack region. |
| `clusterapi_cluster_openstack_cacert` | `""` | PEM-encoded CA certificate (optional). |
| `clusterapi_cluster_openstack_external_network` | `public` | Name of the external network for floating IPs. |
| `clusterapi_cluster_openstack_loadbalancer_provider` | `ovn` | Load balancer provider for the API server load balancer. |
| `clusterapi_cluster_lb_provider` | `""` | Octavia provider for `LoadBalancer` services (for example `amphora`, `ovn`). Empty keeps the cloud controller default (`amphora`). See `docs/pages/configuration.md`. |
| `clusterapi_cluster_lb_method` | `""` | Load balancing algorithm. Empty: `ROUND_ROBIN`, or `SOURCE_IP_PORT` for `ovn`. |
| `clusterapi_cluster_openstack_loadbalancer_allowed_cidrs` | `[]` | Source CIDRs allowed to reach the API server load balancer. Empty allows all. If set, include the management cluster, the Ansible host and the garden cluster nodes, otherwise they lose access to the API server. |
| `clusterapi_cluster_openstack_loadbalancer_monitor_delay` | `5` | Seconds between health probes against each API server LB member. |
| `clusterapi_cluster_openstack_loadbalancer_monitor_timeout` | `5` | Seconds a health probe waits before timing out. |
| `clusterapi_cluster_openstack_loadbalancer_monitor_max_retries` | `1` | Successful probes required before a member flips to `ONLINE`. Kept low to shrink the race window where a joining control-plane node hits an LB with zero healthy members ("connection refused" during `kubeadm join --control-plane`). |

### Cluster

| Variable | Default | Description |
|----------|---------|-------------|
| `clusterapi_cluster_name` | `garden` | Cluster name and prefix for all created resources. |
| `clusterapi_cluster_kubernetes_version` | see defaults | Kubernetes version. |

### Machines

| Variable | Default | Description |
|----------|---------|-------------|
| `clusterapi_cluster_openstack_image_id` | `""` | Glance image UUID for all nodes. |
| `clusterapi_cluster_openstack_ssh_key_name` | `{{ clusterapi_cluster_name }}` | OpenStack SSH key pair name. |
| `clusterapi_cluster_control_plane_machine_count` | `3` | Number of control plane nodes. |
| `clusterapi_cluster_control_plane_machine_flavor` | `SCS-2V-4` | OpenStack flavor for control plane nodes. |
| `clusterapi_cluster_worker_machine_flavor` | `SCS-4V-8` | OpenStack flavor for worker nodes. |
| `clusterapi_cluster_control_plane_root_volume_size` | `20` | Control-plane root volume size in GiB. Holds this cluster's own kubeadm/etcd data, so keep some headroom for etcd growth as the fleet grows. |
| `clusterapi_cluster_worker_root_volume_size` | `20` | Worker root volume size in GiB. Workload data lives on Cinder-backed PVCs, not here - workers mainly just need room for container images. |
| `clusterapi_cluster_root_volume_type` | `__DEFAULT__` | Cinder volume type. |
| `clusterapi_cluster_openstack_availability_zones` | `[nova]` | Availability zones for control plane nodes. |
| `clusterapi_cluster_control_plane_machine_health_check_enabled` | `true` | Deploy a MachineHealthCheck for control-plane nodes so a Machine that never registers a Node (e.g. a permanently failed `kubeadm join`) is automatically replaced instead of hanging forever. |
| `clusterapi_cluster_control_plane_machine_health_check_unhealthy_timeout` | `300s` | How long a control-plane Machine may report `Ready=Unknown/False` before the MachineHealthCheck marks it unhealthy. |
| `clusterapi_cluster_control_plane_remediation_max_retry` | `3` | Max number of remediation retries KubeadmControlPlane performs for a control-plane Machine before giving up. |
| `clusterapi_cluster_control_plane_remediation_retry_period_seconds` | `120` | Minimum time between two remediation retries. |
| `clusterapi_cluster_worker_machine_health_check_enabled` | `true` | Deploy one MachineHealthCheck per worker MachineDeployment, so a worker whose server failed (for example ERROR after an OpenStack API error) or whose Node turned unhealthy is replaced instead of waiting for a human. |
| `clusterapi_cluster_worker_machine_health_check_unhealthy_timeout` | `300s` | How long a worker Machine may report `Ready=Unknown/False` before it is remediated. |
| `clusterapi_cluster_worker_machine_health_check_node_startup_timeout` | `20m` | How long a new worker Machine may take to register its Node; a server that never boots is caught by this timer. |
| `clusterapi_cluster_worker_machine_health_check_max_unhealthy` | `40%` | Remediation stops while more workers of a deployment are unhealthy than this, so an outage of the whole cloud does not delete every worker (40% allows 1 of 3). |
| `clusterapi_cluster_worker_node_drain_timeout_seconds` | `600` | How long deleting a worker Machine may spend draining its Node; `0` means no limit. On an unreachable Node, Pods stay Terminating until their grace period ends, so without a limit a remediation can wait indefinitely. |
| `clusterapi_cluster_worker_node_volume_detach_timeout_seconds` | `600` | How long deleting a worker Machine may wait for its volumes to detach; `0` means no limit. |
| `clusterapi_cluster_rollout_wait_timeout_seconds` | `3600` | How long the role waits, per resource, for the control plane and each worker deployment to finish rolling out (all Machines up to date and ready). Returns as soon as that is the case; a rollout that does not finish in time fails the run. Raise it for large pools. |
| `clusterapi_cluster_control_plane_remediation_min_healthy_period_seconds` | `3600` | Time after which a new failure is treated as unrelated to a previous remediation (retry counter resets). |
| `clusterapi_cluster_control_plane_server_group_enabled` | `true` | Place control-plane machines in an OpenStack server group so they're spread across hypervisors. |
| `clusterapi_cluster_control_plane_server_group_policy` | `soft-anti-affinity` | Server group policy for control-plane machines. `soft-anti-affinity` prefers separate hosts without hard-failing scheduling on clouds with few hypervisors (unlike `anti-affinity`). |
| `clusterapi_cluster_worker_server_group_enabled` | `true` | Place worker machines in an OpenStack server group so they're spread across hypervisors. |
| `clusterapi_cluster_worker_server_group_policy` | `soft-anti-affinity` | Server group policy for worker machines. |
| `clusterapi_cluster_stale_machine_template_cleanup_enabled` | `true` | Delete `OpenStackMachineTemplate` and `KubeadmConfigTemplate` objects that neither the cluster nor a MachineSet with replicas references after a rollout (see "Rolling out flavor/image changes" below). |
| `clusterapi_cluster_secrets_encryption_enabled` | `false` | Encrypt Secrets at rest in etcd (`secretbox`). The key is generated once, stored in the Secret `<name>-encryption-config` of the management cluster and in `/var/lib/yake/encryption-key.<name>` (back it up), and never replaced. Enabling it on an existing cluster rolls the control plane once and then rewrites all Secrets one time. |

The health check timeouts accept seconds or a duration made of `h`, `m` and `s` parts (`300s`, `20m`, `1h30m`). They are converted to the `*Seconds` fields of the `cluster.x-k8s.io/v1beta2` MachineHealthCheck.

Worker node deployments support multiple pools across failure domains:

```yaml
clusterapi_cluster_worker_machine_deployments:
  - name: md-0
    replicas: 3
    failure_domain: nova
    image_id: "{{ clusterapi_cluster_openstack_image_id }}"
```

To specify different failure domains for machines and their volumes use:

```yaml
clusterapi_cluster_worker_machine_deployments:
  - name: md-0
    replicas: 3
    failure_domain: nova
    root_volume_failure_domain: cinder
    image_id: "{{ clusterapi_cluster_openstack_image_id }}"
```

Make sure to also specify
`clusterapi_cluster_openstack_ignore_volume_az: "true"`, so that the cinder-csi
does not expose it on the PV, causing an AZ mismatch.

### Networking

Two networking approaches are available and are mutually exclusive.

**Managed subnets:** CAPO creates a new network and subnet:

```yaml
clusterapi_cluster_openstack_managed_subnets:
  - cidr: "192.168.0.0/24"
    dns_nameservers:
      - "1.1.1.1"
```

**Existing subnets:** Reference a pre-existing subnet by its OpenStack UUID. This is the preferred approach when subnets are allocated from an OpenStack subnet pool, since the pool allocation must happen before cluster creation. DNS nameservers are configured on the subnet in OpenStack and do not need to be set here.

```yaml
clusterapi_cluster_openstack_subnets:
  - id: "existing-subnet-uuid"
```

Up to two subnets can be listed (one IPv4 and one IPv6 for dual-stack clusters).

### CNI

| Variable | Default | Description |
|----------|---------|-------------|
| `clusterapi_cluster_network` | `cilium` | CNI plugin: `cilium` or `calico`. |
| `clusterapi_cluster_cilium_version` | see defaults | Cilium Helm chart version. |
| `clusterapi_cluster_calico_version` | see defaults | Calico (tigera-operator) Helm chart version. |

The `node.cilium.io/agent-not-ready` taint is only set for `cilium`.

### Container Registry Mirrors

All nodes are configured to pull images through the OSISM registry cache by default (TLS is verified). Override these variables to point to your own mirrors, an empty value disables a mirror:

| Variable | Default |
|----------|---------|
| `clusterapi_cluster_container_registry_cache_dockerhub` | `https://registry.osism.cloud/v2/dockerhub` |
| `clusterapi_cluster_container_registry_cache_k8s` | `https://registry.osism.cloud/v2/k8s` |
| `clusterapi_cluster_container_registry_cache_ghcr` | `https://registry.osism.cloud/v2/ghcr` |
| `clusterapi_cluster_container_registry_cache_gcr` | `https://registry.osism.cloud/v2/gcr` |
| `clusterapi_cluster_container_registry_cache_quay` | `https://registry.osism.cloud/v2/quay` |
| `clusterapi_cluster_container_registry_cache_pkg` | `https://registry.osism.cloud/v2/pkg` |

## Files written

| Path | Description |
|------|-------------|
| `/var/lib/yake/kubeconfig.garden` | Kubeconfig for the created cluster. |
| `/var/lib/yake/<cluster-name>` | Private SSH key for node access. |
| `/var/lib/yake/<cluster-name>.pub` | Public SSH key. |
