"""Local evidence collection. Never load a downloaded assembly into the runtime."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

import central_catalog as c


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inputs(baseline, cache):
    result = {}
    for row in baseline["mods"]:
        if row["status"] == "matched":
            continue
        repo = row["repository"]
        records = []
        for page in range(1, c.MAX_PAGES + 1):
            key = f"{c.API}/repos/{repo}/releases?per_page={c.PAGE_SIZE}&page={page}"
            records.extend(cache.get(key, {}).get("value") or [])
        options = {}
        for rel in records:
            if rel.get("draft") is not False:
                continue
            tag = rel["tag_name"]
            parsed = c.tag_parts(tag)
            if parsed and parsed[0] != row["tagPrefix"] and row["tagPrefix"]:
                continue
            assets = [item for raw in rel.get("assets", [])
                      if (item := c.release_asset(repo, tag, raw)) and Path(item["name"]).suffix.lower() in c.EXTENSIONS]
            family = c.asset_family(row["asset"], row["seedVersion"])
            if family:
                assets = [item for item in assets if item["name"].casefold() == row["asset"].casefold()
                          or c.asset_family(item["name"], parsed[1] if parsed else None) == family]
            channel = "prerelease" if rel["prerelease"] or (parsed and not parsed[2][1]) else "stable"
            if assets:
                options.setdefault(channel, []).append((rel["published_at"], tag, assets, rel))
        result[row["id"]] = [item for group in options.values()
                             for item in sorted(group, key=lambda item: item[:2], reverse=True)[:2]]
    return result


def cache_key(asset):
    return (asset["sha256"] or f"unattested-{asset['id']}", Path(asset["name"]).suffix.lower())


def fetch(asset, directory):
    if asset["size"] > 192 * 1024 * 1024:
        return "Over 192 MiB local inspection limit"
    key = cache_key(asset)
    target = directory / "".join(str(part) for part in key)
    if asset["sha256"] and target.is_file() and target.stat().st_size == asset["size"]:
        if digest(target) == asset["sha256"]:
            return target
    partial = target.with_name(target.name + ".part")
    try:
        outcome = subprocess.run(
            ["curl.exe", "--fail", "--silent", "--location", "--max-redirs", "4",
             "--proto", "=https", "--proto-redir", "=https", "--max-time", "60",
             "--max-filesize", str(asset["size"]), "--output", str(partial), asset["url"]],
            capture_output=True,
        )
        if outcome.returncode or not partial.is_file() or partial.stat().st_size != asset["size"]:
            return "Download unavailable or size differs"
        if asset["sha256"] and digest(partial) != asset["sha256"]:
            return "Published SHA-256 mismatch"
        partial.replace(target)
        return target
    finally:
        partial.unlink(missing_ok=True)



def inspect(paths, cecil):
    dlls, structures, manifests = {}, {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for package in paths:
            dlls[package] = []
            structures[package] = "unverified"
            try:
                if package.suffix == ".dll":
                    dlls[package].append(str(package.resolve()))
                    structures[package] = ("singleReleaseAsset" if package.stat().st_size <= 64 * 1024**2
                                           else "manualOversizeDll")
                elif package.suffix in (".zip", ".modcomponent"):
                    with zipfile.ZipFile(package) as archive:
                        entries = archive.infolist()
                        if (len(entries) > 4096 or sum(entry.file_size for entry in entries) > 2 * 1024**3 or
                                any(entry.flag_bits & 1 for entry in entries)):
                            continue
                        if package.suffix == ".modcomponent":
                            info = [entry for entry in entries if entry.filename.casefold() == "buildinfo.json"]
                            if len(info) == 1 and info[0].file_size <= 64 * 1024:
                                value = json.loads(archive.read(info[0]))
                                if isinstance(value, dict) and all(isinstance(value.get(key), str)
                                                                   for key in ("Name", "Author", "Version")):
                                    manifests[package] = {"name": value["Name"], "author": value["Author"],
                                                          "version": value["Version"], "assembly": "",
                                                          "source": "modComponentBuildInfo"}
                            continue
                        entries = [entry for entry in entries if entry.filename.lower().endswith(".dll")]
                        for entry in entries:
                            if not 0 < entry.file_size <= 64 * 1024**2:
                                raise ValueError("DLL size limit")
                            with tempfile.NamedTemporaryFile(dir=work, suffix=".dll", delete=False) as output:
                                output.write(archive.read(entry))
                                dlls[package].append(output.name)
            except (OSError, ValueError, NotImplementedError, zipfile.BadZipFile):
                dlls[package] = []
        listing = work / "inputs.json"
        listing.write_text(json.dumps(sorted({item for group in dlls.values() for item in group})), encoding="ascii")
        reader = Path(__file__).with_name("read-melon-metadata.ps1")
        script = reader.read_text(encoding="utf-8-sig")
        parameters = [str(cecil.resolve()), str(listing)]
        quoted = " ".join("'" + value.replace("'", "''") + "'" for value in parameters)
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                   "[Console]::OutputEncoding = [Text.Encoding]::UTF8; & {" + script + "} " + quoted]
        output = subprocess.check_output(command, encoding="utf-8", errors="replace")
        metadata = {}
        for item in json.loads(output):
            metadata.setdefault(item.pop("path"), []).append(item)
        return {package: ([item for name in group for item in metadata.get(name, [])] +
                          ([manifests[package]] if package in manifests else []), structures[package])
                for package, group in dlls.items()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--cecil", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    baseline = c.read(args.baseline, {})
    cache = c.read(args.cache, {})
    packages = args.output.parent / "packages"
    packages.mkdir(parents=True, exist_ok=True)
    proposals = inputs(baseline, cache)
    assets = {asset["url"]: asset for group in proposals.values() for _, _, items, _ in group for asset in items}
    unique = {cache_key(asset): asset for asset in assets.values()}
    with ThreadPoolExecutor(max_workers=5) as pool:
        by_hash = dict(zip(unique, pool.map(lambda asset: fetch(asset, packages), unique.values())))
    results = {url: by_hash[cache_key(asset)] for url, asset in assets.items()}
    trusted = inspect({item for item in results.values() if isinstance(item, Path)}, args.cecil)
    hashes = {path: digest(path) for path in trusted if path.name.startswith("unattested-")}
    report = {}
    for key, group in proposals.items():
        records = []
        for _, tag, items, release in group:
            for asset in items:
                found = results[asset["url"]]
                metadata, structure = trusted[found] if isinstance(found, Path) else ([], None)
                records.append({"tag": tag, "asset": asset, "metadata": metadata, "structure": structure,
                                "siblings": [raw["name"] for raw in release.get("assets", []) if raw["id"] != asset["id"]],
                                "localSha256": (asset["sha256"] or hashes[found]) if isinstance(found, Path) else None,
                                "error": (None if asset["sha256"] else "No GitHub-published SHA-256")
                                if isinstance(found, Path) else found})
        report[key] = records
    c.write(args.output, report)
    print(Counter(("verifiedBytes" if assets[url]["sha256"] else "unattestedBytes")
                  if isinstance(item, Path) else item for url, item in results.items()))


if __name__ == "__main__":
    main()
