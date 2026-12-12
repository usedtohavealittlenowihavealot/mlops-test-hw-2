#!/usr/bin/env python3
import argparse
import hashlib
import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_REPOSITORY = "usedtohavealittlenowihavealot/mlops-test-hw-1"


def image_reference(repository, tag):
    query = urlencode({"service": "ghcr.io", "scope": f"repository:{repository}:pull"})
    with urlopen("https://ghcr.io/token?" + query, timeout=20) as response:
        token = json.load(response)["token"]
    request = Request(f"https://ghcr.io/v2/{repository}/manifests/{tag}", headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.oci.image.index.v1+json,"
                  "application/vnd.docker.distribution.manifest.list.v2+json",
    })
    with urlopen(request, timeout=20) as response:
        body = response.read()
        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        if response.headers.get("Docker-Content-Digest") != digest:
            raise RuntimeError("Манифест не совпадает с digest из GHCR")
    platforms = {(entry["platform"].get("os"), entry["platform"].get("architecture"))
                 for entry in json.loads(body)["manifests"]}
    if not {("linux", "amd64"), ("linux", "arm64")} <= platforms:
        raise RuntimeError("Релиз должен включать обе Linux-архитектуры")
    return f"ghcr.io/{repository}@{digest}"


def main():
    parser = argparse.ArgumentParser(description="Получить digest публичного релиза в GHCR")
    parser.add_argument("tag")
    parser.add_argument("--repository", default=DEFAULT_REPOSITORY)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*)+", args.repository):
        parser.error("Ожидается owner/repository")
    if not re.fullmatch(r"v\d+\.\d+\.\d+", args.tag):
        parser.error("Ожидается тег vX.Y.Z")
    try:
        print(image_reference(args.repository, args.tag))
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        raise SystemExit(f"GHCR {args.tag}: {error}") from None


if __name__ == "__main__":
    main()
