#!/usr/bin/env python3
"""Append the versions pinned in this repo (collections, charts, images, upstream
projects) to a CycloneDX SBOM that Syft generated. Usage: extend-sbom.py FILE"""

import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

ANNOTATION = re.compile(
    r"# renovate: datasource=(\S+)(?: registryUrl=(\S+))? depName=(\S+)"
    r"(?: extractVersion=(\S+))?"
)
EXTRACT = re.compile(r"\^(.*)\(\?<version>\.\+\)(.*)\$")
VALUE = re.compile(r"""^\s*(?:ARG\s+)?[\w.-]+\s*[:=]\s*['"]?([^'"\s#]+)""")
SAME_LINE = re.compile(r"""version: (\S+)\s+# renovate""")


def tracked(*patterns):
    out = subprocess.run(
        ["git", "ls-files", "-z", *patterns], check=True, capture_output=True, text=True
    ).stdout
    return [f for f in out.split("\0") if f]


def oci(ref, tag=None, digest=None):
    repo, _, version = ref.partition(":") if not digest else (ref, "", "")
    name = repo.rsplit("/", 1)[-1]
    q = f"?repository_url={quote(repo, safe='/')}" if "/" in repo else ""
    if digest:
        q += ("&" if q else "?") + f"tag={tag}"
        return name, digest, f"pkg:oci/{name}@{quote(digest)}{q}"
    return name, version, f"pkg:oci/{name}@{quote(version)}{q}"


found = {}


def add(name, version, purl):
    found.setdefault(
        purl,
        {
            "bom-ref": purl,
            "type": "library",
            "name": name,
            "version": version,
            "purl": purl,
        },
    )


def release_tag(version, extract):
    """Rebuild the release tag, since Renovate stores only the extracted version."""
    if not extract:
        return version if version.startswith("v") else f"v{version}"
    m = EXTRACT.fullmatch(extract)
    if not m:
        raise SystemExit(f"unsupported extractVersion: {extract}")
    prefix, suffix = m.groups()
    # Like the management_cluster role, assume revision 1 of a release suffix.
    suffix = "" if "+" in version else suffix.replace("\\d+", "1")
    return re.sub(r"\\(.)", r"\1", f"{prefix}{version}{suffix}")


def add_dep(datasource, registry, dep, version, extract=None):
    if datasource == "github-releases":
        tag = release_tag(version, extract)
        add(dep, tag, f"pkg:github/{dep}@{quote(tag)}")
    elif datasource == "docker":
        add(*oci(f"{dep}:{version}"))
    elif datasource == "helm":
        repo = quote(registry, safe="/:")
        add(dep, version, f"pkg:helm/{dep}@{quote(version)}?repository_url={repo}")
    else:
        raise SystemExit(f"unsupported renovate datasource: {datasource}")


for path in tracked("roles", "group_vars", "images", ".github/workflows"):
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        m = ANNOTATION.search(line)
        if not m:
            continue
        v = SAME_LINE.search(line) or (
            VALUE.match(lines[i + 1]) if i + 1 < len(lines) else None
        )
        if not v:
            raise SystemExit(
                f"{path}:{i + 1}: no version found for renovate annotation"
            )
        add_dep(m[1], m[2], m[3], v[1], m[4])

for path in tracked("requirements.yml"):
    text = Path(path).read_text(encoding="utf-8")
    for name, version in re.findall(r"- name: (\S+)\s+version: (\S+)", text):
        add(
            name,
            version,
            f"pkg:generic/{name}@{version}?download_url=https://galaxy.ansible.com",
        )

for path in tracked("Giltfile.yaml"):
    text = Path(path).read_text(encoding="utf-8")
    for repo, version in re.findall(
        r"git: https://github\.com/(\S+)\s+#.*\n\s+version: '([^']+)'", text
    ):
        add(repo, version, f"pkg:github/{repo}@{quote(version)}")

for path in tracked("images/*/Containerfile"):
    text = Path(path).read_text(encoding="utf-8")
    args = dict(re.findall(r"^ARG (\w+)=(\S+)", text, re.MULTILINE))
    for base in re.findall(r"^FROM (\S+)", text, re.MULTILINE):
        ref = base
        for key, value in args.items():
            ref = ref.replace(f"${{{key}}}", value)
        name, _, tag_digest = ref.partition(":")
        tag, _, digest = tag_digest.partition("@")
        add(*oci(name, tag, digest) if digest else oci(ref))

for path in tracked("roles/*/files/*.yaml", "roles/*/files/*/*.yaml"):
    text = Path(path).read_text(encoding="utf-8")
    for ref in re.findall(r"^\s*image: (\S+:[\w.-]+)\s*$", text, re.MULTILINE):
        add(*oci(ref))

sbom_file = sys.argv[1]
with open(sbom_file, encoding="utf-8") as f:
    sbom = json.load(f)
known = {c.get("purl") for c in sbom.get("components", [])}
sbom.setdefault("components", []).extend(
    c for p, c in sorted(found.items()) if p not in known
)
with open(sbom_file, "w", encoding="utf-8") as f:
    json.dump(sbom, f, indent=2)
    f.write("\n")
print(f"added {len(found)} components", file=sys.stderr)
