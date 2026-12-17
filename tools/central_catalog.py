"""Maintain a durable mod registry and publish one independent read-only snapshot."""
import argparse
import datetime as dt
from email.utils import parsedate_to_datetime
import json
import os
import re
import subprocess
import tempfile
import time
import uuid

import community_sync
import community_metadata
from package_size_policy import ARCHIVE_BYTES, supported_size
from pathlib import Path
from release_channels import is_preview
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
DISCOVERY = "https://tldmods.net/api.json?details"
API = "https://api.github.com"
REPO = re.compile(r"/?([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)/?")
DOWNLOAD = re.compile(r"/([^/]+/[^/]+)/releases/(?:download/(.+)|latest/download)/([^/]+)")
VERSION = re.compile(r"v?\.?(0|[1-9]\d*)(?:\.(0|[1-9]\d*))?(?:\.(0|[1-9]\d*))?(?:\.(0|[1-9]\d*))?(-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?", re.I)
EXTENSIONS = {".dll", ".zip", ".rar", ".7z", ".modcomponent"}
PACKAGE_EXTENSIONS = EXTENSIONS | {".bundle", ".unity3d", ".raw", ".dat", ".pak", ".json"}
MAX_BYTES = 8 * 1024 * 1024
PAGE_SIZE = 50
MAX_PAGES = 2


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def next_catalog_sync(now, workflow):
    """Read the daily UTC schedule from the workflow rather than duplicating it."""
    schedules = re.findall(r"(?m)^\s*- cron:\s*['\"]([^'\"]+)['\"]\s*$", workflow)
    slots = []
    for schedule in schedules:
        match = re.fullmatch(r"(\d{1,2}) (\*|\d{1,2}(?:-\d{1,2})?)(?:/(\d{1,2}))? \* \* \*", schedule)
        if not match:
            raise ValueError("Unsupported unified catalog cron schedule")
        minute, hours, step = match.groups()
        hour_range = [0, 23] if hours == "*" else list(map(int, hours.split("-")))
        start, end = hour_range[0], hour_range[-1]
        if int(minute) > 59 or not start <= end <= 23 or step == "0":
            raise ValueError("Invalid unified catalog cron schedule")
        slots.extend((hour, int(minute)) for hour in range(start, end + 1, int(step or 1)))
    if not slots:
        raise ValueError("Missing unified catalog cron schedule")
    now = now.astimezone(dt.timezone.utc)
    today = [now.replace(hour=hour, minute=minute, second=0, microsecond=0) for hour, minute in sorted(slots)]
    return next((slot for slot in today if slot > now), today[0] + dt.timedelta(days=1))


def record_catalog_sync(catalog, previous, now, workflow, targeted):
    old = previous.get("sync", {})
    if targeted and catalog.get("mods") == previous.get("mods"):
        if old:
            catalog["sync"] = old
        return
    catalog["sync"] = {
        "lastSuccessfulUpdate": now.isoformat(timespec="seconds"),
        "nextScheduledSync": (old.get("nextScheduledSync") if targeted else None)
        or next_catalog_sync(now, workflow).isoformat(timespec="seconds"),
    }


def read(path, default):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else default


def write(path, value, limit=MAX_BYTES):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    if len(data) > limit:
        raise ValueError(f"{path.name} exceeds the JSON size limit")
    if path.exists() and path.read_bytes() == data:
        return len(data)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        temp = Path(pending.name)
        try:
            pending.write(data)
        except BaseException:
            pending.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return len(data)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def github_repo(value):
    uri = urlsplit(value or "")
    if uri.scheme != "https" or uri.netloc.lower() != "github.com":
        return None
    match = REPO.fullmatch(uri.path.split("/releases", 1)[0])
    return match[1].lower() if match else None


def tag_parts(tag):
    if not tag:
        return None
    for offset in (0, *(i + 1 for i, char in enumerate(tag) if char in "/-_")):
        version = VERSION.fullmatch(tag[offset:])
        if version:
            numbers = tuple(int(value or 0) for value in version.groups()[:4])
            # A stable tag sorts after pre-releases with the same numeric core.
            suffix = version[5]
            pre = tuple((0, int(part)) if part.isdigit() else (1, part)
                        for part in (suffix or "")[1:].split(".") if part)
            return tag[:offset], tag[offset:].lstrip("vV."), (numbers, suffix is None, pre)
    return None


def selector(repository, name, asset, tag, source_version, author, compatibility, dependencies, origin):
    parsed = tag_parts(tag)
    separate = bool(parsed and tag_parts(source_version) and parsed[2] != tag_parts(source_version)[2])
    return {"repository": repository, "name": name, "author": author, "asset": asset, "seedTag": tag,
            "tagPrefix": parsed[0] if parsed else "", "seedVersion": source_version,
            "separateVersion": separate, "compatibility": compatibility, "dependencies": dependencies,
            "origins": [origin]}


def community_mod(mod):
    name = mod.get("DisplayName") or mod.get("Name")
    if not isinstance(name, str) or not name.strip():
        return None
    url = urlsplit(mod.get("Download") or "")
    match = DOWNLOAD.fullmatch(url.path) if url.scheme == "https" and url.netloc.lower() == "github.com" else None
    declared = github_repo(mod.get("ModUrl"))
    repo = declared or (match[1].lower() if match else github_repo(mod.get("Download")))
    if not repo:
        return None
    asset, tag = (unquote(match[3]), unquote(match[2]) if match[2] else None) if match and match[1].lower() == repo else (None, None)
    tested = mod.get("TestedOn") or {}
    status = mod.get("Status") or {}
    compatibility = {"source": "tldmods.net", "version": mod.get("Version"),
                     "game": tested.get("tld"), "loader": tested.get("ml"),
                     "working": status.get("working"), "beta": status.get("beta")}
    return selector(repo, name, asset, tag, mod.get("Version"), mod.get("Author"),
                    compatibility, mod.get("Dependencies") or [], "community")


def owned_mod(mod):
    repo = github_repo(mod.get("repository"))
    if not repo:
        return None
    compatibility = {"source": "publisher", "version": mod.get("testedVersion"),
                     "game": mod.get("testedGame"), "loader": mod.get("testedLoader"),
                     "status": mod.get("testedStatus") or
                     ("Working" if mod.get("testedVersion") and mod.get("testedGame") else None),
                     "working": mod.get("testedStatus") == "Working" if mod.get("testedStatus") else
                     (True if mod.get("testedVersion") and mod.get("testedGame") else None)}
    result = selector(repo, mod["name"], mod.get("asset"), None, mod.get("version"), mod.get("author"),
                      compatibility, mod.get("dependencies") or [], "collection")
    result["compatibilityHistory"] = [
        {"source": "publisher", "version": item.get("version"), "game": item.get("game"),
         "loader": item.get("loader"), "status": item.get("status")}
        for item in mod.get("compatibilityHistory", []) if isinstance(item, dict) and item.get("version")
    ]
    return result


def folded(value):
    return "".join(c for c in (value or "").casefold() if c.isalnum())


def asset_family(asset, version):
    name = (asset or "").casefold()
    if version and tag_parts(version):
        name = re.sub(r"(?<![0-9.])" + re.escape(tag_parts(version)[1].casefold()) + r"(?=\.[a-z0-9]+$)",
                      "{version}", name)
    return name


def community_disambiguator(raw):
    mod = community_mod(raw)
    if mod:
        return json.dumps([mod["repository"], mod["tagPrefix"], asset_family(mod["asset"], mod["seedVersion"])])
    return json.dumps([raw.get("Source"), raw["ModUrl"], raw["Download"]], sort_keys=True)


def merge_compatibility(previous, incoming):
    records = {}
    for mod in (previous, incoming):
        for item in [*mod.get("compatibilityHistory", []), mod.get("compatibility") or {}]:
            if item.get("version") and item.get("game"):
                records[tuple(item.get(key) for key in ("source", "version", "game", "loader"))] = item
    return list(records.values())


def registry_matches(master, item):
    repo, name, asset = item["repository"], item["name"], item["asset"]
    family = asset_family(asset, item["seedVersion"])
    same_repo = [row for row in master if row["repository"] == repo or repo in row.get("repositoryAliases", [])]
    exact = [row for row in same_repo if row["tagPrefix"] == item["tagPrefix"] and family and
             asset_family(row["asset"], row["seedVersion"]) == family]
    if exact:
        return exact
    return [row for row in same_repo if folded(row["name"]) == folded(name) and
            (not row["asset"] or not asset or repo in row.get("repositoryAliases", []))]


def registry_protected(row):
    owner = (row.get("repository") or "").partition("/")[0].casefold()
    return row.get("protected") is True or owner == "gizlikodlar" or set(row["origins"]) != {"community"}


def protected_community_row(master, raw):
    item = community_mod(raw)
    if item is None:
        return False
    matches = registry_matches(master, item)
    if matches:
        return any(registry_protected(row) for row in matches)
    return registry_protected(item)


def sync_registry(master, collection, accepted, removed):
    prior = list(master)
    master = merge(master, (owned_mod(mod) for mod in collection))
    for row in master:
        if registry_protected(row):
            row.pop("communityInactive", None)
    if accepted is None:
        return master
    candidates = [item for row in accepted if (item := community_mod(row))]
    master = merge(master, candidates)
    present = {row["id"] for item in candidates for row in registry_matches(master, item)}
    for row in master:
        if row["id"] in present:
            row.pop("communityInactive", None)
    for raw in removed:
        item = community_mod(raw)
        matches = registry_matches(prior, item) if item else []
        if len(matches) == 1 and matches[0]["id"] not in present and not registry_protected(matches[0]):
            matches[0]["communityInactive"] = True
    return master


def remember_catalog_aliases(master, community):
    """Attach the names from one source record only to its unambiguous asset track."""
    unresolved = []
    for raw in community:
        item = community_mod(raw)
        if item is None:
            unresolved.append({"name": raw.get("Name"), "reason": "no GitHub repository identity"})
            continue
        family = asset_family(item["asset"], item["seedVersion"])
        matches = [row for row in registry_matches(master, item) if family and
                   row["tagPrefix"] == item["tagPrefix"] and
                   asset_family(row["asset"], row["seedVersion"]) == family]
        if len(matches) != 1:
            unresolved.append({"name": raw.get("Name"), "repository": item["repository"],
                               "reason": "no unique registry asset track"})
            continue
        row = matches[0]
        names = {row["name"].casefold()}
        aliases = []
        for value in [*row.get("aliases", []), raw.get("Name"), raw.get("DisplayName")]:
            if isinstance(value, str) and 0 < len(value.strip()) <= 240 and value.strip().casefold() not in names:
                value = value.strip()
                names.add(value.casefold())
                aliases.append(value)
        if aliases:
            row["aliases"] = aliases
    return unresolved


def merge(master, candidates):
    for item in (candidate for candidate in candidates if candidate is not None):
        repo, name, asset = item["repository"], item["name"], item["asset"]
        family = asset_family(asset, item["seedVersion"])
        matches = registry_matches(master, item)
        if len(matches) > 1:
            continue
        if len(matches) == 1:
            existing = matches[0]
            previous = existing.get("compatibility") or {}
            history = merge_compatibility(existing, item)
            if history or "compatibilityHistory" in existing:
                existing["compatibilityHistory"] = history
            protected = any(existing.get(key) for key in (
                "verifiedPackages", "verifiedIdentities", "assetSelectors", "repositoryAliases",
                "verifiedRepositoryId", "excludedLegacyTags", "unattestedObservations"))
            upstream_only = set(existing["origins"]) == {"community"} and item["origins"] == ["community"]
            if upstream_only and not protected:
                for key in ("name", "author"):
                    existing[key] = item[key]
            if asset and not protected and (not existing["asset"] or
                    upstream_only and existing["tagPrefix"] == item["tagPrefix"] and
                    asset_family(existing["asset"], existing["seedVersion"]) == family):
                for key in ("asset", "seedTag", "tagPrefix", "seedVersion", "separateVersion"):
                    existing[key] = item[key]
            existing["origins"] = sorted(set(existing["origins"] + item["origins"]))
            previous_version = tag_parts(previous.get("version"))
            incoming_version = tag_parts((item.get("compatibility") or {}).get("version"))
            older_publisher_record = (previous.get("source") == "publisher" and previous_version and
                                      (not incoming_version or incoming_version[2] < previous_version[2]))
            if (not protected or previous.get("version") == (item.get("compatibility") or {}).get("version")) and (
                    previous.get("source") != "publisher" or ("collection" in item["origins"] and not older_publisher_record)):
                existing["compatibility"] = item["compatibility"]
                if not protected or item["origins"] == ["collection"]:
                    existing["dependencies"] = item["dependencies"]
            continue
        seed = f"tldmodcatalog:{repo}|{item['tagPrefix']}|{family or folded(name)}"
        item["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, seed))
        if not any(existing["id"] == item["id"] for existing in master):
            master.append(item)
    return sorted(master, key=lambda item: (item["repository"], item["id"]))


class Client:
    def __init__(self, cache, token, budget=860, retry_at=0):
        self.cache, self.token, self.budget = cache, token, budget
        self.opener = build_opener(NoRedirect())
        self.requests = self.not_modified = self.failures = self.deferred = 0
        self.conditionals = self.etags_received = self.etags_unchanged = 0
        self.remaining = None
        self.limit = None
        self.first_used = self.last_used = None
        self.timestamp_repositories = set()
        self.retry_at = retry_at
        self.stopped = retry_at > time.time()

    def fetch(self, url, github=False):
        if github and (self.stopped or self.requests >= self.budget):
            self.deferred += 1
            return None
        headers = {"User-Agent": "TLDModCatalog", "Accept": "application/json"}
        cached = self.cache.get(url, {}) if github else {}
        if github:
            target = urlsplit(url)
            if target.scheme != "https" or target.netloc != "api.github.com" or not target.path.startswith("/repos/"):
                raise ValueError("Untrusted GitHub API URL")
            headers["Authorization"] = "Bearer " + self.token
            etag = cached.get("etag")
            cached_assets = cached.get("value")
            old_release_cache = isinstance(cached_assets, list) and (
                any("name" not in release for release in cached_assets) or
                (target.path.removeprefix("/repos/").removesuffix("/releases") in self.timestamp_repositories and
                 any("updated_at" not in asset for release in cached_assets for asset in release.get("assets", []))))
            if etag and not old_release_cache:
                headers["If-None-Match"] = etag
                self.conditionals += 1
            self.requests += 1
        try:
            with self.opener.open(Request(url, headers=headers), timeout=18) as response:
                if github:
                    self.observe(response.headers)
                data = response.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise ValueError("Response exceeds size limit")
                value = json.loads(data)
                if github:
                    value = compact_api_value(value)
                    response_etag = response.headers.get("ETag")
                    if response_etag:
                        self.etags_received += 1
                        if response_etag == headers.get("If-None-Match"):
                            self.etags_unchanged += 1
                    self.cache[url] = {"etag": response_etag, "value": value}
                return value
        except HTTPError as error:
            try:
                if github:
                    self.observe(error.headers)
                    if error.code == 304 and "value" in cached:
                        self.not_modified += 1
                        return cached["value"]
                    if error.code in (403, 429, 401):
                        self.stopped = True
                    if error.code in (403, 429):
                        self.defer_until(error.headers, default_delay=120)
                self.failures += 1
                return None
            finally:
                error.close()
        except (URLError, OSError, ValueError):
            self.failures += 1
            return None

    def observe(self, headers):
        for key, field in (("X-RateLimit-Remaining", "remaining"), ("X-RateLimit-Limit", "limit"),
                           ("X-RateLimit-Used", "last_used")):
            value = headers.get(key)
            if value and value.isdecimal():
                setattr(self, field, int(value))
        if self.first_used is None and self.last_used is not None:
            self.first_used = self.last_used
        if self.remaining is not None and self.remaining <= 35:
            self.stopped = True
            self.defer_until(headers, default_delay=3600)

    def defer_until(self, headers, default_delay):
        now = time.time()
        retry = headers.get("Retry-After") or ""
        reset = headers.get("X-RateLimit-Reset") or ""
        suggested = []
        if retry.isdecimal():
            suggested.append(now + int(retry))
        elif retry:
            try:
                suggested.append(parsedate_to_datetime(retry).timestamp())
            except (ValueError, TypeError, OverflowError):
                pass
        if reset.isdecimal() and self.remaining is not None and self.remaining <= 35:
            suggested.append(int(reset))
        self.retry_at = max(self.retry_at, *(suggested or [now + default_delay]))


def compact_api_value(value):
    if isinstance(value, dict):
        return {key: value.get(key) for key in ("id", "full_name", "private")}
    if not isinstance(value, list):
        return None
    return [{**{key: release.get(key) for key in ("id", "tag_name", "name", "draft", "prerelease", "published_at")},
             "assets": [{key: asset.get(key) for key in ("id", "name", "state", "size", "digest", "browser_download_url", "updated_at")}
                        for asset in release.get("assets", [])]} for release in value]


def scan_repo(repo, client):
    root = f"{API}/repos/{repo}"
    public = client.fetch(root, github=True)
    if (not isinstance(public, dict) or public.get("private") is not False or
            str(public.get("full_name", "")).casefold() != repo or not isinstance(public.get("id"), int)):
        return None
    releases = []
    for page in range(1, MAX_PAGES + 1):
        result = client.fetch(f"{root}/releases?per_page={PAGE_SIZE}&page={page}", github=True)
        if not isinstance(result, list):
            return None
        releases.extend(result)
        if len(result) < PAGE_SIZE:
            return public["id"], releases, True
    return public["id"], releases, False


def release_asset(repo, tag, raw):
    name = raw.get("name") or ""
    url = urlsplit(raw.get("browser_download_url") or "")
    match = DOWNLOAD.fullmatch(url.path)
    if (not match or url.scheme != "https" or url.netloc.lower() != "github.com" or url.query or url.fragment or
            match[1].lower() != repo or match[2] is None or unquote(match[2]) != tag or unquote(match[3]) != name or
            "/" in name or "\\" in name or raw.get("state") != "uploaded" or
            not isinstance(raw.get("size"), int) or raw["size"] <= 0 or not isinstance(raw.get("id"), int)):
        return None
    digest = raw.get("digest") or ""
    if digest and not re.fullmatch(r"sha256:[a-fA-F0-9]{64}", digest):
        return None
    return {"id": raw["id"], "name": name, "url": url.geturl(), "size": raw["size"],
            "sha256": digest[7:].lower() if re.fullmatch(r"sha256:[a-fA-F0-9]{64}", digest) else None,
            **({"updatedAt": raw["updated_at"]} if raw.get("updated_at") else {})}


def resolved_asset(asset, record, repo_id, release_id, allow_catalog):
    """Validate a hash against its source and the immutable parts of the review record."""
    expected = record.get("sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
        return None
    github = asset["sha256"]
    if github and github != expected:
        return None
    pin = record.get("catalogPin")
    publisher = record.get("publisherSha256")
    if publisher and publisher != expected:
        return None
    if pin:
        if (not allow_catalog or not asset.get("updatedAt") or
                pin != {"repositoryId": repo_id, "releaseId": release_id, "assetId": asset["id"],
                        "size": asset["size"], "updatedAt": asset["updatedAt"]}):
            return None
    if not github and not (publisher or pin):
        return None
    hashes = {key: value for key, value in (
        ("publisherSha256", publisher), ("githubAssetDigest", github),
        ("catalogSha256", expected if pin else None)) if value}
    return {**asset, "hashes": hashes, "expectedSha256": expected,
            "hashSource": next(iter(hashes)), "communityCatalogHash": bool(pin)}

def possible_package_members(assets, primary):
    return [asset for asset in assets if asset["id"] != primary["id"] and
            Path(asset["name"]).suffix.casefold() in PACKAGE_EXTENSIONS]


def reviewed_package_parts(assets, primary, record, repo_id, release, allow_catalog):
    def resolve(declarations):
        verified = []
        for declaration in declarations:
            matches = [asset for asset in assets if asset["name"] == declaration["name"]]
            if len(matches) != 1 or matches[0]["id"] == primary["id"]:
                return None
            asset = resolved_asset(matches[0], declaration, repo_id, release.get("id"), allow_catalog)
            if asset is None or any(asset["id"] == previous["id"] for previous in verified):
                return None
            verified.append(asset)
        return verified

    members = resolve(record.get("members", []))
    variants = record.get("gameVariants", [])
    if members is None or len(variants) > 16:
        return None
    if not variants:
        return members, []
    if (not record.get("membershipTag") or members or
            record["packageMembership"] not in ("singleReleaseAsset", "publisherDeclaredIndependent") or
            len(assets) != len(release.get("assets", []))):
        return None
    alternatives = resolve(variants)
    if alternatives is None or {asset["id"] for asset in alternatives} != {
            asset["id"] for asset in possible_package_members(assets, primary)}:
        return None

    def game_range(metadata):
        minimum, maximum = (tag_parts(metadata.get(bound)) for bound in ("minimumGame", "maximumGame"))
        if any(metadata.get(bound) is not None and (parsed is None or parsed[0] or not parsed[2][1])
               for bound, parsed in (("minimumGame", minimum), ("maximumGame", maximum))):
            return None
        lower = minimum[2][0] if minimum else (0,) * 4
        upper = maximum[2][0] if maximum else (float("inf"),) * 4
        return (lower, upper) if lower <= upper else None

    primary_range = game_range(record)
    if primary_range is None:
        return None
    ranges = [primary_range]
    for variant in variants:
        bounds = game_range(variant)
        version = tag_parts(variant.get("version"))
        if bounds is None or version is None or version[0] or Path(variant["name"]).suffix.casefold() not in EXTENSIONS or any(
                bounds[0] <= upper and lower <= bounds[1] for lower, upper in ranges):
            return None
        ranges.append(bounds)
    return members, [
        {"asset": asset, **{key: variant[key] for key in ("version", "minimumGame", "maximumGame", "manualOnly") if key in variant}}
        for asset, variant in zip(alternatives, variants)]


def verified_choices(mod, releases, complete, repository_id=None):
    """Reuse static inspection only while the exact GitHub asset bytes still match."""
    records = mod.get("verifiedPackages", [])
    selected = {"stable": None, "prerelease": None}
    pending = set()
    allow_catalog = mod.get("origins") == ["community"]
    excluded = set(mod.get("excludedLegacyTags", []))
    names = {name.casefold() for name in mod.get("assetSelectors", [])}
    names.update(record["asset"].casefold() for record in records)
    for channel in selected:
        choices = []
        unresolved = []
        for release in releases:
            if release.get("draft") is not False:
                continue
            tag = release.get("tag_name") or ""
            if tag in excluded:
                continue
            parsed = tag_parts(tag)
            exact_review = any(record.get("membershipTag") == tag for record in records)
            if parsed and parsed[0] != mod["tagPrefix"] and not exact_review:
                continue
            preview = bool(is_preview(release) or (parsed and not parsed[2][1]))
            assets = [asset for raw in release.get("assets", [])
                      if (asset := release_asset(mod["repository"], tag, raw)) is not None]
            matches = [asset for asset in assets if asset["name"].casefold() in names and
                       (preview or is_preview(release, asset["name"])) == (channel == "prerelease")]
            if not matches:
                continue
            evidence = []
            for asset in matches:
                for record in records:
                    if (record["asset"].casefold() != asset["name"].casefold() or
                            (record.get("membershipTag") and record["membershipTag"] != tag)):
                        continue
                    source = resolved_asset(asset, record, repository_id, release.get("id"), allow_catalog)
                    if source is None:
                        continue
                    parts = reviewed_package_parts(assets, source, record, repository_id, release, allow_catalog)
                    if parts is not None:
                        evidence.append((source, record, *parts))
            if len(evidence) > 1:
                specific = [item for item in evidence if item[1].get("membershipTag") == tag]
                if specific:
                    evidence = specific
            if len(evidence) != 1:
                unresolved.append((parsed, release.get("published_at") or ""))
                continue
            source, record, members, game_variants = evidence[0]
            version = tag_parts(record["version"])
            if not version or version[0] or (channel == "stable" and not version[2][1]):
                unresolved.append((None, release.get("published_at") or ""))
                continue
            choices.append((version[2], parsed, release, source, record, members, game_variants))
        if choices:
            highest = max(item[0] for item in choices)
            top = [item for item in choices if item[0] == highest]
            # An explicitly reviewed release tag can order builds of the same declared mod version.
            # Different tag namespaces, aliases and indistinguishable tags do not break a tie.
            if len(top) > 1 and all(item[1] and item[1][0] == mod["tagPrefix"] for item in top):
                highest_tag = max(item[1][2] for item in top)
                top = [item for item in top if item[1][2] == highest_tag]
            if len(top) != 1:
                pending.add(channel)
                continue
            _, parsed, release, asset, record, members, game_variants = top[0]
            published = release.get("published_at") or ""
            # An unresolved newer release must still trigger review. Only compare its tag with
            # the package version when the selected release establishes that convention.
            tag_tracks_version = bool(parsed and parsed[2] == highest and not mod["separateVersion"])
            if any((not date or not published or date >= published) and
                   (not tag_tracks_version or not unknown or unknown[0] != mod["tagPrefix"] or unknown[2] >= highest)
                   for unknown, date in unresolved):
                pending.add(channel)
                continue
            tag = release["tag_name"]
            selected[channel] = {"releaseId": release.get("id"), "tag": tag,
                                 "releaseVersion": parsed[1] if parsed else None,
                                 "version": record["version"], "versionSource": record["versionSource"],
                                 "publishedAt": release.get("published_at"), "asset": asset,
                                 "otherAssets": members, "packageMembership": record["packageMembership"] if record.get("membershipTag") or
                                 len(release.get("assets", [])) == 1 else "requiresReview",
                                 "identity": record["identity"], "reviewedAsset": True,
                                 **{key: record[key] for key in ("minimumGame", "maximumGame", "requiresDlc", "resourceRoot")
                                    if key in record},
                                 **({"gameVariants": game_variants} if game_variants else {}),
                                 **({"installationBlockers": record["installationBlockers"]}
                                    if record.get("installationBlockers") else {}),
                                 **({"variants": record["variants"]} if record.get("variants") else {}),
                                 **({"archiveMembers": record["archiveMembers"]} if record.get("archiveMembers") else {}),
                                 **({"requiredAssembly": record["requiredAssembly"]}
                                    if record.get("requiredAssembly") else {})}
        elif unresolved:
            pending.add(channel)
    status = ("history_incomplete" if not complete else "asset_changed_requires_verification" if "stable" in pending or (pending and not selected["stable"])
              else "matched" if any(selected.values()) else "no_matching_release")
    return {key: apply_package_size_policy(value) for key, value in selected.items()}, status


def choose(mod, releases, complete, repository_id=None, *, allow_older_stable=False):
    if mod.get('verifiedPackages'):
        return verified_choices(mod, releases, complete, repository_id)
    chosen = {"stable": None, "prerelease": None}
    if not mod["asset"] or Path(mod["asset"]).suffix.casefold() not in EXTENSIONS:
        return chosen, "asset_selector_missing"
    candidates = {key: [] for key in chosen}
    family = asset_family(mod["asset"], mod["seedVersion"])
    for release in releases:
        tag = release.get("tag_name") or ""
        parsed = tag_parts(tag)
        if release.get("draft") is not False or not parsed or parsed[0] != mod["tagPrefix"]:
            continue
        _, version, order = parsed
        assets = [asset for raw in release.get("assets", [])
                  if (asset := release_asset(mod["repository"], tag, raw)) is not None]
        matches = [asset for asset in assets if asset["name"] == mod["asset"] or
                   asset_family(asset["name"], version) == family]
        if not matches:
            continue
        channel = "prerelease" if not order[1] or any(is_preview(release, asset["name"]) for asset in matches) else "stable"
        if len(matches) != 1:
            candidates[channel].append((order, release.get("published_at") or "", None))
            continue
        selected = matches[0]
        siblings = [asset for asset in assets if asset["id"] != selected["id"]]
        possible_components = possible_package_members(assets, selected)
        candidate = {"releaseId": release.get("id"), "tag": tag, "releaseVersion": version,
                     "version": None if mod["separateVersion"] else version,
                     "versionSource": "releaseTagOnly" if mod["separateVersion"] else "releaseTag",
                     "publishedAt": release.get("published_at"), "asset": {**selected,
                         **({"hashes": {"githubAssetDigest": selected["sha256"]},
                             "expectedSha256": selected["sha256"], "hashSource": "githubAssetDigest"}
                            if selected["sha256"] else {})},
                     "otherAssets": possible_components,
                     "packageMembership": "requiresReview" if possible_components or
                     len(assets) != len(release.get("assets", [])) else "singleReleaseAsset"}
        # An archive beside a DLL can be an alternative format or part of the package.
        if (selected["name"].casefold().endswith(".dll") and len(possible_components) == 1 and
                possible_components[0]["name"].casefold().endswith(".zip") and
                len(assets) == len(release.get("assets", [])) and
                all(asset == possible_components[0] or asset["name"].casefold() in
                    {"sha256sums", "sha256sums.txt", "checksums.txt"} for asset in siblings)):
            candidate["alternateZipCandidate"] = True
        # Static identity evidence only applies to the exact archive it was reviewed against.
        reviews = [review for review in mod.get("verifiedIdentities", [])
                   if (review["tag"] == tag and review["asset"] == selected["name"] and
                       selected["sha256"] and review["sha256"] == selected["sha256"])]
        if len(reviews) == 1:
            candidate.update(identity=reviews[0]["identity"], version=reviews[0]["version"],
                             versionSource="melonInfo")
        candidates[channel].append((order, release.get("published_at") or "", candidate))
    ambiguous = False
    inconsistent_order = False
    for key, versions in candidates.items():
        if not versions:
            continue
        latest = max(rank for rank, _, _ in versions)
        top = [(published, candidate) for rank, published, candidate in versions if rank == latest]
        newest_publication = max(published for _, published, _ in versions)
        if top and max(published for published, _ in top) < newest_publication:
            inconsistent_order = True
            top = [(published, candidate) for _, published, candidate in versions if published == newest_publication]
        if len(top) == 1 and top[0][1] is not None:
            chosen[key] = top[0][1]
        else:
            ambiguous = True
    seed = tag_parts(mod["seedVersion"])
    stable = tag_parts(chosen["stable"]["releaseVersion"]) if chosen["stable"] else None
    preview = tag_parts(chosen["prerelease"]["releaseVersion"]) if chosen["prerelease"] else None
    seed_is_preview = ((mod.get("compatibility") or {}).get("beta") is True or
                       (seed and (not seed[2][1] or (preview and preview[2][0] == seed[2][0]))))
    below_baseline = bool(stable and seed and stable[2] < seed[2] and not seed_is_preview and not allow_older_stable)
    status = ("ambiguous_release" if ambiguous else "independent_version_requires_mapping" if mod["separateVersion"]
              else "version_order_conflict" if inconsistent_order else "catalog_baseline_unconfirmed" if below_baseline
              else "history_incomplete" if not complete else "matched" if any(chosen.values()) else "no_matching_release")
    if status in ("version_order_conflict", "catalog_baseline_unconfirmed"):
        for candidate in chosen.values():
            if candidate:
                candidate["version"] = None
                candidate["versionSource"] = "releaseTagOnly"
    return {key: apply_package_size_policy(value) for key, value in chosen.items()}, status


def reconcile_new_assets(catalog, registry, scans, cache, reader, previous=None):
    """Inspect a renamed full package only when its release track is unambiguous."""
    import package_metadata

    mods = {mod["id"]: mod for mod in registry}
    previous_rows = {row["id"]: row for row in (previous or {}).get("mods", [])}
    tracks = {}
    for mod in registry:
        key = (mod["repository"], mod["tagPrefix"])
        tracks[key] = tracks.get(key, 0) + 1
    inspected = 0
    for row in catalog["mods"]:
        mod = mods[row["id"]]
        scan = scans.get(row["repository"])
        if (not scan or not scan[2] or scan[0] != row.get("repositoryId") or not mod.get("asset") or
                mod.get("separateVersion") or tracks[(mod["repository"], mod["tagPrefix"])] != 1 or
                row["status"] not in {"matched", "asset_changed_requires_verification", "no_matching_release"}):
            continue
        row.pop("unverifiedReleases", None)
        channels = row["channels"]
        for channel in ("stable", "prerelease"):
            current = channels.get(channel)
            prior_release = current or (previous_rows.get(row["id"], {}).get("channels", {}).get(channel) or {})
            baseline = tag_parts(prior_release.get("tag") or mod.get("seedTag") or mod.get("seedVersion"))
            published = prior_release.get("publishedAt") or ""
            newer = []
            for release in scan[1]:
                parsed = tag_parts(release.get("tag_name"))
                if (release.get("draft") is not False or not parsed or parsed[0] != mod["tagPrefix"] or
                        release.get("tag_name") in mod.get("excludedLegacyTags", []) or
                        (published and (release.get("published_at") or "") <= published) or
                        (baseline and parsed[2] <= baseline[2])):
                    continue
                assets = [asset for asset in release.get("assets", [])
                          if Path(asset.get("name") or "").suffix.casefold() in PACKAGE_EXTENSIONS]
                preview = not parsed[2][1] or any(is_preview(release, asset["name"]) for asset in assets)
                if assets and preview == (channel == "prerelease"):
                    newer.append((parsed[2], parsed[1], release, assets))
            if not newer:
                continue
            newest = max(value[0] for value in newer)
            latest = [value for value in newer if value[0] == newest]
            _, version, release, assets = latest[0]
            reason = "The newer release needs a verified complete package."
            prior = current or channels.get("stable")
            previous_asset = (prior or {}).get("asset") or {}
            suffix = Path(previous_asset.get("name") or mod["asset"]).suffix.casefold()
            if (len(latest) == len(assets) == 1 and not mod.get("verifiedPackages") and
                    suffix in package_metadata.TYPES and Path(assets[0]["name"]).suffix.casefold() == suffix and
                    prior and prior.get("packageMembership") in {"singleReleaseAsset", "publisherDeclaredIndependent"} and
                    reader is not None):
                promoted, _ = choose({**mod, "asset": assets[0]["name"]}, [release], True, scan[0])
                candidate = promoted[channel]
                if candidate and candidate.get("packageMembership") == "singleReleaseAsset":
                    try:
                        proof, used_cache = package_metadata.verify_asset_change(
                            row, prior, candidate, cache, reader, allow_download=inspected < 12)
                        inspected += not used_cache
                        if proof:
                            channels[channel] = candidate
                            row["status"] = "matched"
                            continue
                    except package_metadata.Rejected as error:
                        reason = str(error)
                        inspected += 1
            row.setdefault("unverifiedReleases", {})[channel] = {
                "tag": release["tag_name"], "version": version, "reason": reason
            }
        row["installationStatus"] = installation_status(row, channels, row["status"])
    return inspected


def retain_standalone_predecessors(catalog, registry, scans, cache, reader, previous, scope=None):
    """Carry a bounded, verified older DLL identity on its existing stable release track."""
    if reader is None:
        return 0
    import package_metadata

    tracks = {}
    for mod in registry:
        key = (mod["repository"], mod["tagPrefix"])
        tracks[key] = tracks.get(key, 0) + 1
    mods = {mod["id"]: mod for mod in registry}
    previous_rows = {row["id"]: row for row in (previous or {}).get("mods", [])}
    verified = attempts = 0
    membership = {"singleReleaseAsset", "publisherDeclaredIndependent"}
    for row in catalog["mods"]:
        repository = row["repository"]
        mod = mods[row["id"]]
        scan = scans.get(repository)
        current = row.get("channels", {}).get("stable")
        prior_row = previous_rows.get(row["id"], {})
        prior = (prior_row.get("channels") or {}).get("stable") or {}
        if (scope and repository not in scope or row["status"] != "matched" or not current or
                not scan or not scan[2] or scan[0] != row.get("repositoryId") or
                tracks[(repository, mod["tagPrefix"])] != 1 or current.get("packageMembership") not in membership or
                not current["asset"]["name"].casefold().endswith(".dll") or
                current.get("installationBlockers") or not current.get("packageMetadata")):
            continue
        same_repository = prior_row.get("repositoryId") == scan[0] and prior_row.get("repository") == repository
        if (same_repository and prior.get("tag") == current["tag"] and prior.get("releaseId") == current.get("releaseId") and
                prior.get("identity") and
                prior.get("asset") == current["asset"] and any(item.get("standaloneDll") for item in prior.get("verifiedPredecessors", []))):
            current["verifiedPredecessors"] = prior["verifiedPredecessors"]
            current["identity"] = prior["identity"]
            continue
        wanted = tag_parts(prior.get("version") if same_repository and prior.get("tag") != current["tag"] else mod.get("seedVersion"))
        selected = tag_parts(current.get("version"))
        if not wanted or not selected or not wanted[2][1] or wanted[2] >= selected[2]:
            continue
        candidates = [release for release in scan[1]
                      if release.get("draft") is False and release.get("prerelease") is False and
                      (parts := tag_parts(release.get("tag_name"))) and parts[0] == mod["tagPrefix"] and parts[2] == wanted[2]]
        if len(candidates) != 1:
            continue
        choices, result = choose(mod, candidates, True, scan[0], allow_older_stable=True)
        old = choices["stable"]
        if result != "matched" or not old or old.get("packageMembership") not in membership or old.get("installationBlockers"):
            continue
        try:
            attempts += 1
            evidence = package_metadata.verify_standalone_predecessor(row, old, current, cache, reader, attempts <= 12)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            continue
        existing = current.get("verifiedPredecessors", [])
        inherited = prior.get("verifiedPredecessors", []) if same_repository and old["tag"] == prior.get("tag") and (
            old.get("releaseId"), old["asset"].get("id"), old["asset"].get("sha256")) == (
            prior.get("releaseId"), prior["asset"].get("id"), prior["asset"].get("sha256")) else []
        records = {item["tag"]: item for item in [*inherited, *existing, evidence]}
        current["verifiedPredecessors"] = [evidence, *(item for tag, item in records.items() if tag != evidence["tag"])][:16]
        verified += 1
    return verified


def resolve_inspected_channels(catalog, registry, scans, cache, reader, scope=None):
    """Keep a proven prerelease out of stable and inspect the preceding release in its track."""
    import package_metadata

    mods = {mod["id"]: mod for mod in registry}
    results = {}
    for row in catalog["mods"]:
        repository = row["repository"]
        if scope and repository not in scope:
            continue
        channels = row.get("channels", {})
        mislabeled = channels.get("stable")
        if not mislabeled:
            continue
        declared = tag_parts((mislabeled.get("packageMetadata") or {}).get("declaredVersion"))
        if not declared or declared[0] or declared[2][1]:
            continue
        label = mislabeled.get("version")
        mislabeled["version"] = declared[1]
        mislabeled["versionSource"] = "melonInfo"
        mislabeled.pop("compatibility", None)
        preview = channels.get("prerelease")
        if not preview or declared[2] > (tag_parts(preview.get("version")) or ("", "", ()))[2]:
            channels["prerelease"] = mislabeled
        channels["stable"] = None

        scan = scans.get(repository)
        if (reader is None or row["status"] != "matched" or not scan or not scan[2] or
                scan[0] != row.get("repositoryId") or not label):
            continue
        excluded = {mislabeled["tag"]}
        for _ in range(3):
            releases = [release for release in scan[1] if release.get("tag_name") not in excluded]
            choices, status = choose(mods[row["id"]], releases, True, scan[0], allow_older_stable=True)
            candidate = choices["stable"]
            if (status != "matched" or not candidate or candidate.get("installationBlockers") or
                    candidate["packageMembership"] not in {
                        "singleReleaseAsset", "publisherDeclaredIndependent", "publisherDeclaredMembers"
                    }):
                break
            try:
                metadata = package_metadata.verify_stable_fallback(row, mislabeled, candidate, cache, reader)
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
                reason = str(error) if isinstance(error, package_metadata.Rejected) else type(error).__name__
                results[reason] = results.get(reason, 0) + 1
                break
            actual = tag_parts(metadata.get("declaredVersion"))
            expected = tag_parts(candidate.get("version"))
            if not actual or actual[0] or not expected:
                break
            if not actual[2][1]:
                excluded.add(candidate["tag"])
                continue
            if actual[2] != expected[2]:
                break
            candidate["packageMetadata"] = metadata
            candidate["stableFallbackFor"] = label
            channels["stable"] = candidate
            results["verified"] = results.get("verified", 0) + 1
            break
    return results


def scope_release_metadata(catalog, scope=None):
    """Attach dependencies to the release providing the matching evidence."""
    known = {}
    for row in catalog["mods"]:
        names = [row["name"], *row.get("aliases", [])]
        for release in row.get("channels", {}).values():
            if release:
                names.extend((release.get("identity", {}).get("assembly"),
                              release.get("packageMetadata", {}).get("assembly")))
        if Path(row.get("asset") or "").suffix.casefold() == ".dll":
            names.append(Path(row["asset"]).stem)
        for name in names:
            if name:
                known.setdefault(folded(name), set()).add(row["id"])

    for row in catalog["mods"]:
        if scope and row["repository"] not in scope:
            continue
        channels = row.get("channels", {})
        for release in channels.values():
            if not release:
                continue
            metadata = release.get("packageMetadata") or {}
            asset = release.get("asset") or {}
            seed = tag_parts(row.get("seedVersion"))
            actual = tag_parts(release.get("version"))
            source_tag = row.get("seedTag")
            release_tag = tag_parts(release.get("tag"))
            source_asset = row.get("asset")
            same_asset = ((asset.get("name") or "").casefold() == source_asset.casefold() if source_asset
                          else release.get("reviewedAsset") is True)
            same_discovery_release = (same_asset and
                                      (release.get("tag") == source_tag if source_tag and source_tag.casefold() != "latest" else
                                       seed and ((actual and seed[2] == actual[2]) or
                                                 (release_tag and seed[2] == release_tag[2]))))
            required = {name.casefold(): name for name in
                        (row.get("dependencies", []) if same_discovery_release else [])}
            for name in metadata.get("assemblyReferences", []):
                owners = known.get(folded(name), set())
                if len(owners) == 1 and row["id"] not in owners:
                    required[name.casefold()] = name
            for name in [*metadata.get("requiredMods", []), *metadata.get("contentDependencies", [])]:
                required[name.casefold()] = name
            if metadata.get("contentRequiresDlc"):
                release["requiresDlc"] = True
            if (metadata.get("includesModComponent") or any(
                    Path(member.get("name") or "").suffix.casefold() == ".modcomponent"
                    for member in (asset, *release.get("otherAssets", [])))):
                required["modcomponent"] = "ModComponent"
            optional = {name.casefold(): name for name in
                        [*release.get("optionalDependencies", []), *metadata.get("optionalMods", [])]}
            release["dependencies"] = sorted((name for key, name in required.items() if key not in optional),
                                             key=str.casefold)
            references = {name.casefold(): version for name, version in metadata.get("assemblyReferenceVersions", {}).items()}
            assembly_requirements = {name: references[name.casefold()] for name in release["dependencies"]
                                     if name.casefold() in references}
            if assembly_requirements:
                release["requiredAssemblyVersions"] = assembly_requirements
            else:
                release.pop("requiredAssemblyVersions", None)
            if optional:
                release["optionalDependencies"] = sorted(optional.values(), key=str.casefold)
        row["installationStatus"] = installation_status(row, channels, row["status"])


def apply_package_size_policy(release):
    if not release:
        return release
    asset = release["asset"]
    membership = release.get("packageMembership")
    members = release.get("otherAssets", [])
    required = [asset, *members] if membership == "publisherDeclaredMembers" else [asset]
    oversized = any(not supported_size(item["name"], item["size"]) for item in required) or (
        len(required) > 1 and sum(item["size"] for item in required) > ARCHIVE_BYTES)
    blockers = list(release.get("installationBlockers", []))
    if oversized:
        message = "Package exceeds the supported size policy."
        return {**release, "installationBlockers": blockers if message in blockers else blockers + [message]}
    if (membership == "manualOversizeDll" and not blockers and not members
            and Path(asset["name"]).suffix.casefold() == ".dll"):
        return {**release, "packageMembership": "singleReleaseAsset"}
    return release


def observed_versions(mod, releases):
    """Describe known official bytes without presenting them as verified update candidates."""
    observations = mod.get("unattestedObservations", [])
    if not observations:
        return {}
    candidates = {"stable": [], "prerelease": []}
    for release in releases:
        if release.get("draft") is not False:
            continue
        tag = release.get("tag_name") or ""
        parsed = tag_parts(tag)
        for raw in release.get("assets", []):
            asset = release_asset(mod["repository"], tag, raw)
            if not asset or asset["sha256"]:
                continue
            channel = "prerelease" if is_preview(release, asset["name"]) or (parsed and not parsed[2][1]) else "stable"
            for record in observations:
                if (record.get("tag"), record.get("assetId"), record.get("asset"), record.get("size")) != (
                        tag, asset["id"], asset["name"], asset["size"]):
                    continue
                candidates[channel].append((release.get("published_at") or "", {
                    "tag": tag, "version": record["version"], "versionSource": record["versionSource"],
                    "declaredName": record["declaredName"],
                    "observedAt": dt.datetime.fromtimestamp(record["observedAt"], dt.timezone.utc).isoformat(),
                    "source": "officialGitHubAsset", "publishedSha256Available": False,
                }))
    result = {}
    for channel, entries in candidates.items():
        if entries:
            latest = max(published for published, _ in entries)
            top = [value for published, value in entries if published == latest]
            if len(top) == 1:
                result[channel] = top[0]
    return result

def installation_status(mod, channels, status):
    main = channels.get("stable") or channels.get("prerelease")
    if mod.get("releaseTrackObservations") or mod.get("packageReview"):
        return "manual"
    if main is None:
        return "unconfirmed"
    if main.get("installationBlockers") or main.get("packageMembership") == "manualOversizeDll":
        return "manual"
    if (status == "matched" and main.get("reviewedAsset") and main["asset"].get("expectedSha256")
            and main["packageMembership"] != "requiresReview"):
        return "catalogReady"
    return "unconfirmed"

def publish(master, previous, client, only=None, resume=None):
    if isinstance(client, Client):
        client.timestamp_repositories = {mod["repository"] for mod in master if any(
            record.get("catalogPin") or any(member.get("catalogPin") for field in ("members", "gameVariants")
                                             for member in record.get(field, []))
            for record in mod.get("verifiedPackages", []))}
    by_id = {row["id"]: row for row in previous.get("mods", [])}
    repositories = {}
    timestamp = utc()
    rows = []
    tracks = {}
    for mod in master:
        if mod["asset"]:
            track = (mod["repository"], mod["tagPrefix"])
            tracks[track] = tracks.get(track, 0) + 1
    ordered = master
    if resume and only is None:
        first = next((index for index, mod in enumerate(master) if mod["repository"] >= resume), 0)
        ordered = master[first:] + master[:first]
    next_repo = None
    for mod in ordered:
        public_mod = {key: value for key, value in mod.items() if key not in
                      {"verifiedPackages", "verifiedIdentities", "unattestedObservations", "assetSelectors", "repositoryAliases", "excludedLegacyTags"}}
        repo = mod["repository"]
        old = by_id.get(mod["id"], {})
        if only is not None and repo not in only:
            if old:
                rows.append(old)
            continue
        if repo not in repositories and (client.stopped or client.requests >= client.budget):
            next_repo = next_repo or repo
            if old:
                rows.append(old)
            else:
                rows.append({**public_mod, "status": "scan_pending", "checkedAt": None, "channels": {}})
            continue
        if repo not in repositories:
            repositories[repo] = scan_repo(repo, client)
        scan = repositories[repo]
        expected_repository_id = mod.get("verifiedRepositoryId") or old.get("repositoryId")
        if scan and not scan[2] and old:
            rows.append(old)
            continue
        if not scan or not scan[2] or (expected_repository_id and expected_repository_id != scan[0]):
            rows.append({**public_mod, "repositoryId": old.get("repositoryId"), "status": "repository_unverified",
                         "checkedAt": old.get("checkedAt"), "channels": old.get("channels", {})})
            continue
        repo_id, releases, complete = scan
        channels, status = choose(mod, releases, complete, repo_id)
        if status == "matched" and not mod.get("verifiedPackages") and tracks.get((repo, mod["tagPrefix"]), 0) > 1:
            status = "shared_release_version_unverified"
            for candidate in channels.values():
                if candidate:
                    candidate["version"] = None
                    candidate["versionSource"] = "sharedReleaseTagOnly"
        versions = observed_versions(mod, releases) if complete else {}
        rows.append({**public_mod, "repositoryId": repo_id, "status": status, "checkedAt": timestamp,
                     "channels": channels, "installationStatus": installation_status(mod, channels, status),
                     **({"releaseTrigger": old["releaseTrigger"]} if old.get("releaseTrigger") else {}),
                     **({"observedGitHubVersions": versions} if versions else {})})
    rows.sort(key=lambda mod: (mod["repository"], mod["id"]))
    for row in rows:
        old = by_id.get(row["id"])
        if old and {k: v for k, v in row.items() if k != "checkedAt"} == {
                k: v for k, v in old.items() if k != "checkedAt"}:
            row["checkedAt"] = old.get("checkedAt")
    return {"schemaVersion": 1,
            "generatedAt": previous.get("generatedAt", timestamp) if rows == previous.get("mods") else timestamp,
            "mods": rows}, repositories, next_repo


def apply_release_event(previous, catalog, scans, repository, release_id, replay_id):
    scan = scans.get(repository)
    if not scan or not scan[2]:
        raise ValueError("Release event repository could not be verified")
    releases = [entry for entry in scan[1] if entry.get("id") == release_id and entry.get("draft") is False]
    if len(releases) != 1:
        raise ValueError("Release event does not identify a published release in this repository")
    release = releases[0]
    parsed = tag_parts(release["tag_name"])
    channel = "prerelease" if release.get("prerelease") or (parsed and not parsed[2][1]) else "stable"
    rows = [row for row in catalog["mods"] if row["repository"] == repository and row.get("repositoryId") == scan[0]]
    if not rows or any(row["status"] == "repository_unverified" for row in rows):
        raise ValueError("Release event repository no longer matches the catalog identity")
    previous_rows = {row["id"]: row for row in previous["mods"]}
    event = {"repository": repository, "releaseId": release_id, "channel": channel,
             "tag": release["tag_name"], "releasePublishedAt": release["published_at"],
             **({"replayId": replay_id} if replay_id else {})}
    receipt_key = f"replay-{channel}" if replay_id else channel
    matching = [row for row in rows if (row["channels"].get(channel) or {}).get("releaseId") == release_id]
    if not matching:
        if any(row["channels"].get(channel) for row in rows):
            return {**event, "duplicate": True, "superseded": True}
        raise ValueError("Published release has no verified catalog asset in its declared channel")
    if all((previous_rows.get(row["id"], {}).get("releaseTrigger") or {}).get(receipt_key) == event
           for row in matching):
        comparable = ("channels", "status", "installationStatus")
        if all(all(row.get(key) == previous_rows[row["id"]].get(key) for key in comparable)
               for row in matching):
            return {**event, "duplicate": True}
    for row in matching:
        row["releaseTrigger"] = {**row.get("releaseTrigger", {}), receipt_key: event}
    return {**event, "duplicate": False}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=Path, default=ROOT)
    parser.add_argument("--no-discovery", action="store_true")
    parser.add_argument("--only-repository", action="append")
    parser.add_argument("--release-event-id", type=int)
    parser.add_argument("--replay-id")
    parser.add_argument("--budget", type=int, default=860)
    parser.add_argument("--legacy", choices=("shadow", "publish"))
    parser.add_argument("--package-reader", type=Path)
    args = parser.parse_args()
    token = os.environ.get("GH_TOKEN")
    if not token:
        parser.error("GH_TOKEN must be provided in the process environment")
    end = args.workspace
    master_file = end / "mod-registry.json"
    out_file = end / "unified-catalog.json"
    work_cache = end / ".central-catalog-cache"
    cache_file = work_cache / "github-etags.json"
    cursor_file = work_cache / "scan-cursor.json"
    start = time.monotonic()
    try:
        cache = read(cache_file, {})
    except (OSError, ValueError):
        cache = {}
    restored_cache_entries = len(cache) if isinstance(cache, dict) else 0
    cursor = read(cursor_file, {})
    client = Client(cache if isinstance(cache, dict) else {}, token, args.budget, cursor.get("retryAt", 0))
    master = read(master_file, {"mods": []})["mods"]
    collection_doc = read(end / "catalog.json", {"mods": []})
    collection = collection_doc["mods"]
    scope = set(args.only_repository or [])
    if args.release_event_id is not None:
        if len(scope) != 1 or args.release_event_id <= 0:
            parser.error("A release event requires one repository and a positive release ID")
        owned_repositories = {mod["repository"] for mod in master if "collection" in mod["origins"]}
        if not scope <= owned_repositories:
            parser.error("Release event repository is not in the publisher collection")
    if args.replay_id and (args.release_event_id is None or not re.fullmatch(r"[a-zA-Z0-9-]{1,64}", args.replay_id)):
        parser.error("A replay requires a validated release event and replay ID")
    legacy_path = end / "extended-community.json"
    legacy_previous = read(legacy_path, {})
    state_path = end / "community-sync.json"
    state = read(state_path, {"schemaVersion": 1, "pendingRemoval": []})
    pending = state["pendingRemoval"]
    stats = {"pendingRemoval": len(pending)}
    discovery = None
    if not args.no_discovery and not scope and args.legacy == "publish":
        discovery, pending, removed, stats = community_sync.reconcile(
            legacy_previous.get("community", []), client.fetch(DISCOVERY), pending,
            community_mod, community_disambiguator, lambda row: protected_community_row(master, row))
    if not master and discovery is None:
        parser.error("The first run requires an upstream discovery snapshot")
    if not scope:
        master = sync_registry(master, collection, discovery, removed if discovery is not None else [])
    previous = read(out_file, {})
    community_rows = discovery if discovery is not None else legacy_previous.get("community", [])
    alias_unresolved = remember_catalog_aliases(master, community_rows) if not scope else []
    active = [mod for mod in master if not mod.get("communityInactive") or registry_protected(mod)]
    catalog, scanned, next_repo = publish(active, previous, client, scope or None, cursor.get("nextRepository"))
    if not scope:
        # Names can be confirmed locally from the accepted source and registry
        # even when a release response is deferred and its old payload is reused.
        aliases_by_id = {mod["id"]: mod["aliases"] for mod in active if mod.get("aliases")}
        catalog["mods"] = [{**row, "aliases": aliases_by_id[row["id"]]} if row["id"] in aliases_by_id else row
                           for row in catalog["mods"]]
    own_metadata = read(end / "modlist.json", {})
    own_rows = own_metadata.get("mods", []) if isinstance(own_metadata, dict) else []
    import refresh_extended
    policy = client.fetch(refresh_extended.POLICY) if discovery is not None else None
    effective_policy = policy if isinstance(policy, dict) and policy.get("currentVersion") else legacy_previous.get("policy", {})
    publisher_results = community_metadata.apply(
        catalog, community_rows, own_rows if isinstance(own_rows, list) else [], effective_policy.get("overrides")
    )
    compatibility_report = {"publisherRecords": len(publisher_results), "additionalRestRequests": 0}
    package_report = None
    import package_metadata
    metadata_cache = {}
    if args.package_reader:

        metadata_cache_file = work_cache / "package-metadata.json"
        try:
            metadata_cache = read(metadata_cache_file, {})
        except (OSError, ValueError):
            metadata_cache = {}
        package_report = package_metadata.enrich(
            catalog, previous, metadata_cache, args.package_reader.resolve(), scope or None
        )
    rename_inspections = reconcile_new_assets(catalog, active, scanned, metadata_cache, args.package_reader, previous)
    stable_fallbacks = resolve_inspected_channels(catalog, active, scanned, metadata_cache, args.package_reader, scope or None)
    standalone_predecessors = retain_standalone_predecessors(catalog, active, scanned, metadata_cache,
                                                            args.package_reader, previous, scope or None)
    scope_release_metadata(catalog, scope or None)
    if package_report is not None:
        package_report["assetChangeInspections"] = rename_inspections
        package_report["stableFallbacks"] = stable_fallbacks
        package_report["standalonePredecessors"] = standalone_predecessors
        write(metadata_cache_file, metadata_cache, limit=16 * 1024 * 1024)
    event = None
    if args.release_event_id is not None:
        event = apply_release_event(previous, catalog, scanned, next(iter(scope)),
                                    args.release_event_id, args.replay_id)
    registry_verified = sum(value is not None for value in scanned.values())
    legacy_report = None
    browse_collection = collection_doc
    if args.legacy and any(scanned.values()):
        import legacy_catalog_projection as projection

        def shared_releases(repo):
            # The legacy schemas still use upstream repository URLs. Reuse canonical
            # responses only when the requested URL identity actually matches.
            if scope and repo not in scope:
                return None
            if repo not in scanned and not client.stopped and client.requests < client.budget:
                scanned[repo] = scan_repo(repo, client)
            result = scanned.get(repo)
            return result[1] if result and result[2] else None

        owned, extended, owned_valid = projection.build(
            collection_doc, legacy_previous, discovery, policy, shared_releases
        )
        legacy_report = projection.audit(collection_doc, legacy_previous, owned, extended, owned_valid)
        community_metadata.project_collection(owned, publisher_results, catalog)
        browse_collection = owned
        report_dir = work_cache / "legacy-preview"
        write(report_dir / "catalog.json", owned)
        write(report_dir / "extended-community.json", extended, limit=2 * 1024 * 1024)
        if args.legacy == "publish" and not (event and event["duplicate"]):
            if not scope or owned != collection_doc:
                write(end / "catalog.json", owned)
            if not scope or extended != legacy_previous:
                write(legacy_path, extended, limit=2 * 1024 * 1024)
    if community_rows and effective_policy.get("currentVersion"):
        catalog["browse"] = {"community": community_rows, "policy": effective_policy,
                             "collection": browse_collection}
    write(cache_file, client.cache, limit=64 * 1024 * 1024)
    if args.only_repository is None:
        write(cursor_file, {"nextRepository": next_repo, "retryAt": client.retry_at})
    if not any(scanned.values()):
        raise RuntimeError("No GitHub repository could be verified. Existing catalog was retained.")
    if event and event["duplicate"]:
        catalog = previous
    if not catalog["mods"] or len({row["id"] for row in catalog["mods"]}) != len(catalog["mods"]):
        raise ValueError("Unified catalog is empty or contains duplicate identities")
    if not (event and event["duplicate"]):
        workflow = (ROOT / ".github/workflows/refresh-unified-catalog.yml").read_text(encoding="utf-8")
        record_catalog_sync(catalog, previous, dt.datetime.now(dt.timezone.utc), workflow, bool(scope))
    if not scope:
        write(master_file, {"schemaVersion": 1, "mods": master})
        if discovery is not None and (pending or state_path.exists()):
            write(state_path, {"schemaVersion": 1, "pendingRemoval": pending})
    size = write(out_file, catalog)
    counts = {}
    for row in catalog["mods"]:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    report = {"mods": len(master), "repositories": len({row["repository"] for row in master}),
              "scanned": len(scanned), "verifiedRepositories": sum(value is not None for value in scanned.values()),
              "verifiedRegistryRepositories": registry_verified,
              "discovery": "disabled" if args.no_discovery or scope else "available" if discovery is not None else "unavailable",
              "communitySync": stats, "activeMods": len(active), "developerCompatibility": compatibility_report,
              "catalogAliases": sum(len(row.get("aliases", [])) for row in catalog["mods"]),
              "unresolvedAliasSources": alias_unresolved,
              "packageMetadata": package_report,
              "requests": client.requests, "notModified": client.not_modified, "failures": client.failures,
              "deferred": client.deferred, "limit": client.limit, "firstUsed": client.first_used,
              "lastUsed": client.last_used, "remaining": client.remaining, "statuses": counts,
              "seconds": round(time.monotonic() - start, 2), "jsonBytes": size, "nextRepository": next_repo,
              "restoredCacheEntries": restored_cache_entries, "savedCacheEntries": len(client.cache),
              "conditionalRequests": client.conditionals, "etagResponses": client.etags_received,
              "unchangedEtagsOnFreshResponses": client.etags_unchanged, "legacyProjection": legacy_report, "releaseEvent": event, "scannedRepositories": sorted(scanned) if scope else None}
    write(work_cache / "last-run.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
