"""Read the community mod-list shape for the publisher collection and source links."""
from urllib.parse import quote, urlsplit
import re

OWN_SOURCE = "https://raw.githubusercontent.com/gizlikodlar/TLDModCatalog/main/modlist.json"
VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){1,3}")


def index(rows, source=None):
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        location = source or row.get("Source")
        name = row.get("name") if source else row.get("Name")
        download = row.get("downloadURL") if source else row.get("Download")
        if not all(isinstance(value, str) and value for value in (location, name, download)):
            continue
        address = urlsplit(location)
        if address.scheme != "https" or address.netloc != "raw.githubusercontent.com" or address.query or address.fragment:
            continue
        result.setdefault(download.lower(), []).append((location, name, row))
    return result


def apply(catalog, community, own, overrides=None):
    public = index(community)
    publisher = index(own, OWN_SOURCE)
    compatibility = {}
    for row in catalog["mods"]:
        row.pop("metadataSource", None)
        row.pop("metadataName", None)
        sources = publisher if "collection" in row.get("origins", []) else public
        for release in row.get("channels", {}).values():
            if not isinstance(release, dict):
                continue
            name = (release.get("asset") or {}).get("name")
            if not name or name.casefold() != (row.get("asset") or "").casefold():
                continue
            url = "https://github.com/{}/releases/download/{}/{}".format(
                row["repository"], quote(release["tag"], safe=""), quote(name, safe=""))
            candidates = sources.get(url.lower(), ())
            if len(candidates) != 1:
                continue
            location, identity, entry = candidates[0]
            owned = sources is publisher
            version = entry.get("version" if owned else "Version")
            if version != release.get("version"):
                continue
            if row.get("metadataSource", location) != location or row.get("metadataName", identity) != identity:
                row.pop("metadataSource", None)
                row.pop("metadataName", None)
                break
            row["metadataSource"], row["metadataName"] = location, identity
            status = entry.get("status" if owned else "Status")
            tested = entry.get("testedon" if owned else "TestedOn")
            if not isinstance(status, dict) or not isinstance(tested, dict) or type(status.get("working")) is not bool:
                continue
            game = tested.get("tldversion" if owned else "tld")
            loader = tested.get("mlversion" if owned else "ml")
            if not all(isinstance(v, str) and VERSION.fullmatch(v) for v in (game, loader)):
                continue
            override = (overrides or {}).get(identity)
            broken = isinstance(override, dict) and override.get("broken") is True
            working = status["working"] and not broken
            record = {"source": "publisher" if owned else "tldmods.net", "version": version,
                      "working": working, "game": game, "loader": loader,
                      "status": "Working" if working else "Not Working"}
            release["compatibility"] = record
            if owned:
                compatibility[(row["repository"], name.casefold(), version)] = record
    return compatibility


def project_collection(doc, records):
    for mod in doc["mods"]:
        key = (mod["repository"].removeprefix("https://github.com/").lower(),
               mod["asset"].casefold(), mod["version"])
        record = records.get(key)
        if record:
            mod.update(testedVersion=record["version"], testedGame=record["game"],
                       testedLoader=record["loader"], testedStatus=record["status"])
