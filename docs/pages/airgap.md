# Installation without internet

A site without internet access installs YAKE from mirrors. The roles pull every source from a variable, so the playbooks do not change. This page lists the sources, shows how to mirror them, which variables point at the mirrors and how to prepare OpenStack.

[Tested](#tested) are the garden cluster, Gardener, a managed seed, the login at the dashboard and a shoot cluster with a workload on OpenStack without internet.

## What the site needs

| Component | Purpose |
|-----------|---------|
| Container registry | Images and OCI charts, filled by the [mirror script](#mirror) |
| File server (HTTPS) | Binaries, Helm repositories, Cluster API manifests |
| DNS resolver | Names of the mirror and of the OpenStack APIs for the control host and the nodes |
| NTP server | Time of the nodes |
| OpenStack APIs | Reachable from the control host and from the nodes, see [OpenStack](#openstack) |
| Package index (optional) | Python packages and Ansible collections of the control host |

**Proxy or mirror.** If the site reaches the internet through a proxy, `proxy_env` ([Configuration](configuration.md)) is enough and none of this page applies. A mirror is for sites without any route out. Both combine: put the mirror in `no_proxy` if the proxy cannot reach it.

## Sources

| Source | Used for | Variable |
|--------|----------|----------|
| `ghcr.io`, `quay.io`, `docker.io`, `gcr.io`, `registry.k8s.io`, `reg.kyverno.io`, `europe-docker.pkg.dev` | Container images of every component | [Registry mirrors](#registry) |
| `europe-docker.pkg.dev`, `quay.io`, `ghcr.io` | OCI charts: Gardener operator and gardenlet, extensions, Cilium, backup-s3 | `gardener_operator_image_registry`, `gardener_operator_backup_s3_registry`, `clusterapi_cluster_cilium_chart_ref` |
| `kyverno.github.io`, `charts.dexidp.io`, `docs.tigera.io`, `kubernetes-sigs.github.io` | Helm repositories | `*_chart_repo_url` |
| `get.helm.sh`, `dl.k8s.io`, `kind.sigs.k8s.io`, `github.com` | Binaries of the `binary` install method | `*_download_url` |
| `github.com`, `raw.githubusercontent.com` | k3s, the manifests of Cluster API, CAPO and cert-manager | `management_cluster_k3s_*_url`, `clusterapi_install_clusterctl_config` |
| `github.com`, an object store | Machine images (Cluster API image, Garden Linux) | none, see [Machine images](#machine-images) |
| `pypi.org`, `galaxy.ansible.com` | Python packages and Ansible collections of the control host | outside of YAKE, see [Control host](#control-host) |
| ACME directory, resolvers | Certificates | `gardener_operator_shoot_cert_service_acme_*`, see [Certificate issuance](configuration.md#private-acme-authority) |
| NTP pools | Time of the nodes | `clusterapi_cluster_ntp_servers`, `gardener_operator_ntp_servers` |

`scripts/check-external-sources.sh` fails if a task or template hardcodes an external host. It runs in the lint workflow. Further sources can come from your own configuration: DNS providers, a Dex connector and the backup bucket must be reachable from the site anyway.

## Mirror

`scripts/airgap-mirror.py` mirrors the versions pinned in the role defaults. It needs `skopeo` and `helm`.

On a host with internet access:

```bash
scripts/airgap-mirror.py export /srv/yake-mirror
```

The directory holds `images/` (an OCI layout of all images and OCI charts), `images.json` and `files/` (binaries, charts, manifests). Copy it to the site. The delivery is not part of YAKE.

At the site:

```bash
scripts/airgap-mirror.py import /srv/yake-mirror --registry registry.example.com
```

The import writes every image to `<registry>/<upstream host>/<path>`, for example `registry.example.com/quay.io/cilium/cilium`. Create a project per upstream host in the registry. Serve `files/` with any web server, for example nginx.

Without a registry of your own (Harbor, Nexus), two containers on one host are enough. Their images (`docker.io/library/registry:3` and `docker.io/library/nginx:alpine`) are not part of the export. Load them on the host with `docker save` and `docker load`. This is a minimal setup without access control and replication. Both serve TLS with a certificate whose CA you add to the `*_ca` variables and to the trust store of the control host (`update-ca-certificates`):

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj "/CN=mirror" \
  -addext "subjectAltName=DNS:mirror.example.com" -keyout tls.key -out tls.crt
docker run -d --restart always -p 5000:5000 -v "$PWD:/certs:ro" \
  -e REGISTRY_HTTP_TLS_CERTIFICATE=/certs/tls.crt -e REGISTRY_HTTP_TLS_KEY=/certs/tls.key \
  -v registry:/var/lib/registry docker.io/library/registry:3
echo 'server { listen 443 ssl; ssl_certificate /certs/tls.crt; ssl_certificate_key /certs/tls.key; root /usr/share/nginx/html; }' > default.conf
docker run -d --restart always -p 8443:443 -v /srv/yake-mirror/files:/usr/share/nginx/html:ro \
  -v "$PWD/default.conf:/etc/nginx/conf.d/default.conf:ro" -v "$PWD:/certs:ro" docker.io/library/nginx:alpine
scripts/airgap-mirror.py import /srv/yake-mirror --registry mirror.example.com:5000
```

The registry needs no project per upstream host. The files are then at `https://mirror.example.com:8443/`, the registry at `mirror.example.com:5000`.

The export lists the images of the charts and manifests, and the image vector of Gardener. Images that a component only names at runtime are missing from it. If a pod ends in `ImagePullBackOff` or a node log shows a pull from a registry that is not a mirror, add that image and its registry to the mirror and import again.

## Configuration

`group_vars/airgap.yml.example` is the complete set of variables. Copy it to `group_vars/airgap.yml` and pass it after your `all.yml`:

```bash
CLUSTERCTL_DISABLE_VERSIONCHECK=true ansible-playbook -i localhost, -c local site.yml -e @group_vars/all.yml -e @group_vars/airgap.yml
```

### Registry

Every registry mirror has the same path scheme. The mirrors are set in three places, because three container runtimes pull images:

| Runtime | Variables |
|---------|-----------|
| Nodes of the garden cluster | `clusterapi_cluster_container_registry_cache_*`, `clusterapi_cluster_container_registry_cache_additional` and `..._ca` |
| Nodes of managed seeds and their shoots | `gardener_operator_managed_seeds_registry_mirrors` and `..._ca` |
| kind management cluster | `management_cluster_kind_registry_mirrors` and `..._ca` |

A mirror needs a certificate that the nodes trust. If the registry uses a CA of the site, set the `..._ca` variable of each place to its PEM bundle. An existing kind cluster has to be recreated to take over the mirrors. The nodes of the garden cluster get their mirrors at creation, so a change rolls out new nodes.

A registry that a component brings along (for example `reg.kyverno.io` for Kyverno) has to appear in every list. For the nodes of the garden cluster use `clusterapi_cluster_container_registry_cache_additional`, a list of `host` and `url`.

The Gardener charts and the gardenlet come from `gardener_operator_image_registry`, which can include a path (`registry.example.com/europe-docker.pkg.dev`). The images of the Gardener components are pulled through the mirrors of the nodes.

**Node agent.** The init script of every new node pulls `gardener-node-agent` before the mirrors of the node exist, directly from `europe-docker.pkg.dev`. Redirect it with `gardener_operator_gardenlet_image_vector_overwrite` (entry `gardener-node-agent` with `repository`, and `caBundle.inline` with the CA of the registry), as in the example. The overwrite applies to the internal seed and to managed seeds. Its `caBundle` is distributed to the nodes of all shoots, see the [Gardener documentation](https://gardener.cloud/docs/gardener/deployment/image_vector).

### Control host

With the `docker` install method (default), the tools run as containers from `*_container_registry`. These containers do not trust the CA of the mirror, so a mirror with a private CA needs `yake_install_method: binary`, which is the tested setup. With the `binary` method they are downloaded from `*_download_url`. Python packages and Ansible collections are not touched by YAKE. Install them from an index of the site (`pip install --index-url`, `ansible-galaxy collection install -s`) or from a wheelhouse and a collection tarball. The control host trusts the CA of the file server through its system trust store.

### Cluster API

`clusterctl init` downloads the manifests of the providers and cert-manager. `clusterapi_install_clusterctl_config` is the content of a clusterctl configuration file with the URLs of the mirror. clusterctl reads providers only from GitHub, GitLab or local files, not from a web server. Copy `files/clusterapi` of the export to the control host (the example expects `/var/lib/yake/clusterapi`) and use `file://` URLs in the layout `{provider-label}/{version}/{file}`, as in the example.

Every clusterctl call tries to reach the internet to look for a newer release and waits for the timeout. Set `CLUSTERCTL_DISABLE_VERSIONCHECK=true` in the environment of the playbook run so that every call is covered.

### Machine images

The Cluster API image and the Garden Linux image come from `scripts/update-images.py` ([Scripts](scripts.md)), which downloads them from the internet. At a site without internet, download both files on a host with internet access (see `CAPI_BASE_URL` and `GARDENLINUX_S3` in the script), upload them to Glance with `openstack image create`, and set `clusterapi_cluster_openstack_image_id` and the image of the cloud profile to the new IDs.

### Time and certificates

Set NTP servers of the site. The default issuer of the certificate service is Let's Encrypt and stays in the state `Error` without internet, which keeps the Garden unhealthy. Use a [private ACME authority](configuration.md#private-acme-authority) with the resolvers of the site for the DNS precheck, or a CA issuer (`gardener_operator_shoot_cert_service_issuer_type: ca` with `..._ca_certificate` and `..._ca_key`).

The Gardener operator pulls the OCI charts of the extensions itself and does not use the mirrors of the nodes. Set `gardener_operator_extensions_registry_ca` to the CA of the registry (the example reuses the CA of the managed seeds).

Garden Linux nodes of shoots use `0.debian.pool.ntp.org` by default, which is not reachable. Set `gardener_operator_ntp_servers`.

**Login.** With internal load balancers, pods cannot reach the address of a load balancer from inside the cluster (no hairpin, with Cilium and Octavia). The dashboard then cannot fetch the issuer of Dex and shows an error, and the dashboard caches the failed fetch. `gardener_operator_cluster_dns_rewrite: true` makes CoreDNS of the garden cluster resolve `identity`, `dashboard` and `api` of the garden domain to the ingress service. Restart the dashboard pods after a failed attempt.

## OpenStack

The nodes of the garden cluster and of the shoots live in an OpenStack network. For an installation without internet, that network needs the following.

**Network.** The default of Cluster API (`clusterapi_cluster_openstack_managed_subnets`) creates a network with a router to the external network, which gives the nodes internet access. For a site without it, create the network and the subnet yourself and pass the subnet with `clusterapi_cluster_openstack_subnets`. The subnet needs the DNS resolver of the site (`--dns-nameserver`) and, if nodes reach the internet through a proxy or gateway of the site, that gateway as `--gateway`.

**Router.** The OVN provider of Octavia answers the ARP request for the address of a load balancer only through a router. Without one, nodes and control host cannot reach the Kubernetes API. The OpenStack provider of Gardener additionally requires the router of a seed or shoot to have an external gateway. Disable SNAT on it, so that the nodes stay offline:

```bash
openstack network create yake
openstack subnet create yake --network yake --subnet-range 10.77.0.0/24 --dns-nameserver 10.77.0.2
openstack router create yake
openstack router set yake --external-gateway <external network> --disable-snat
openstack router add subnet yake yake
```

**Load balancers.** Without floating IPs, load balancers need the internal annotation, see below. Set the Octavia provider that works on your cloud with `clusterapi_cluster_lb_provider`.

**Managed seeds and shoots.** Use an existing network instead of the one Gardener creates. For a managed seed set `network_id`, `subnet_id` and `router_id` (replaces `subnet_pool`) and `workers_cidr` as the CIDR of that subnet, and `loadbalancer_annotations` with the internal annotation, see `gardener_operator_managed_seeds` in the [defaults](https://github.com/YAKEcloud/yake-ansible/blob/main/roles/gardener_operator/defaults/main.yml). A shoot needs the same (`networks.id`, `networks.subnetId`, `router.id`, no `workers`), the `registry-mirror` extension with the mirrors of the site and its CA as an immutable secret (`immutable: true`, referenced in `resources`). The nodes need a route to the mirror, the DNS resolver and the OpenStack APIs, for example through the gateway of the site. Images of workloads must be in the mirror too.

**Designate.** Gardener creates DNS records in the OpenStack DNS service (`openstack-designate`). The service and a zone for the garden domain must exist in the cloud.

**No floating IPs.** A subnet without a route to the external network cannot get floating IPs. Set `clusterapi_cluster_openstack_api_server_floating_ip: false`. The API load balancer then has only an address in the subnet, and the control host must run in that network or reach it. The ingress of the garden cluster asks for a floating IP by default. Without one, set `gardener_operator_load_balancer_annotations` to `{service.beta.kubernetes.io/openstack-internal-load-balancer: "true"}`. The virtual garden is then reachable inside the network only.

**OpenStack APIs.** The control host (Cluster API provider) and every node (cloud controller manager, Cinder CSI) call the OpenStack APIs by name: Keystone, Nova, Neutron, Cinder, Glance and Octavia. These endpoints must be reachable from the nodes and resolve through the resolver of the nodes. If the APIs use a CA of the site, set `clusterapi_cluster_openstack_cacert`.

**DNS.** The resolver of the nodes must answer the names of the mirror and of the OpenStack APIs. Node names (`<cluster>-control-plane-...`) must resolve for the Kubernetes API server, or `kubectl logs` and `exec` fail.

**NTP.** Nodes need an NTP server in the network (`clusterapi_cluster_ntp_servers`).

**Images and flavors.** Upload the Cluster API image and the Garden Linux image to Glance first, see [Machine images](#machine-images). The flavors and the availability zone must exist.

**Security groups.** Cluster API manages them (`allowAllInClusterTraffic`). The nodes need egress to the mirror, the DNS resolver, NTP and the OpenStack APIs.

## Tested

Environment: an OpenStack cloud with Octavia (OVN and Amphora providers) and Designate (SCS flavors, Debian 13 for the control host). The control host ran in the test network on a gateway VM with two NICs, one to a management network with internet access and one to the test network without a route out. A firewall on the VM allowed only the OpenStack APIs, DNS and the mirror, and logged everything else. The mirror was a registry and an nginx on the same VM, as in [Mirror](#mirror). The VM also ran the DNS resolver of the test network and routed the networks of the seed and the shoot to the OpenStack APIs.

Result: the playbook ran through without internet. The garden cluster (one control plane node, three workers, Cilium) came up, Gardener was healthy with all extensions, and the internal seed and a managed seed were `Ready`. The login through Dex at the dashboard worked, a shoot cluster with two workers was created, ran a workload behind an internal load balancer and was deleted. The log of the firewall showed no unexpected access to the internet. Machine images were uploaded by hand, see [Machine images](#machine-images).

Found while testing and fixed in the roles or in this page:

- `clusterctl` checks for a newer release on every call, see [Cluster API](#cluster-api).
- `clusterctl` reads providers only from local files, see [Cluster API](#cluster-api).
- The mirror list of the garden cluster nodes was fixed, `clusterapi_cluster_container_registry_cache_additional` extends it (Kyverno pulls from `reg.kyverno.io`).
- Images pinned by tag and digest, and images without tag in the Gardener image vector, are handled by the mirror script.
- The API load balancer needs a floating IP by default, see [OpenStack](#openstack).
- The Gardener operator and the gardenlet pull charts without the mirrors of the nodes, see [Time and certificates](#time-and-certificates).
- The nodes of seeds and shoots pulled `gardener-node-agent` from the internet, see [Registry](#registry).
- The dashboard could not reach Dex through an internal load balancer, see [Time and certificates](#time-and-certificates).
- Managed seeds could not use an existing subnet or internal load balancers. `subnet_id`, `router_id`, `network_id` and `loadbalancer_annotations` were added, see [OpenStack](#openstack).
- The images of the extensions (for example `cert-controller-manager`) and of etcd-druid are not in the charts. The mirror script reads them from the image vectors.
- The default issuer of the certificate service needs Let's Encrypt, see [Time and certificates](#time-and-certificates). With a CA issuer, set `gardener_operator_garden_dashboard_oidc_ca` to that CA and `gardener_operator_login_check_validate_certs` to `false` if the control host does not trust it.

## Update

An update to the next YAKE release is the same procedure: check out the release, run the export again and the import, then run the playbook. The export copies everything of the pinned versions again. The mirror keeps the old versions until you delete them, which allows a rollback.
