"""Local evidence collection. Never load a downloaded assembly into the runtime."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import tempfile
import zipfile

import central_catalog as c
from package_size_policy import EXPANDED_BYTES, METADATA_BYTES, asset_limit, supported_size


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
    if not supported_size(asset["name"], asset["size"]):
        return f"Outside the package inspection size range (maximum {asset_limit(asset['name'])} bytes)"
    key = cache_key(asset)
    target = directory / "".join(str(part) for part in key)
    if asset["sha256"] and target.is_file() and target.stat().st_size == asset["size"]:
        if digest(target) == asset["sha256"]:
            return target
    partial = target.with_name(target.name + ".part")
    try:
        if shutil.disk_usage(directory).free < asset["size"]:
            return "Insufficient disk space to inspect the release asset"
        outcome = subprocess.run(
            ["curl.exe", "--fail", "--silent", "--location", "--max-redirs", "4",
             "--proto", "=https", "--proto-redir", "=https", "--max-time", str(60 + asset["size"] // (1024 * 1024)),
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



def bounded_clr_metadata(path):
    """Limit CLR metadata before opening the image with Cecil."""
    with path.open("rb") as stream:
        dos = stream.read(64)
        if len(dos) != 64 or dos[:2] != b"MZ":
            return False
        stream.seek(struct.unpack_from("<I", dos, 60)[0])
        coff = stream.read(24)
        if len(coff) != 24 or coff[:4] != b"PE\0\0":
            return False
        sections = struct.unpack_from("<H", coff, 6)[0]
        header = stream.read(struct.unpack_from("<H", coff, 20)[0])
        magic = struct.unpack_from("<H", header)[0] if len(header) >= 2 else 0
        cli_offset = {0x10B: 208, 0x20B: 224}.get(magic)
        if cli_offset is None or len(header) < cli_offset + 8:
            return False
        cli_rva, cli_size = struct.unpack_from("<II", header, cli_offset)
        if cli_size < 16:
            return False
        for _ in range(sections):
            section = stream.read(40)
            if len(section) != 40:
                return False
            virtual, raw_size, raw_offset = struct.unpack_from("<III", section, 12)
            start = cli_rva - virtual
            if 0 <= start <= raw_size - 16:
                stream.seek(raw_offset + start)
                cli = stream.read(16)
                return len(cli) == 16 and 0 < struct.unpack_from("<I", cli, 12)[0] <= METADATA_BYTES
        return False


def safe_zip_entry(entry):
    parts = entry.filename.rstrip("/").split("/")
    return not (entry.flag_bits & 1 or stat.S_ISLNK(entry.external_attr >> 16) or
                "\\" in entry.filename or ":" in entry.filename or
                any(part in ("", ".", "..") for part in parts))


def inspect(paths, cecil):
    dlls, structures, manifests = {}, {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for package in paths:
            dlls[package] = []
            structures[package] = "unverified"
            try:
                if not supported_size(package.name, package.stat().st_size):
                    continue
                if package.suffix == ".dll":
                    if not bounded_clr_metadata(package):
                        continue
                    dlls[package].append(str(package.resolve()))
                    structures[package] = "singleReleaseAsset"
                elif package.suffix in (".zip", ".modcomponent"):
                    with zipfile.ZipFile(package) as archive:
                        entries = archive.infolist()
                        if (len(entries) > 4096 or
                                sum(entry.file_size for entry in entries) > EXPANDED_BYTES or
                                any(not safe_zip_entry(entry) for entry in entries)):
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
                            if not supported_size(entry.filename, entry.file_size):
                                raise ValueError("DLL size limit")
                            if shutil.disk_usage(work).free < entry.file_size:
                                raise OSError("Insufficient disk space to inspect an archive member")
                            with archive.open(entry) as source, tempfile.NamedTemporaryFile(dir=work, suffix=".dll", delete=False) as output:
                                shutil.copyfileobj(source, output, length=64 * 1024)
                                extracted = Path(output.name)
                            if extracted.stat().st_size != entry.file_size or not bounded_clr_metadata(extracted):
                                raise ValueError("Invalid or oversized DLL metadata")
                            dlls[package].append(str(extracted))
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
