#!/usr/bin/env python3
"""Mirror the external sources of a YAKE release for a site without internet.

export  Runs where the internet is reachable. Writes the images, charts and
        files of the versions pinned in the role defaults to a directory.
import  Runs at the site. Pushes the images and OCI charts of such a directory
        to a registry. The files are served by any web server.

Needs skopeo and helm. The versions come from roles/*/defaults/main.yml, so a
new YAKE release is mirrored by running the export again.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
IMAGE_RE = re.compile(r"image:\s*[\"']?([^\s\"']+)")
GH = "https://github.com"
RAW = "https://raw.githubusercontent.com"
CHARTS = "gardener-project/releases/charts/gardener"
CAPO = "kubernetes-sigs/cluster-api-provider-openstack"


def defaults():
    merged: dict = {}
    for path in sorted(ROOT.glob("roles/*/defaults/main.yml")):
        merged.update(yaml.safe_load(path.read_text()) or {})
    return merged


def run(*cmd, capture=False):
    result = subprocess.run(cmd, check=True, text=True, capture_output=capture)
    return result.stdout if capture else ""


def fetch(url, dest=None):
    with urllib.request.urlopen(url, timeout=120) as response:
        data = response.read()
    if dest:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return data.decode(errors="replace")


VALID_REF = re.compile(
    r"^[a-z0-9.-]+(:[0-9]+)?(/[a-z0-9._-]+)+(:[\w.-]+)?(@sha256:[0-9a-f]{64})?$"
)


def normalize(ref):
    """Return the reference with the registry host in front.

    A tag next to a digest is dropped, skopeo rejects both.
    """
    ref = re.sub(r":[\w.-]+(@sha256:)", r"\1", ref)
    first, _, rest = ref.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        return ref
    return f"docker.io/{ref if rest else 'library/' + ref}"


def split(ref):
    """Return host, path and tag of a normalized reference, the digest is dropped."""
    base = ref.partition("@")[0]
    tag = ""
    if ":" in base.rpartition("/")[2]:
        base, _, tag = base.rpartition(":")
    if not tag:
        digest = "digest-" + hashlib.sha256(ref.encode()).hexdigest()[:12]
        tag = digest if "@" in ref else "latest"
    host, _, path = base.partition("/")
    return host, path, tag


def manifest_images(text):
    refs = {normalize(m) for m in IMAGE_RE.findall(text) if "{{" not in m}
    return {r for r in refs if VALID_REF.match(r)}


def helm_images(helm, chart, version, repo=None):
    cmd = [helm, "template", "mirror", chart, "--version", version]
    if repo:
        cmd += ["--repo", repo]
    try:
        return manifest_images(run(*cmd, capture=True))
    except subprocess.CalledProcessError:
        print(f"warning: cannot render {chart}, its images are not listed")
        return set()


KUBE_IMAGES = {
    "hyperkube",
    "kube-apiserver",
    "kube-controller-manager",
    "kube-scheduler",
    "kube-proxy",
}


def gardener_images(version, kubernetes):
    data = yaml.safe_load(
        fetch(f"{RAW}/gardener/gardener/v{version}/imagevector/containers.yaml")
    )
    refs = set()
    for image in data["images"]:
        if image.get("repository"):
            own = (
                f"v{kubernetes}" if image.get("name") in KUBE_IMAGES else f"v{version}"
            )
            tag = image.get("tag") or own
            sep = "@" if tag.startswith("sha256:") else ":"
            refs.add(f"{image['repository']}{sep}{tag}")
    refs |= etcd_druid_images(data)
    return refs


def etcd_druid_images(gardener_vector):
    """etcd-druid starts the etcd pods with the images of its own image vector."""
    druid = next(i for i in gardener_vector["images"] if i["name"] == "etcd-druid")
    data = yaml.safe_load(
        fetch(f"{RAW}/gardener/etcd-druid/{druid['tag']}/internal/images/images.yaml")
    )
    return {f"{i['repository']}:{i['tag']}" for i in data["images"] if i.get("tag")}


def extension_charts(var):
    """OCI charts of the Gardener extensions, read from the extensions template."""
    text = (ROOT / "roles/gardener_operator/templates/extensions.yaml.j2").read_text()
    pattern = (
        r"ref: \{\{ gardener_operator_image_registry \}\}/gardener-project/"
        r"(\S+):v\{\{ (\w+) \}\}"
    )
    found = {}
    for path, name in re.findall(pattern, text):
        if var.get(name):
            found[path] = var[name]
    return found


def extension_images(var):
    """Images of the extension image vectors, which are not part of the charts."""
    images = set()
    for path, version in extension_charts(var).items():
        name = path.rsplit("/", 1)[-1]
        if "admission" in name:
            continue
        # The operator sets this image; the chart defaults do not always name it.
        registry = var["gardener_operator_image_registry"]
        path = f"gardener-project/releases/gardener/extensions/{name}"
        images.add(f"{registry}/{path}:v{version}")
        url = f"{RAW}/gardener/gardener-extension-{name}/v{version}"
        try:
            data = yaml.safe_load(fetch(f"{url}/imagevector/images.yaml"))
        except urllib.error.HTTPError:
            continue
        entries = data.get("images", []) if isinstance(data, dict) else data or []
        images |= {
            f"{i['repository']}:{i['tag']}"
            for i in entries
            if isinstance(i, dict) and i.get("tag") and "repository" in i
        }
    return images


def files_to_download(var):
    helm = var["helm_install_version"]
    kubectl = var["kubectl_install_version"]
    kind = "v" + var["management_cluster_kind_version"].lstrip("v")
    k3s = "v" + var["management_cluster_k3s_version"].lstrip("v")
    k3s += "" if "+" in k3s else "+k3s1"
    capi = var["clusterapi_install_capi_version"]
    capo = var["clusterapi_install_capo_version"]
    ctl = var["clusterctl_install_version"]
    gctl = var["gardenctl_install_version"]
    glogin = var["gardenctl_install_gardenlogin_version"]
    capi_src = fetch(
        f"{RAW}/kubernetes-sigs/cluster-api/{capi}"
        "/cmd/clusterctl/client/config/cert_manager_client.go"
    )
    found = re.search(r'CertManagerDefaultVersion = "(v[^"]+)"', capi_src)
    if not found:
        sys.exit(f"cert-manager version not found in cluster-api {capi}")
    cert = found.group(1)
    helm_tar = f"helm-{helm}-linux-amd64.tar.gz"
    components = [
        ("cluster-api", "core"),
        ("bootstrap-kubeadm", "bootstrap"),
        ("control-plane-kubeadm", "control-plane"),
    ]
    # Laid out like the upstream paths, so that the download URL variables only
    # need the base URL of the file server. Entries: path, source URL, files.
    return [
        ("helm", "https://get.helm.sh", [helm_tar, helm_tar + ".sha256sum"]),
        (
            f"kubectl/release/{kubectl}/bin/linux/amd64",
            f"https://dl.k8s.io/release/{kubectl}/bin/linux/amd64",
            ["kubectl", "kubectl.sha256"],
        ),
        (
            f"kind/{kind}",
            f"https://kind.sigs.k8s.io/dl/{kind}",
            ["kind-linux-amd64", "kind-linux-amd64.sha256sum"],
        ),
        (
            f"clusterctl/{ctl}",
            f"{GH}/kubernetes-sigs/cluster-api/releases/download/{ctl}",
            ["clusterctl-linux-amd64"],
        ),
        (
            f"gardenctl/{gctl}",
            f"{GH}/gardener/gardenctl-v2/releases/download/{gctl}",
            ["gardenctl_v2_linux_amd64"],
        ),
        (
            f"gardenlogin/{glogin}",
            f"{GH}/gardener/gardenlogin/releases/download/{glogin}",
            ["gardenlogin_linux_amd64"],
        ),
        (f"k3s-install/{k3s}", f"{RAW}/k3s-io/k3s/{k3s}", ["install.sh"]),
        (
            f"k3s/releases/download/{k3s}",
            f"{GH}/k3s-io/k3s/releases/download/{k3s}",
            ["k3s", "sha256sum-amd64.txt"],
        ),
        # clusterctl reads providers from files as {provider-label}/{version}/{file}.
        *(
            (
                f"clusterapi/{label}/{capi}",
                f"{GH}/kubernetes-sigs/cluster-api/releases/download/{capi}",
                [f"{kind_}-components.yaml", "metadata.yaml"],
            )
            for label, kind_ in components
        ),
        (
            f"clusterapi/infrastructure-openstack/{capo}",
            f"{GH}/{CAPO}/releases/download/{capo}",
            ["infrastructure-components.yaml", "metadata.yaml"],
        ),
        (
            f"clusterapi/cert-manager/{cert}",
            f"{GH}/cert-manager/cert-manager/releases/download/{cert}",
            ["cert-manager.yaml"],
        ),
    ]


def export(args):
    var = defaults()
    out = Path(args.directory)
    images = set()

    for tool in ["helm", "kubectl", "clusterctl", "gardenctl"]:
        registry = var[f"{tool}_install_container_registry"]
        image = var[f"{tool}_install_container_image"]
        images.add(f"{registry}/{image}:{var[tool + '_install_version']}")
    kind_image = var["management_cluster_kind_image"]
    images.add(
        f"{var['management_cluster_kind_registry']}/{kind_image}"
        f":{var['management_cluster_kind_version']}"
    )
    images.add(f"kindest/node:{var['management_cluster_kind_cluster_version']}")

    for manifest in ROOT.glob("roles/*/files/**/*.yaml"):
        images |= manifest_images(manifest.read_text())

    for path, base, names in files_to_download(var):
        for name in names:
            print(f"download {base}/{name}")
            text = fetch(f"{base}/{name}", out / "files" / path / name)
            if name.endswith("components.yaml") or name == "cert-manager.yaml":
                images |= manifest_images(text)

    # Charts of classic repositories, one static repository per chart.
    repo_charts = [
        ("kyverno", "kyverno", "gardener_operator_kyverno"),
        ("dex", "dex", "gardener_operator_dex"),
        ("calico", "tigera-operator", "clusterapi_cluster_calico"),
        ("metrics-server", "metrics-server", "clusterapi_cluster_metrics_server"),
    ]
    for name, chart, prefix in repo_charts:
        repo = var[f"{prefix}_chart_repo_url"]
        version = var[f"{prefix}_version"]
        target = out / "files" / "charts" / name
        target.mkdir(parents=True, exist_ok=True)
        pull = [args.helm, "pull", chart, "--repo", repo, "--version", version]
        run(*pull, "-d", str(target))
        run(args.helm, "repo", "index", str(target))
        images |= helm_images(args.helm, chart, version, repo)

    # OCI charts are copied like images.
    gardener = var["gardener_operator_version"]
    registry = var["gardener_operator_image_registry"]
    cilium = var["clusterapi_cluster_cilium_chart_ref"].removeprefix("oci://")
    s3 = f"{var['gardener_operator_backup_s3_registry']}/metal-stack/charts"
    s3_version = var["gardener_operator_backup_s3_version"]
    oci_charts = {
        f"{cilium}:{var['clusterapi_cluster_cilium_version']}",
        f"{registry}/{CHARTS}/operator:v{gardener}",
        f"{registry}/{CHARTS}/gardenlet:v{gardener}",
        f"{s3}/gardener-extension-backup-s3:v{s3_version}",
    }
    for path, version in extension_charts(var).items():
        oci_charts.add(f"{registry}/gardener-project/{path}:v{version}")
    wanted = re.compile(args.include or "")
    oci_charts = {c for c in oci_charts if wanted.search(c)}
    for chart in sorted(oci_charts):
        ref, _, version = chart.rpartition(":")
        images |= helm_images(args.helm, f"oci://{ref}", version)

    images |= gardener_images(gardener, var["gardener_operator_kubernetes_version"])
    images |= extension_images(var)
    toolbelt = var["gardener_operator_ops_toolbelt_version"]
    images.add(f"{registry}/gardener-project/releases/gardener/ops-toolbelt:{toolbelt}")

    refs = sorted({normalize(r) for r in images | oci_charts if wanted.search(r)})
    mapping = {hashlib.sha256(r.encode()).hexdigest()[:16]: r for r in refs}
    (out / "images.json").write_text(json.dumps(mapping, indent=2) + "\n")

    def endpoints(tag, ref):
        return f"docker://{ref}", f"oci:{out}/images:{tag}"

    # Images pinned by digest must stay multi-arch, or the digest changes.
    pinned = {t: r for t, r in mapping.items() if "@sha256:" in r}
    rest = {t: r for t, r in mapping.items() if t not in pinned}
    if args.system_arch:
        failed = copy_all(rest, endpoints, ["--multi-arch", "system"])
        failed += copy_all(pinned, endpoints, ["--all"])
    else:
        failed = copy_all(mapping, endpoints, ["--all"])
    report(failed)


def push(args):
    out = Path(args.directory)
    mapping = json.loads((out / "images.json").read_text())

    def endpoints(tag, ref):
        host, path, dst_tag = split(ref)
        dest = f"docker://{args.registry}/{host}/{path}:{dst_tag}"
        return f"oci:{out}/images:{tag}", dest

    extra = ["--all", "--preserve-digests"]
    if args.insecure:
        extra.append("--dest-tls-verify=false")
    report(copy_all(mapping, endpoints, extra))


def copy_all(mapping, endpoints, extra):
    failed = []
    for tag, ref in mapping.items():
        src, dest = endpoints(tag, ref)
        print(f"copy {ref}")
        try:
            run("skopeo", "copy", *extra, src, dest)
        except subprocess.CalledProcessError:
            failed.append(ref)
    return failed


def report(failed):
    if failed:
        print("\nnot copied:", *failed, sep="\n  ")
        sys.exit(1)
    print("\ndone")


def main():
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    exp = sub.add_parser("export", help="download everything to a directory")
    exp.add_argument("directory")
    exp.add_argument("--helm", default="helm", help="helm binary (default: helm)")
    exp.add_argument("--include", help="copy only images matching this regex")
    exp.add_argument(
        "--system-arch",
        action="store_true",
        help="copy only the architecture of this host (smaller, for tests)",
    )
    imp = sub.add_parser("import", help="push the images to a registry")
    imp.add_argument("directory")
    imp.add_argument("--registry", required=True, help="e.g. registry.example.com")
    imp.add_argument(
        "--insecure", action="store_true", help="registry without TLS (tests only)"
    )
    args = parser.parse_args()
    export(args) if args.command == "export" else push(args)


if __name__ == "__main__":
    main()
