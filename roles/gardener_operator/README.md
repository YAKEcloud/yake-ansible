# gardener_operator

This role deploys the Gardener Operator on an existing Kubernetes cluster and configures the full Gardener control plane, including cloud profiles, managed seeds, Dex, and all required extensions.

## What this role does

1. Creates the `garden` namespace and installs the Gardener Operator via Helm from the OCI registry.
2. Renders and applies the `Garden` resource, which triggers the Operator to bootstrap the virtual garden (etcd, API server, controller manager, scheduler, dashboard).
3. Deploys all configured extensions as `Extension` resources: the OpenStack provider, networking plugins, OS extensions, DNS and certificate services, and optionally registry cache and OIDC service.
4. Creates cloud profiles and configures DNS and backup credentials.
5. Waits for the virtual garden to become ready and saves the kubeconfig to `/var/lib/yake/gardener-operator/kubeconfig.vgarden`.
6. Creates a Garden project and configures the internal seed.
7. Creates managed seed shoots and registers them as Gardener seeds.

## Requirements

- A running Kubernetes cluster with a kubeconfig at `/var/lib/yake/kubeconfig.garden`.
- OpenStack Designate (or another supported DNS provider) with a zone that matches `gardener_operator_garden_url`.
- Machine images uploaded to Glance for all configured cloud profiles.

> [!NOTE]
> Since Gardener v1.142.0, nginx-ingress is no longer deployed into the garden runtime
> cluster; Gardener's own components are exposed through the shared Istio ingressgateway
> (`Gateway`/`VirtualService`/`DestinationRule` in the `garden` namespace) instead. Dex is
> not a Gardener component and is therefore exposed the same way by this role (see
> `roles/gardener_operator/tasks/dex.yml`), not via a Kubernetes `Ingress`.

## Variables

### Core

| Variable | Default | Description |
|----------|---------|-------------|
| `gardener_operator_version` | see defaults | Gardener Operator Helm chart version. |
| `gardener_operator_garden_url` | `example.com` | Base domain. Wildcard DNS for this domain must point to the garden ingress. Must be changed, the run fails with `example.com`. |
| `gardener_operator_nodes_cidr` | `""` | Nodes CIDR of the garden cluster. Empty detects it from the first node's InternalIP (as /24). Set it if the nodes do not share that /24. |
| `gardener_operator_ops_toolbelt_version` | see defaults | Image tag of the ops-toolbelt used for dashboard terminals. |
| `gardener_operator_kubernetes_version` | see defaults | Kubernetes version for the internal seed shoot. |
| `gardener_operator_login_check_enabled` | `true` | Fail the role if `https://dashboard.<garden_url>/auth` does not redirect to Dex, i.e. a dashboard login would fail (e.g. "Issuer not available"). |
| `gardener_operator_login_check_validate_certs` | `true` | Verify the TLS certificate of the dashboard during the login check. Set to `false` for ACME staging or a generated CA. |
| `gardener_operator_virtual_garden_high_availability` | `false` | Sets `spec.virtualCluster.controlPlane.highAvailability` in the Garden: 3 replicas each for etcd main and events (instead of 1), the virtual kube-apiserver and the gardener-apiserver (instead of 2), spread over nodes (and zones). Use at least 3 worker nodes, so that each replica gets its own node. Gardener does not support disabling it again. Switching an existing installation makes the Gardener API unavailable for a few minutes, see [operations](https://github.com/YAKEcloud/yake-ansible/blob/main/docs/pages/operations.md#switching-the-virtual-garden-to-high-availability). |
| `gardener_operator_networking_type` | `cilium` | Default CNI for shoots: `cilium` or `calico`. |
| `gardener_operator_garden_cluster_admin_email` | `admin@example.com` | Cluster-admin email for the Gardener dashboard; also the default sole member of `gardener_operator_managed_seeds_project`. |
| `gardener_operator_managed_seeds_project` | `{name: seeds, members: [{email: gardener_operator_garden_cluster_admin_email, role: admin, roles: [serviceaccountmanager]}]}` | The `name`/`members` of the `garden` namespace Project used internally for `gardener_operator_managed_seeds` (its namespace is always `garden`, not configurable). Same member entry format as `gardener_operator_projects` below. Adding someone to `gardener_operator_dex.static_passwords` does **not** put them here - the two are independent, so a new Dex user gets no project access unless you explicitly add them to a project's member list. |
| `gardener_operator_projects` | `[]` | Additional, independent Gardener Projects for regular tenants (unrelated to managed seeds). See below. |

### OpenStack Credentials

| Variable | Description |
|----------|-------------|
| `gardener_operator_openstack_auth_url` | Keystone URL. |
| `gardener_operator_openstack_project_name` | OpenStack project name. |
| `gardener_operator_openstack_domain_name` | OpenStack domain name. |
| `gardener_operator_openstack_region_name` | OpenStack region. |
| `gardener_operator_openstack_application_credential_id` | Application credential ID. |
| `gardener_operator_openstack_application_credential_name` | Application credential name. |
| `gardener_operator_openstack_application_credential_secret` | Application credential secret. |
| `gardener_operator_openstack_cacert` | PEM-encoded CA certificate (optional). |
| `gardener_operator_openstack_zones` | List of availability zones. |

`gardener_operator_provider_openstack_helm_values` is merged as-is into the `provider-openstack` extension's Helm chart values (empty by default, no override). Use it for anything the chart supports but this role doesn't expose directly, e.g. the etcd storage class provisioned for shoot control planes ([`config.etcd.storage`](https://github.com/gardener/gardener-extension-provider-openstack/blob/master/charts/gardener-extension-provider-openstack/values.yaml)):

```yaml
gardener_operator_provider_openstack_helm_values:
  config:
    etcd:
      storage:
        className: my-fast-storage-class
        capacity: 25Gi
```

### DNS Provider

`gardener_operator_dns_provider_type` selects the DNS provider. Supported values: `openstack-designate`, `aws-route53`, `azure-dns`, `google-clouddns`.

The `default-domain` secret for `gardener_operator_garden_url` is also referenced explicitly in `spec.dns.defaults` of the internal seed and of managed seeds. Gardener 1.153 and later no longer fill this in automatically.

For `openstack-designate`, set `gardener_operator_dns_credentials: {}` to reuse the OpenStack credentials above. For other providers, set the corresponding key/value credentials in `gardener_operator_dns_credentials`.

### Certificates

`gardener_operator_shoot_cert_service_issuer_type` selects how the `garden` issuer signs certificates (Garden components, Dex, seed ingress and, as default issuer, shoots):

- `acme` (default): ACME with DNS-01 against `gardener_operator_shoot_cert_service_acme_server` (Let's Encrypt by default, or your own ACME endpoint).
- `ca`: certificates are signed locally with a CA, without ACME or DNS challenges. Last resort if no ACME authority is available, see the private ACME authority below. The same `Certificate` objects with the same names are issued and renewed automatically; clients just have to trust the CA.

With `ca` you can bring your own CA (`gardener_operator_shoot_cert_service_ca_certificate` and `..._ca_key`, an intermediate CA is recommended). If both are empty, the role generates a self-signed root CA once in `gardener_operator_generated_ca_dir` (default `/var/lib/yake/ca`, `gardener_operator_generated_ca_days` default `3650`, `gardener_operator_generated_ca_common_name`) and reuses it on later runs. It is also used as `gardener_operator_garden_dashboard_oidc_ca` if that is empty. `gardener_operator_shoot_cert_service_acme_ca_certificates` and `..._acme_precheck_nameservers` only apply to `acme` and are not rendered for `ca`.

For a private ACME authority (e.g. step-ca) at a site without internet access, set `..._acme_server` to its directory URL, `..._acme_ca_certificates` to its root certificate (unless its certificate is publicly trusted) and `..._acme_precheck_nameservers` to resolvers of the site (the default resolvers are public). The DNS-01 TXT record is created by the DNS provider of the domain (`gardener_operator_dns_provider_type`); the precheck resolvers and the resolver of the authority must both be able to resolve that zone. The default issuer of a shoot is restricted upstream to subdomains of the shoot's DNS domain (`defaultIssuer.restricted`, default `true`); the role does not change it. See [Private ACME authority](https://github.com/YAKEcloud/yake-ansible/blob/main/docs/pages/configuration.md#private-acme-authority) for an example.

| Variable | Default | Description |
|----------|---------|-------------|
| `gardener_operator_shoot_cert_service_issuer_type` | `acme` | `acme` or `ca`. |
| `gardener_operator_shoot_cert_service_acme_email` | `""` | Contact address for the ACME account (`acme`). |
| `gardener_operator_shoot_cert_service_acme_server` | Let's Encrypt production | Directory URL of the ACME authority (`acme`). |
| `gardener_operator_shoot_cert_service_acme_ca_certificates` | `""` | PEM bundle with the root certificate(s) of a private ACME authority (`acme`), added to the system trust store of the ACME client. Not needed for publicly trusted authorities. The role fails if it holds a non-CA or an expired certificate. |
| `gardener_operator_shoot_cert_service_acme_precheck_nameservers` | `1.1.1.1,1.0.0.1` | Resolvers for the DNS precheck of the challenge (`acme`). Set resolvers of the site without internet access. |
| `gardener_operator_shoot_cert_service_ca_certificate` / `_ca_key` | `""` | PEM CA certificate and key for `ca`. Generated if both are empty. |
| `gardener_operator_generated_ca_dir` | `/var/lib/yake/ca` | Where the generated CA is stored (`ca.crt`, `ca.key`). **Back this up.** |
| `gardener_operator_generated_ca_days` | `3650` | Validity of the generated CA. Must exceed the lifetime of the certificates it signs (Gardener requests about 180 days, otherwise issuance fails). Not renewed and not changed for an existing CA: delete the directory to apply a new value. |
| `gardener_operator_generated_ca_common_name` | `Gardener CA` | Subject CN of the generated CA. |

> [!WARNING]
> The generated CA key lies unencrypted (mode `0600`) on the Ansible host and, as part of the issuer configuration, in the cluster. It is also distributed to all seeds (internal and managed) via the extension values, because every seed issues certificates with it. Certificate and key must be set together or both be empty, otherwise the run fails. Everyone who has it can issue certificates that your clients trust. For production use your own (intermediate) CA instead. Distribute `ca.crt` to all clients (browsers, `kubectl`, seeds, shoots). Replacing the CA means re-issuing all certificates and re-importing it everywhere: delete the directory and run the role again.

### Cloud Profiles

`gardener_operator_cloudprofiles` is a list of cloud profile definitions. Each entry creates a `CloudProfile` resource in the virtual garden.

Key fields per profile:

| Field | Description |
|-------|-------------|
| `name` | Cloud profile name. |
| `ignore_volume_az` | Set to `true` when the Cinder volume availability zone differs from the Nova compute availability zone (e.g., compute in `AZ1`, volumes in `nova`). Without this, dynamic volume provisioning for shoot/seed control planes (e.g. etcd) fails with `Availability zone '<compute-az>' is invalid` because the CSI driver otherwise derives the volume AZ from the node's compute AZ. Defaults to `false`. |
| `root_disk_availability_zone` | Optional. Renders `rootDiskAvailabilityZone` in the CloudProfile and sets the Cinder availability zone of the root volumes of workers that use a root disk type (`worker.volume.type`, `machinetypes[].storage.type` or the type of the default storage class). Needed when the Nova and Cinder zones are named differently (e.g. compute in `AZ1`, volumes in `nova`), otherwise the machine controller fails with `Availability zone 'AZ1' is invalid`. An empty string lets Cinder pick its default zone. Not rendered when unset. Requires provider-openstack 1.59.0 or later. |
| `storageclasses` | Cinder storage classes with type, availability zone, and optional default flag. |
| `floating_pools` | List of floating pool names available for shoot load balancers. |
| `loadbalancer_providers` | List of available load balancer providers (e.g., `amphora`, `ovn`). |
| `keystone_urls` | Keystone URL per region. |
| `machine_images` | Machine images with versions and per-region Glance IDs. Each version accepts an optional `classification` (`preview`, `supported`, `deprecated`). It is only rendered when set. Marking an old version `deprecated` lets shoots with auto-update enabled move to a newer image in their maintenance window. |
| `kubernetes_versions` | Available Kubernetes versions with classification (`preview`, `supported`, `deprecated`). |
| `machinetypes` | Machine type definitions with CPU, GPU, and memory. Optional `storage.size` renders `storage:` in the CloudProfile. The OpenStack extension does not create a boot volume from it: for volume-backed / `disk: 0` flavors (e.g. SCS) `worker.volume.size` has to be set in the Shoot, otherwise Nova rejects the server create. `storage.type` makes the machine controller create the root volume itself. When the Nova and Cinder zones differ, set `root_disk_availability_zone` as well. |
| `bastion` | Optional. Renders `spec.bastion` in the CloudProfile (used by `gardenctl ssh`). Keys: `machine_type` (must exist in `machinetypes`), `machine_image` (must exist in `machine_images`), optional `machine_image_version`. Pick a small flavor with a root disk, the bastion server gets no boot volume, so `disk: 0` flavors fail in Nova. Without it Gardener picks a default. |
| `regions` | Regions with availability zones. |

### Projects

`gardener_operator_projects` is a list of independent Gardener Projects, each getting its own namespace and member list. Use this to give someone access without touching the managed-seeds Project at all, or to separate multiple tenants:

```yaml
gardener_operator_projects:
  - name: team-a
    members:
      - email: "focis@notreal.org"
        role: admin
  - name: team-b
    namespace: garden-team-b  # optional, Gardener auto-generates one if omitted
    members:
      - email: "someone-else@notreal.org"
        role: viewer
```

Each member also needs a matching entry in `gardener_operator_dex.static_passwords` to actually be able to log in.

### Managed Seeds

`gardener_operator_managed_seeds` is a list of seeds to create. Each entry creates a shoot on the internal seed and registers it as a Gardener seed.

#### InfrastructureConfig: networks

The worker subnet for each managed seed is configured under the seed entry. Two approaches are supported and are mutually exclusive.

**Explicit CIDR:**

```yaml
workers_cidr: "100.96.0.0/16"
```

If `workers_cidr` is not set, it defaults to `100.96.0.0/16`.

**Subnet pool allocation** (requires gardener-extension-provider-openstack v1.55.0 or later):

```yaml
subnet_pool:
  id: "subnet-pool-uuid"
  prefix_length: 24  # optional, controls allocated subnet size
```

The load balancer provider defaults to `amphora` and can be overridden per seed:

```yaml
loadbalancer_provider: ovn
```

#### Full seed example

```yaml
gardener_operator_managed_seeds:
  - name: seed-a
    cloudprofile_name: openstack-a
    networking_type: cilium
    kubernetes_version: 1.35.3
    floating_pool_name: "public"
    loadbalancer_provider: amphora  # optional, default: amphora
    workers_cidr: "100.96.0.0/16"  # optional, default: 100.96.0.0/16
    openstack:
      auth_url: "https://keystone.example.com:5000"
      project_name: "seed-project"
      domain_name: "my-domain"
      region_name: "region-a"
      application_credential_id: "..."
      application_credential_name: "yake-seed"
      application_credential_secret: "..."
    workers:
      - name: worker-4v16
        machinetype: SCS-4V-16
        image_name: gardenlinux
        image_version: 2150.0.0
        minimum: 3
        maximum: 15
        volume_type: ssd
        volume_size: 50Gi
        zones:
          - nova
    settings:
      excess_capacity_reservation: true
```

### Backups

Etcd backups for the virtual garden and the internal seed are enabled when the corresponding credentials are set. An empty `gardener_operator_garden_backup_bucket_name` lets gardener-operator create and own the bucket `garden-<Garden UID>` and delete it with the Garden; the name cannot be changed once the Garden has a backup. A seed's bucket is always named after the seed's UID, so seeds take no bucket name.

| Variable | Description |
|----------|-------------|
| `gardener_operator_garden_backup_provider` | Backup provider: `openstack` or `S3`. |
| `gardener_operator_garden_backup_bucket_name` | Bucket or container name; empty lets gardener-operator manage `garden-<Garden UID>`. Immutable once set. |
| `gardener_operator_garden_backup_credentials` | Provider credentials as a YAML string or mapping. |
| `gardener_operator_internal_seed_backup_provider` | Same for the internal seed. |
| `gardener_operator_internal_seed_backup_bucket_name` | No effect, Gardener names a seed's bucket after the seed UID. |
| `gardener_operator_internal_seed_backup_credentials` | Provider credentials as a YAML string or mapping. |

## Monitoring

`gardener_operator_monitoring` configures remote write of shoot Prometheus metrics to a central Prometheus/Cortex instance, as described in the [Gardener monitoring docs](https://gardener.cloud/docs/gardener/monitoring/#collect-all-shoot-prometheus-with-remote-write). It applies to every shoot on the internal seed and on all managed seeds; there is nothing to configure per shoot.

| Variable | Default | Description |
|----------|---------|-------------|
| `gardener_operator_monitoring.remote_write.url` | `""` | Remote write endpoint. Feature is disabled while empty. |
| `gardener_operator_monitoring.remote_write.keep` | `[]` | Metric names to forward. Empty forwards all metrics. |
| `gardener_operator_monitoring.basic_auth.username` | `""` | Basic auth username for the remote write endpoint. |
| `gardener_operator_monitoring.basic_auth.password` | `""` | Basic auth password. Secret is only created when both username and password are set. |

This only covers shoot metrics. Gardener's own seed/garden monitoring (cache, aggregate and seed Prometheus) has no remote write option, it is pull-based: the [aggregate Prometheus](https://gardener.cloud/docs/gardener/monitoring/#aggregate-prometheus) exposes an ingress in each seed's `garden` namespace so an external Prometheus/Cortex can scrape (federate) it instead. There is no role variable for this; set up such scraping directly on the central Prometheus/Cortex side.

## Files written

The directory `/var/lib/yake/gardener-operator` is `0700` and all files in it are `0600`, because the rendered manifests contain credentials.

| Path | Description |
|------|-------------|
| `/var/lib/yake/gardener-operator/kubeconfig.vgarden` | Virtual garden kubeconfig. |
