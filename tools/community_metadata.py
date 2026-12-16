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


def apply(catalog, community, own, overrides=None, collection_previews=()):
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
            if not isinstance(game, str) or not VERSION.fullmatch(game):
                continue
            if loader is not None and (not isinstance(loader, str) or
                                       (loader.strip() and not VERSION.fullmatch(loader))):
                continue
            override = (overrides or {}).get(identity)
            broken = isinstance(override, dict) and override.get("broken") is True
            working = status["working"] and not broken
            record = {"source": "publisher" if owned else "tldmods.net", "version": version,
                      "working": working, "game": game, "loader": loader,
                      "status": "Working" if working else "Not Working"}
            if owned and not broken:
                # The registry contains the publisher's explicit results.
                recorded_results = [row.get("compatibility") or {}, *row.get("compatibilityHistory", [])]
                for preview in collection_previews:
                    asset = release["asset"]
                    if (preview.get("id") == row["id"] and preview.get("tag") == release["tag"] and
                            preview.get("asset") == asset["name"] and str(preview.get("sha256", "")).lower() ==
                            str(asset.get("sha256") or "-").lower() and preview.get("testedVersion") == version):
                        status = preview.get("testedStatus")
                        recorded_results.append({"source": "publisher", "version": version, "status": status,
                                                 "working": None if status == "Not Tested" else status == "Working",
                                                 "game": preview.get("testedGame"), "loader": preview.get("testedLoader")})
                for recorded in recorded_results:
                    if (recorded.get("source") == "publisher" and
                            recorded.get("status") in {"Working", "Not Working", "Not Tested"} and
                            all(recorded.get(key) == record[key] for key in ("version", "game", "loader"))):
                        record = recorded
                        break
            release["compatibility"] = record
            if owned:
                compatibility[(row["repository"], name.casefold(), version)] = record
    return compatibility


def project_collection(doc, records, catalog=None):
    # Legacy Managers continue reading only the stable list.
    if catalog is not None:
        previews = []
        seen = {(row["repository"].removeprefix("https://github.com/").lower(), row["asset"].casefold())
                for row in doc["mods"]}
        for row in catalog["mods"]:
            channels = row.get("channels") or {}
            preview = channels.get("prerelease")
            if (row.get("metadataSource") != OWN_SOURCE or row.get("status") != "matched" or
                    channels.get("stable") or not isinstance(preview, dict)):
                continue
            asset = preview.get("asset") or {}
            tag, name, digest = preview.get("tag"), asset.get("name"), asset.get("sha256")
            if (not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", tag) or
                    not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,125}\.(dll|zip)", name, re.I) or
                    not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)):
                continue
            key = (row["repository"], name.casefold())
            if key in seen:
                continue
            seen.add(key)
            previews.append({"id": row["id"], "name": row["name"], "author": row["author"],
                             "repository": "https://github.com/" + row["repository"], "asset": name,
                             "tag": tag, "version": preview["version"], "sha256": digest,
                             "dependencies": row.get("dependencies", [])})
        if previews or "prereleaseMods" in doc:
            doc["prereleaseMods"] = previews
    for mod in doc["mods"] + doc.get("prereleaseMods", []):
        key = (mod["repository"].removeprefix("https://github.com/").lower(),
               mod["asset"].casefold(), mod["version"])
        record = records.get(key)
        if record:
            mod.update(testedVersion=record["version"], testedGame=record["game"],
                       testedStatus=record["status"])
            if record["loader"]:
                mod["testedLoader"] = record["loader"]
            else:
                mod.pop("testedLoader", None)
