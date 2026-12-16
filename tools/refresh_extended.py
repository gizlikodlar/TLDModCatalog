"""Build the complete Extended Community Catalog from its upstream feeds."""
import argparse
import json
import os
import re
from pathlib import Path
from release_channels import is_preview
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

DETAILS = "https://tldmods.net/api.json?details"
POLICY = "https://raw.githubusercontent.com/TLD-Mods/ModLists/master/SiteData.json"
DOWNLOAD = re.compile(r"/([a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+)/releases/(download/([^/]+)|latest/download)/([^/]+)")


STABLE = re.compile(r"v?((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))")
REPOSITORY = re.compile(r"/([a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+)(?:/releases(?:/.*)?)?/?")
ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,125}\.(?:dll|zip)", re.I)


def github_repositories(mod):
    for field in ("ModUrl", "Download"):
        parsed = urlsplit(mod.get(field) or "")
        match = REPOSITORY.fullmatch(parsed.path)
        if parsed.scheme == "https" and parsed.netloc.lower() == "github.com" and match:
            yield match[1].lower()


def release_key(mod):
    return f"{mod.get('Download', '')}|{mod.get('Version', '')}"


def release_source(mod):
    download = urlsplit(mod.get("Download") or "")
    match = DOWNLOAD.fullmatch(download.path)
    if download.scheme != "https" or download.netloc.lower() != "github.com" or not match:
        return None
    repo, _, tag, filename = match.groups()
    filename = unquote(filename)
    if not ASSET.fullmatch(filename):
        return None
    repository = urlsplit(mod.get("ModUrl") or "")
    declared = REPOSITORY.fullmatch(repository.path)
    if repository.netloc.lower() == "github.com" and declared and declared[1].lower() != repo.lower():
        return None
    version = (mod.get("Version") or "").removeprefix("v")
    prefix = ""
    if tag:
        tag = unquote(tag)
        suffix = re.search(r"v?\d+\.\d+\.\d+$", tag)
        if suffix:
            prefix = tag[:suffix.start()]
            if prefix and prefix[-1] not in "/-_":
                return None
        elif tag.lower() != "latest":
            return None
    return repo.lower(), filename, prefix, version


def versioned_asset(filename, current, candidate):
    if not STABLE.fullmatch(current):
        return filename
    pattern = re.compile(r"(?<![0-9.])" + re.escape(current) + r"(?=\.(?:dll|zip)$)", re.I)
    return pattern.sub(candidate, filename)

def read(url, github=False):
    headers = {"User-Agent": "TLDModCatalog"}
    if github and os.environ.get("GH_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GH_TOKEN']}"
    with urlopen(Request(url, headers=headers), timeout=20) as response:
        return json.load(response)


def build(mods, policy, previous, lookup, previous_repositories=None):
    if not isinstance(mods, list) or not mods or len(mods) > 5000 or any(
        not isinstance(mod, dict) or not isinstance(mod.get("Name"), str) for mod in mods
    ):
        raise ValueError("Unexpected community catalog format")
    if not isinstance(policy, dict) or not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", policy.get("currentVersion", "")):
        raise ValueError("Unexpected community policy format")
    verified = {}
    responses = {}
    repository_releases = {}
    previous_repositories = previous_repositories or {}
    for repo in sorted({repo for mod in mods for repo in github_repositories(mod)}):
        endpoint = f"https://api.github.com/repos/{repo}/releases?per_page=25"
        releases = responses[endpoint] = lookup(endpoint)
        if releases is None:
            if repo in previous_repositories:
                repository_releases[repo] = previous_repositories[repo]
            continue
        stable = next((release for release in releases if release.get("draft") is False and
                       release.get("prerelease") is False), None)
        if stable and isinstance(stable.get("tag_name"), str):
            repository_releases[repo] = {"tag": stable["tag_name"], "published": stable.get("published_at")}
    for mod in mods:
        source = release_source(mod)
        if source is None:
            continue
        repo, filename, prefix, original_version = source
        key = release_key(mod)
        endpoint = f"https://api.github.com/repos/{repo}/releases?per_page=25"
        if endpoint not in responses:
            responses[endpoint] = lookup(endpoint)
        releases = responses[endpoint]
        if releases is None:
            if key in previous:
                verified[key] = previous[key]
            continue
        compatible = {}
        for release in releases:
            if release.get("draft") or is_preview(release, filename):
                continue
            tag = release.get("tag_name", "")
            if not tag.startswith(prefix):
                continue
            match = STABLE.fullmatch(tag[len(prefix):])
            if not match:
                continue
            version = match[1]
            expected = versioned_asset(filename, original_version, version)
            assets = [asset for asset in release.get("assets", [])
                      if asset.get("name") == expected and asset.get("state") == "uploaded"]
            if len(assets) != 1:
                continue
            asset = assets[0]
            download = urlsplit(asset.get("browser_download_url") or "")
            expected_path = f"/{repo}/releases/download/{tag}/{expected}"
            if download.scheme != "https" or download.netloc.lower() != "github.com" or (
                unquote(download.path).lower() != expected_path.lower()
            ):
                continue
            digest = asset.get("digest") or ""
            record = {"repository": repo, "tag": tag, "asset": expected, "version": version,
                      "sha256": digest[7:] if re.fullmatch(r"sha256:[a-fA-F0-9]{64}", digest) else None,
                      "size": asset.get("size")}
            compatible.setdefault(tuple(map(int, version.split("."))), []).append(record)
        if compatible:
            newest = compatible[max(compatible)]
            if len(newest) == 1:
                verified[key] = newest[0]
    return {"schemaVersion": 1, "community": mods,
            "policy": {"currentVersion": policy["currentVersion"], "overrides": policy.get("overrides", {})},
            "releaseMetadata": verified, "repositories": repository_releases}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", nargs=2, type=Path)
    parser.add_argument("--release-cache", type=Path, help="Read captured GitHub responses with --snapshot")
    args = parser.parse_args()
    output = Path(__file__).resolve().parents[1] / "extended-community.json"
    previous = json.loads(output.read_text(encoding="utf-8")) if output.exists() else {}
    mods, policy = ([json.loads(p.read_text(encoding="utf-8-sig")) for p in args.snapshot]
                    if args.snapshot else (read(DETAILS), read(POLICY)))
    cached = {}
    if args.release_cache:
        if not args.snapshot:
            parser.error("--release-cache requires --snapshot")
        for path in args.release_cache.glob("*.json"):
            item = json.loads(path.read_text(encoding="utf-8-sig"))
            cached[item["Url"]] = json.loads(item["Body"])

    requests = failures = 0
    def lookup(url):
        nonlocal requests, failures
        if args.snapshot:
            return cached.get(url)
        try:
            requests += 1
            return read(url, github=True)
        except OSError as error:
            failures += 1
            print(f"Release metadata unavailable for {url}: {error}")
            return None
    payload = (json.dumps(build(mods, policy, previous.get("releaseMetadata", {}), lookup, previous.get("repositories")),
                          ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    print(f"GitHub release requests: {requests}; failed: {failures}; upstream requests: {0 if args.snapshot else 2}")
    if len(payload) > 2 * 1024 * 1024:
        raise ValueError("Extended catalog exceeds the supported size")
    if not output.exists() or output.read_bytes() != payload:
        temporary = output.with_suffix(".tmp")
        temporary.write_bytes(payload)
        temporary.replace(output)


if __name__ == "__main__":
    main()
