"""Bind installed image identities and package inventories to one public candidate."""

import argparse
import hashlib
import json
import re
import subprocess
import tarfile
import tomllib
from pathlib import Path
from typing import Any

ROLES = ("api", "db", "web")


def contents(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path.name}.")
    return data


def file_record(path: Path) -> dict[str, str | int]:
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    return {"bytes": path.stat().st_size, "sha256": digest}


def filenames(version: str) -> set[str]:
    return {
        f"atlas_knowledge-{version}-py3-none-any.whl",
        f"atlas_knowledge-{version}.tar.gz",
        f"atlas-knowledge-{version}-source.tar.gz",
        f"atlas-knowledge-{version}-deployment.tar.gz",
        f"atlas-knowledge-{version}-images.tar.gz",
        f"atlas-knowledge-{version}-web.tar.gz",
        "requirements-runtime.txt",
        "python.cdx.json",
        "web-dependencies.cdx.json",
        *(f"image-{role}.cdx.json" for role in ROLES),
    }


def image_record(out: Path, role: str, version: str, revision: str) -> dict[str, str]:
    tag = f"atlas-knowledge-{role}:{version}"
    image = json.loads(subprocess.check_output(["docker", "image", "inspect", tag]))[0]
    labels = image["Config"]["Labels"]
    if (
        labels.get("org.opencontainers.image.revision") != revision
        or labels.get("org.opencontainers.image.version") != version
        or (image["Os"], image["Architecture"]) != ("linux", "amd64")
    ):
        raise ValueError(f"Unexpected platform or source labels for {tag}.")
    name = f"image-{role}.cdx.json"
    sbom = contents(out / name)
    properties = sbom["metadata"]["component"]["properties"]
    if not any(
        p["name"] == "aquasecurity:trivy:ImageID" and p["value"] == image["Id"] for p in properties
    ):
        raise ValueError(f"The {role} inventory does not identify the loaded image.")
    return {"tag": tag, "config_digest": image["Id"], "platform": "linux/amd64", "sbom": name}


def inventory(out: Path, version: str, revision: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or not re.fullmatch(
        "[0-9a-f]{40}", revision
    ):
        raise ValueError("Invalid version or Git revision.")
    names = filenames(version)
    actual = {p.name for p in out.iterdir()} - {"RELEASE.json", "SHA256SUMS"}
    if actual != names or any((out / name).is_symlink() for name in names):
        raise ValueError("Unexpected or incomplete artifact set.")
    artifacts = {name: file_record(out / name) for name in sorted(names)}
    for name in artifacts:
        if name.endswith(".cdx.json"):
            sbom = contents(out / name)
            if sbom.get("bomFormat") != "CycloneDX" or not sbom.get("components"):
                raise ValueError(f"Missing CycloneDX component inventory in {name}.")
    with tarfile.open(out / f"atlas-knowledge-{version}-source.tar.gz", "r:gz") as archive:
        if archive.pax_headers.get("comment") != revision:
            raise ValueError("Source archive differs from the release revision.")
        lock = archive.extractfile(f"atlas-knowledge-{version}/uv.lock")
        if lock is None:
            raise ValueError("Missing source dependency lock.")
        with lock:
            lock_hash = hashlib.sha256(lock.read()).hexdigest()
    return {
        "schema_version": 1,
        "version": version,
        "revision": revision,
        "uv_lock_sha256": lock_hash,
        "artifacts": artifacts,
        "images": {role: image_record(out, role, version, revision) for role in ROLES},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "verify"))
    parser.add_argument("out", type=Path)
    parser.add_argument("revision")
    args = parser.parse_args()
    version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    frontend = Path("frontend")
    package = contents(frontend / "package.json")
    web_bom = contents(args.out / "web-dependencies.cdx.json")
    component_names = {component["name"] for component in web_bom["components"]}
    if not set(package["dependencies"]).issubset(component_names):
        raise ValueError("Web dependency inventory omits a runtime dependency.")
    if version != package["version"] or (
        version != contents(frontend / "package-lock.json")["packages"][""]["version"]
    ):
        raise ValueError("Python and web distribution versions differ.")
    manifest = inventory(args.out, version, args.revision)
    target = args.out / "RELEASE.json"
    if args.action == "build":
        with target.open("x", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=2, sort_keys=True)
            handle.write("\n")
    elif contents(target) != manifest:
        raise ValueError("Release manifest differs from the delivered artifacts or images.")


if __name__ == "__main__":
    main()
