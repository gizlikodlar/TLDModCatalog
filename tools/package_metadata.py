"""Static metadata for exact GitHub release assets. Never loads a mod assembly."""
import argparse
import collections
import concurrent.futures
import hashlib
import http.client
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from package_size_policy import DLL_BYTES, EXPANDED_BYTES, METADATA_BYTES, supported_size

MIB = 1024 * 1024
CHUNK = 256 * 1024
SHA256 = re.compile(r"[a-fA-F0-9]{64}\Z")
TYPES = {".dll", ".zip"}
CACHE_VERSION = 1
RESERVED_STEMS = {"con", "prn", "aux", "nul", *(f"{prefix}{number}" for prefix in ("com", "lpt")
                                               for number in "123456789¹²³")}


class Rejected(ValueError):
    pass


def github_url(url, *, redirect=False):
    parts = urllib.parse.urlsplit(url)
    allowed = {"github.com"}
    if redirect:
        allowed.update(("release-assets.githubusercontent.com", "objects.githubusercontent.com",
                        "github-releases.githubusercontent.com"))
    return (parts.scheme == "https" and parts.hostname in allowed and
            parts.port in (None, 443) and not parts.username and not parts.password and not parts.fragment)


class ReleaseRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 4

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if not github_url(newurl, redirect=True):
            raise Rejected("untrusted_redirect")
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def asset_plan(repository, release):
    asset = release.get("asset") or {}
    name, url, tag = asset.get("name"), asset.get("url"), release.get("tag")
    if not isinstance(name, str) or not isinstance(url, str) or not isinstance(tag, str):
        raise Rejected("no_release_asset")
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in TYPES:
        raise Rejected("unsupported_asset_type")
    parts = urllib.parse.urlsplit(url)
    if (not github_url(url) or parts.query or any(c in name for c in "/\\:") or
            urllib.parse.unquote(parts.path).casefold() != f"/{repository}/releases/download/{tag}/{name}".casefold()):
        raise Rejected("unverified_asset_url")
    size = asset.get("size")
    if not supported_size(name, size):
        raise Rejected("download_size_limit")
    digests = [asset.get(key) for key in ("sha256", "expectedSha256") if asset.get(key)]
    if any(not isinstance(value, str) or not SHA256.fullmatch(value) for value in digests):
        raise Rejected("invalid_expected_hash")
    if len({value.lower() for value in digests}) > 1:
        raise Rejected("conflicting_expected_hashes")
    expected = digests[0].lower() if digests else None
    if expected:
        key = ("sha256", expected, suffix)
    else:
        asset_id, updated = asset.get("id"), asset.get("updatedAt")
        if type(asset_id) is not int or asset_id <= 0 or not isinstance(updated, str) or not updated:
            raise Rejected("unversioned_asset")
        key = ("github-asset", repository.lower(), asset_id, updated, size, suffix)
    return key, url, size, expected, suffix


def download(url, path, size, expected):
    if shutil.disk_usage(path.parent).free < size:
        raise Rejected("insufficient_disk_space")
    opener = urllib.request.build_opener(ReleaseRedirects())
    for attempt in range(2):
        digest, count = hashlib.sha256(), 0
        deadline = time.monotonic() + max(120, 60 + size // (4 * MIB))
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "TLDModCatalog-PackageMetadata/1"})
            with opener.open(request, timeout=15) as source, path.open("wb") as output:
                while block := source.read(CHUNK):
                    count += len(block)
                    if count > size:
                        raise Rejected("download_size_mismatch")
                    if time.monotonic() > deadline:
                        raise TimeoutError()
                    digest.update(block)
                    output.write(block)
            if count != size:
                raise OSError("incomplete asset")
            sha256 = digest.hexdigest()
            if expected and sha256 != expected:
                raise Rejected("checksum_mismatch")
            return sha256
        except urllib.error.HTTPError as error:
            if error.code < 500 and error.code not in {408, 429}:
                raise Rejected(f"asset_http_{error.code}") from error
            if error.code == 429 or attempt:
                raise Rejected(f"asset_http_{error.code}") from error
        except (OSError, urllib.error.URLError, http.client.HTTPException) as error:
            if attempt:
                raise Rejected("download_failed") from error
        time.sleep(1)


def archive_dlls(archive):
    entries = archive.infolist()
    if len(entries) > 4096 or sum(member.file_size for member in entries) > EXPANDED_BYTES:
        raise Rejected("zip_expanded_limit")
    paths, files, folders, dlls = set(), set(), set(), []
    for member in entries:
        name = member.orig_filename.replace("\\", "/").removesuffix("/")
        parts = name.split("/")
        if (not name or any(not part or part in {".", ".."} or part.endswith((" ", ".")) or
                            part.split(".", 1)[0].casefold() in RESERVED_STEMS or
                            any(ord(c) < 32 or c in '<>:"|?*' for c in part) for part in parts)):
            raise Rejected("unsafe_zip_path")
        path = unicodedata.normalize("NFC", name).casefold()
        parents = {"/".join(path.split("/")[:i]) for i in range(1, len(parts))}
        directory = member.orig_filename.endswith(("/", "\\"))
        kind = stat.S_IFMT(member.external_attr >> 16)
        if path in paths or parents & files or not directory and path in folders:
            raise Rejected("duplicate_or_conflicting_zip_path")
        if kind not in (0, stat.S_IFDIR, stat.S_IFREG) or kind == stat.S_IFDIR and not directory:
            raise Rejected("unsafe_zip_member_type")
        if member.flag_bits & 1:
            raise Rejected("encrypted_zip")
        if member.file_size > 16 * MIB and member.file_size > 1000 * max(1, member.compress_size):
            raise Rejected("zip_compression_ratio")
        paths.add(path)
        folders.update(parents)
        if directory:
            folders.add(path)
        else:
            files.add(path)
            if path.endswith(".dll"):
                if member.file_size > DLL_BYTES:
                    raise Rejected("dll_size_limit")
                dlls.append(member)
    if len(dlls) > 48:
        raise Rejected("too_many_dlls")
    return dlls


def inspect_dll(reader, path):
    result = subprocess.run(["dotnet", str(reader), str(path), str(METADATA_BYTES)],
                            capture_output=True, timeout=8, check=False)
    if result.returncode == 2:
        return None
    if result.returncode == 3:
        raise Rejected("metadata_size_limit")
    if result.returncode or len(result.stdout) > 65536:
        raise Rejected("metadata_reader_failed")
    return json.loads(result.stdout)


def inspect_content(archive, member):
    # The game's validator also verifies every nested member before staging.
    if member.file_size > METADATA_BYTES:
        return {}
    with archive.open(member) as source, zipfile.ZipFile(source) as content:
        manifests = [item for item in content.infolist() if item.filename.casefold() == "buildinfo.json"]
        if not manifests:
            return {}
        if len(manifests) != 1 or manifests[0].file_size > 64 * 1024:
            raise Rejected("invalid_component_manifest")
        try:
            with content.open(manifests[0]) as stream:
                info = json.loads(stream.read(64 * 1024 + 1))
        except (UnicodeError, json.JSONDecodeError) as error:
            raise Rejected("invalid_component_manifest") from error
        dependencies = info.get("Requires", []) if isinstance(info, dict) else None
        if (not isinstance(dependencies, list) or len(dependencies) > 32 or
                any(not isinstance(name, str) or len(name) > 100 for name in dependencies) or
                type(info.get("RequiresDLC", False)) is not bool):
            raise Rejected("invalid_component_manifest")
        return {"dependencies": [name.strip() for name in dependencies if name.strip()],
                "requiresDlc": info.get("RequiresDLC", False)}


def examine(plan, reader):
    _, url, size, expected, suffix = plan
    with tempfile.TemporaryDirectory(prefix="catalog-package-") as temp:
        package = Path(temp) / ("package" + suffix)
        sha256 = download(url, package, size, expected)
        binaries = []
        members = []
        components = []
        if suffix == ".dll":
            metadata = inspect_dll(reader, package)
            if metadata:
                binaries.append({"path": PurePosixPath(urllib.parse.unquote(urllib.parse.urlsplit(url).path)).name, **metadata})
        else:
            try:
                with zipfile.ZipFile(package) as archive:
                    dlls = archive_dlls(archive)
                    for member in archive.infolist():
                        if member.orig_filename.casefold().endswith(".modcomponent"):
                            members.append(member.orig_filename.replace("\\", "/"))
                            components.append(inspect_content(archive, member))
                    for member in dlls:
                        local = Path(temp) / "member.dll"
                        if shutil.disk_usage(local.parent).free < member.file_size:
                            raise Rejected("insufficient_disk_space")
                        with archive.open(member) as source, local.open("wb") as output:
                            # The declared DLL size is bounded; reading to EOF verifies its CRC.
                            shutil.copyfileobj(source, output, CHUNK)
                        metadata = inspect_dll(reader, local)
                        if metadata:
                            binaries.append({"path": member.orig_filename.replace("\\", "/"), **metadata})
            except (zipfile.BadZipFile, NotImplementedError) as error:
                return {"assetSha256": sha256, "rejected": type(error).__name__}
            except Rejected as error:
                if str(error) == "metadata_reader_failed":
                    raise
                return {"assetSha256": sha256, "rejected": str(error)}
        return {"assetSha256": sha256, "binaries": binaries, "members": members, "components": components}


def normalized(value):
    return "".join(c for c in (value or "").casefold() if c.isalnum())


def reviewed_identity(release):
    return {} if release.get("identitySource") == "packageMetadata" else release.get("identity") or {}


def inspect_pinned_asset(plan, cache, reader, allow_download):
    key = json.dumps((CACHE_VERSION, plan[0]), separators=(",", ":"))
    verified = cache.get(key)
    if verified is not None and "components" in verified and (
            not verified.get("binaries") or "assemblyVersion" in verified["binaries"][0]):
        return verified, True
    if not allow_download:
        raise Rejected("The package is awaiting static inspection.")
    verified = examine(plan, reader)
    cache[key] = verified
    return verified, False


def verify_asset_change(row, prior, candidate, cache, reader, allow_download):
    """Bind a changed asset to its verified predecessor and the new GitHub digest."""
    plan = asset_plan(row["repository"], candidate)
    asset = candidate["asset"]
    if (not plan[3] or not candidate.get("releaseId") or not asset.get("id") or
            candidate["releaseId"] == prior.get("releaseId") or asset["id"] == prior["asset"].get("id")):
        raise Rejected("The new release has no distinct asset identity and published SHA-256.")
    previous_digest = (prior.get("packageMetadata") or {}).get("assetSha256")
    if not SHA256.fullmatch(previous_digest or ""):
        raise Rejected("The previous package identity could not be verified.")
    reused = True

    def inspect(release, package_plan):
        nonlocal reused
        try:
            verified, cache_hit = inspect_pinned_asset(package_plan, cache, reader, allow_download)
        except (Rejected, OSError, ValueError, subprocess.TimeoutExpired) as error:
            raise Rejected("Static inspection of the release asset failed: " + str(error)) from error
        reused &= cache_hit
        try:
            metadata = select_result(row, release, verified)
        except Rejected as error:
            raise Rejected("The release asset has no unambiguous mod identity.") from error
        binaries = [item for item in verified["binaries"] if item["declaresMod"]]
        if len(binaries) != 1:
            raise Rejected("The release asset contains more than one mod entry point.")
        return verified, metadata, binaries[0]

    before, _, old_mod = inspect(prior, asset_plan(row["repository"], prior))
    after, metadata, new_mod = inspect(candidate, plan)
    source_names = {normalized(name) for name in [row["name"], *row.get("aliases", [])]}
    publisher = {item.strip().casefold() for item in (row.get("author") or "").split(",") if item.strip()}
    new_author = {item.strip().casefold() for item in (new_mod.get("modAuthor") or "").split(",") if item.strip()}
    if (before["assetSha256"] != previous_digest or after["assetSha256"] != plan[3] or
            normalized(new_mod.get("modName")) not in source_names or
            normalized(new_mod.get("modName")) != normalized(old_mod.get("modName")) or
            new_mod["assembly"].casefold() != old_mod["assembly"].casefold() or
            not publisher or not publisher <= new_author or
            new_mod.get("modAuthor") != old_mod.get("modAuthor") or
            (new_mod.get("modVersion") or "").lower().removeprefix("v") != candidate.get("version")):
        raise Rejected("The new package does not match the prior mod, publisher or release version.")
    def components(verified):
        return {PurePosixPath(member).name.casefold() for member in verified["members"]
                if PurePosixPath(member).suffix.casefold() == ".modcomponent"}
    if not components(before) <= components(after):
        raise Rejected("The new archive does not include the prior package's content components.")
    candidate["packageMetadata"] = metadata
    candidate["identity"] = {"name": new_mod["modName"], "author": new_mod["modAuthor"], "assembly": new_mod["assembly"]}
    predecessor = {"name": prior["asset"]["name"], "tag": prior["tag"], "version": prior["version"],
                   "assetId": prior["asset"]["id"], "releaseId": prior["releaseId"],
                   "size": prior["asset"]["size"], "sha256": previous_digest}
    candidate["verifiedPredecessors"] = [predecessor, *prior.get("verifiedPredecessors", [])][:16]
    return True, reused


def verify_standalone_predecessor(row, prior, candidate, cache, reader, allow_download):
    previous_plan = asset_plan(row["repository"], prior)
    current_plan = asset_plan(row["repository"], candidate)
    old, new = prior["asset"], candidate["asset"]
    if (not previous_plan[3] or not current_plan[3] or not prior.get("releaseId") or
            not candidate.get("releaseId") or not old.get("id") or not new.get("id") or
            prior["releaseId"] == candidate["releaseId"] or old["id"] == new["id"] or
            old["name"].casefold() != new["name"].casefold() or not old["name"].casefold().endswith(".dll")):
        raise Rejected("Standalone predecessor has no distinct published package identity.")

    def inspect(release, plan):
        verified, _ = inspect_pinned_asset(plan, cache, reader, allow_download)
        binaries = verified.get("binaries", [])
        if (verified["assetSha256"] != plan[3] or len(binaries) != 1 or not binaries[0]["declaresMod"] or
                (binaries[0].get("modVersion") or "").lower().removeprefix("v") != release["version"]):
            raise Rejected("Standalone release does not match the published bytes and version.")
        return binaries[0]

    after = inspect(candidate, current_plan)
    before = inspect(prior, previous_plan)
    name = normalized(after.get("modName"))
    expected_author = ((candidate.get("identity") or {}).get("author") or row.get("author") or "").casefold()
    publisher = {credit.strip() for credit in expected_author.split(",") if credit.strip()}
    declared_author = {credit.strip() for credit in (after.get("modAuthor") or "").casefold().split(",") if credit.strip()}
    if (not name or name != normalized(row["name"]) or name != normalized(before.get("modName")) or
            not publisher or not publisher <= declared_author or not after.get("assembly") or
            after["assembly"].casefold() != (before.get("assembly") or "").casefold()):
        raise Rejected("Standalone predecessor does not declare the same mod and assembly.")

    candidate["identity"] = {**(candidate.get("identity") or {}), "name": after["modName"],
                             "author": after["modAuthor"], "assembly": after["assembly"]}
    return {"name": old["name"], "tag": prior["tag"], "version": prior["version"],
            "assetId": old["id"], "releaseId": prior["releaseId"], "size": old["size"],
            "sha256": previous_plan[3], "standaloneDll": True}


def verify_stable_fallback(row, preview, candidate, cache, reader):
    inspected = []
    for release in (preview, candidate):
        plan = asset_plan(row["repository"], release)
        if not plan[3]:
            raise Rejected("fallback_missing_expected_hash")
        verified, _ = inspect_pinned_asset(plan, cache, reader, True)
        if verified["assetSha256"] != plan[3]:
            raise Rejected("fallback_hash_mismatch")
        metadata = select_result(row, release, verified)
        identities = {(item.get("modName"), item.get("modAuthor")) for item in verified["binaries"]
                      if item["declaresMod"]}
        if len(identities) != 1 or any(not part for part in next(iter(identities))):
            raise Rejected("fallback_ambiguous_identity")
        name, author = next(iter(identities))
        inspected.append((normalized(name), author.casefold(), metadata))
    (preview_name, preview_author, preview_metadata), (stable_name, stable_author, stable_metadata) = inspected
    if (preview_name != stable_name or preview_author != stable_author or
            preview_metadata["assembly"].casefold() != stable_metadata["assembly"].casefold() or
            stable_name not in {normalized(name) for name in [row["name"], *row.get("aliases", [])]}):
        raise Rejected("fallback_identity_mismatch")
    if stable_metadata.get("unsupportedRequirement"):
        raise Rejected("fallback_unsupported_requirement")
    return stable_metadata


def collection_identity(row, release, metadata):
    identity = metadata.get("declaredIdentity") or {}
    if (not reviewed_identity(release) and identity.get("author") != row.get("author") and
            identity.get("version") == release.get("version") and
            normalized(identity.get("name")) == normalized(row.get("name"))):
        release["identity"] = {"name": identity["name"], "author": identity["author"],
                               "assembly": metadata["assembly"]}
        release["identitySource"] = "packageMetadata"


def select_result(row, release, verified):
    if verified.get("rejected"):
        raise Rejected(verified["rejected"])
    candidates = [item for item in verified["binaries"] if item["declaresMod"]]
    identity = release.get("identity") or {}
    assembly_hint = identity.get("assembly")
    if assembly_hint:
        candidates = [item for item in candidates if item["assembly"].casefold() == assembly_hint.casefold()]
    elif len(candidates) > 1:
        name_hints = {normalized(row.get("name")), normalized(identity.get("name"))} - {""}
        candidates = [item for item in candidates if normalized(item.get("modName")) in name_hints]
    if len(candidates) > 1:
        fields = ("assembly", "modName", "modVersion", "modAuthor", "references", "requirements",
                  "assemblyVersion", "assemblyReferences", "assemblyReferenceVersions", "requiredMods", "optionalMods",
                  "unsupportedRequirement")
        first = candidates[0]
        if any(any(candidate.get(field) != first.get(field) for field in fields) for candidate in candidates[1:]):
            raise Rejected("ambiguous_mod_dll")
    if not candidates:
        raise Rejected("ambiguous_mod_dll" if any(item["declaresMod"] for item in verified["binaries"]) else "no_mod_dll")
    main = candidates[0]
    references = main["references"]
    result = {"assetSha256": verified["assetSha256"], "inspectionVersion": CACHE_VERSION,
            "assembly": main["assembly"], "dlls": [item["path"] for item in candidates],
            "assemblyReference": references[0] if len(references) == 1 else None,
            "publisherBuildVersion": identity.get("builtWithMelonLoader"),
            "requirements": main["requirements"], "unsupportedRequirement": main["unsupportedRequirement"]}
    for key in ("assemblyVersion", "assemblyReferences", "assemblyReferenceVersions", "requiredMods", "optionalMods"):
        if key in main:
            result[key] = main[key]
    if main.get("modVersion"):
        result["declaredVersion"] = main["modVersion"]
    component_members = sorted(member for member in verified.get("members", [])
                               if PurePosixPath(member).suffix.casefold() == ".modcomponent")
    if component_members:
        result["includesModComponent"] = True
        result["componentMembers"] = component_members
    if components := verified.get("components"):
        result["contentDependencies"] = sorted({name for info in components for name in info.get("dependencies", [])})
        result["contentRequiresDlc"] = any(info.get("requiresDlc") for info in components)
    if "collection" in row.get("origins", []) and "modAuthor" in main:
        declared = {"name": main.get("modName"), "version": main.get("modVersion"), "author": main["modAuthor"]}
        result["declaredIdentity"] = declared if all(
            isinstance(value, str) and value.strip() and len(value) <= 256 and all(ord(c) >= 32 for c in value)
            for value in declared.values()) else None
    return result


def identical_dll_in_zip(alternate, primary, name):
    _, url, size, expected, _ = alternate
    with tempfile.TemporaryDirectory(prefix="catalog-alternate-zip-") as temp:
        path = Path(temp) / "alternate.zip"
        download(url, path, size, expected)
        with zipfile.ZipFile(path) as archive:
            dlls = archive_dlls(archive)
            if (len(archive.infolist()) != 1 or len(dlls) != 1 or
                    dlls[0].orig_filename.casefold() != name.casefold() or
                    dlls[0].file_size != primary[2]):
                return False
            with archive.open(dlls[0]) as source:
                return hashlib.file_digest(source, "sha256").hexdigest() == primary[3]


def review_alternate_zip(row, release, primary, old, cache):
    if (not release.get("alternateZipCandidate") or release.get("packageMembership") != "requiresReview" or
            not primary[3]):
        return False
    members = release.get("otherAssets") or []
    metadata = release.get("packageMetadata") or {}
    if (len(members) != 1 or metadata.get("assetSha256") != primary[3] or
            normalized(metadata.get("assembly")) != normalized(PurePosixPath(release["asset"]["name"]).stem)):
        return False
    archive = members[0]
    alternate = asset_plan(row["repository"], {"asset": archive, "tag": release["tag"]})
    if alternate[4] != ".zip" or not alternate[3] or alternate[2] > primary[2] + MIB:
        return False
    previous_asset = old.get("asset") or {}
    previously_verified = (old.get("packageMembership") == "singleReleaseAsset" and
                           previous_asset.get("name") == release["asset"]["name"] and
                           previous_asset.get("size") == primary[2] and
                           old.get("alternativeAssets") == members and
                           (old.get("packageMetadata") or {}).get("assetSha256") == primary[3])
    key = json.dumps(("alternateZip", CACHE_VERSION, alternate[3], primary[3], primary[2],
                      release["asset"]["name"].casefold()), separators=(",", ":"))
    if not previously_verified:
        if key not in cache:
            cache[key] = identical_dll_in_zip(alternate, primary, release["asset"]["name"])
        if cache[key] is not True:
            return False
    release["packageMembership"] = "singleReleaseAsset"
    release["otherAssets"] = []
    release["alternativeAssets"] = members
    release["reviewedAsset"] = True
    release.pop("alternateZipCandidate", None)
    return True


def enrich(catalog, previous, cache, reader, scope=None, workers=6):
    previous_rows = {row["id"]: row for row in previous.get("mods", [])}
    stats, plans, assignments, validations = collections.Counter(), {}, [], []
    dependency_refreshes = 0
    for row in catalog["mods"]:
        if scope and row["repository"] not in scope:
            continue
        for channel, release in (row.get("channels") or {}).items():
            if not release:
                continue
            old = (previous_rows.get(row["id"], {}).get("channels") or {}).get(channel) or {}
            old_metadata = old.get("packageMetadata")
            old_identity = reviewed_identity(old)
            release.pop("packageMetadata", None)
            if release.get("identitySource") == "packageMetadata":
                release.pop("identitySource")
                release.pop("identity", None)
            try:
                plan = asset_plan(row["repository"], release)
            except Rejected as error:
                stats[str(error)] += 1
                continue
            publisher_dll = "collection" in row.get("origins", []) and plan[4] == ".dll" and bool(plan[3])
            validations.append((row, release, plan, old, publisher_dll))
            key = json.dumps((CACHE_VERSION, plan[0], "melonInfo") if publisher_dll else
                             (CACHE_VERSION, plan[0]), separators=(",", ":"))
            if (old_metadata and old_metadata.get("inspectionVersion") == CACHE_VERSION and
                    (not publisher_dll or "declaredIdentity" in old_metadata)):
                try:
                    if (asset_plan(row["repository"], old)[0] == plan[0] and
                            old_identity == reviewed_identity(release) and
                            (not plan[3] or old_metadata.get("assetSha256") == plan[3])):
                        release["packageMetadata"] = old_metadata
                        stats["reusedPublished"] += 1
                        needs_members = old_metadata.get("includesModComponent") and "componentMembers" not in old_metadata
                        if ("assemblyVersion" in old_metadata and not needs_members) or dependency_refreshes >= 12:
                            continue
                        cached = cache.get(key)
                        if cached is None or (needs_members and "members" not in cached) or any(
                                "assemblyVersion" not in binary for binary in cached.get("binaries", [])):
                            plans[key] = plan
                            dependency_refreshes += 1
                except Rejected:
                    pass
            assignments.append((row, release, key))
            if key not in cache:
                plans[key] = plan

    def inspect(item):
        key, plan = item
        try:
            return key, examine(plan, reader), None
        except (Rejected, zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError,
                subprocess.TimeoutExpired, ValueError) as error:
            reason = str(error) if isinstance(error, Rejected) else type(error).__name__
            return key, None, reason

    stats["assetInspections"] = len(plans)
    failures = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for key, verified, error in pool.map(inspect, plans.items()):
            if verified is not None:
                cache[key] = verified
            else:
                failures[key] = error
    for row, release, key in assignments:
        try:
            if key in failures:
                raise Rejected(failures[key])
            if key not in plans:
                stats["reusedInspection"] += 1
            release["packageMetadata"] = select_result(row, release, cache[key])
            stats["publishedInspections"] += 1
        except Rejected as error:
            stats[str(error)] += 1
    for row, release, plan, old, publisher_dll in validations:
        metadata = release.get("packageMetadata") or {}
        if publisher_dll and metadata.get("declaredIdentity"):
            collection_identity(row, release, metadata)
        try:
            if review_alternate_zip(row, release, plan, old, cache):
                stats["verifiedAlternateZips"] += 1
        except (Rejected, zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError) as error:
            stats["alternateZip:" + (str(error) if isinstance(error, Rejected) else type(error).__name__)] += 1
    return dict(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("catalog", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("reader", type=Path)
    args = parser.parse_args()
    catalog = json.loads(args.catalog.read_bytes())
    cache = json.loads(args.cache.read_bytes()) if args.cache.exists() else {}
    from copy import deepcopy
    report = enrich(catalog, deepcopy(catalog), cache, args.reader.resolve())
    args.output.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    args.cache.write_text(json.dumps(cache, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, sort_keys=True))
