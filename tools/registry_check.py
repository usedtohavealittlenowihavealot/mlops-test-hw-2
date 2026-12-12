#!/usr/bin/env python3
import argparse
import json
from pathlib import Path
import subprocess

LIMIT = 1_000_000_000
PLATFORMS = {("linux", "amd64"), ("linux", "arm64")}


def inspect(reference, *options):
    command = ["docker", "buildx", "imagetools", "inspect", *options, reference]
    return json.loads(subprocess.check_output(command, text=True))


def main():
    parser = argparse.ArgumentParser(description="Check the image index, size and platform SBOMs in GHCR.")
    parser.add_argument("reference", help="Fully qualified image reference pinned by digest")
    parser.add_argument("--out", type=Path, default=Path("results/registry"))
    args = parser.parse_args()
    repository, separator, digest = args.reference.partition("@")
    if not separator or not digest.startswith("sha256:"):
        parser.error("Use an OCI reference pinned by sha256 digest")
    index = inspect(args.reference, "--raw")
    matched = {}
    for item in index.get("manifests", []):
        platform = item.get("platform", {})
        key = (platform.get("os"), platform.get("architecture"))
        if key in PLATFORMS:
            matched[key] = item["digest"]
    if matched.keys() != PLATFORMS:
        raise SystemExit(f"Missing image platforms: {PLATFORMS - matched.keys()}")

    args.out.mkdir(parents=True, exist_ok=True)
    total_blobs = {}
    size_report = {}
    for os_name, arch in sorted(PLATFORMS):
        key = f"{os_name}/{arch}"
        manifest = inspect(f"{repository}@{matched[(os_name, arch)]}", "--raw")
        blobs = {item["digest"]: item["size"] for item in [manifest["config"], *manifest["layers"]]}
        size = sum(blobs.values())
        if size >= LIMIT:
            raise SystemExit(f"{key}: {size} bytes exceeds registry limit")
        total_blobs.update(blobs)
        sbom = inspect(args.reference, "--format", '{{ json (index .SBOM "' + key + '").SPDX }}')
        if not isinstance(sbom, dict) or not sbom.get("packages"):
            raise SystemExit(f"{key}: missing SPDX package inventory")
        (args.out / f"sbom-{arch}.spdx.json").write_text(json.dumps(sbom, indent=2) + "\n")
        size_report[key] = {"digest": matched[(os_name, arch)], "compressed_bytes": size}
        print(f"{key}: {size} bytes")
    total = sum(total_blobs.values())
    if total >= LIMIT:
        raise SystemExit(f"Combined runtime blobs: {total} bytes exceeds registry limit")
    result = {"image": args.reference, "limit_bytes": LIMIT, "platforms": size_report,
              "unique_runtime_blob_bytes": total, "attestation_blobs_included": False}
    (args.out / "sizes.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"Combined runtime blobs: {total} bytes")


if __name__ == "__main__":
    main()
