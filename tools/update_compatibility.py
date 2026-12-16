import argparse
import json
import re
from community_metadata import OWN_SOURCE, index, release_download
from refresh import ROOT, STABLE


def update(catalog, repository, version, game, loader, status):
    if not re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}(?:\.[0-9]{1,5})?", game):
        raise ValueError("Invalid TLD version")
    if not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2,3}", loader):
        raise ValueError("Invalid MelonLoader version")
    match = STABLE.fullmatch(version)
    if not match or status not in ("Working", "Not Working", "Not Tested"):
        raise ValueError("A stable mod version and valid compatibility status are required")
    version = match[1]
    mods = [mod for mod in catalog["mods"]
            if mod["repository"] == "https://github.com/gizlikodlar/" + repository]
    if len(mods) != 1:
        raise ValueError("Expected one publisher-owned catalog entry")
    mod = mods[0]
    history = mod.setdefault("compatibilityHistory", [])
    if not history and mod.get("testedVersion") and mod.get("testedGame"):
        history.append(dict(version=mod["testedVersion"], game=mod["testedGame"],
                            loader=mod.get("testedLoader", ""), status=mod.get("testedStatus", "Working")))
    result = dict(version=version, game=game, loader=loader, status=status)
    history[:] = [row for row in history if (row["version"], row["game"], row["loader"]) != (version, game, loader)]
    history.append(result)
    if version == mod["version"]:
        mod.update(testedVersion=version, testedGame=game, testedLoader=loader, testedStatus=status)
    return result


def update_publisher_source(source, published, repository, result):
    owner_repo = ("gizlikodlar/" + repository).casefold()
    matches = []
    by_download = index(source["mods"], OWN_SOURCE)
    for mod in published["mods"]:
        release = mod.get("channels", {}).get("stable")
        if (mod["repository"].casefold() != owner_repo or "collection" not in mod.get("origins", []) or
                not release or release.get("version") != result["version"]):
            continue
        asset = release["asset"]["name"]
        if asset.casefold() != mod["asset"].casefold():
            continue
        download = release_download(mod["repository"], release["tag"], asset)
        matches.extend(row for _, _, row in by_download.get(download.casefold(), [])
                       if row.get("version") == result["version"] and
                       (row.get("modURL") or "").rstrip("/").casefold() == "https://github.com/" + owner_repo)
    if len(matches) > 1:
        raise ValueError("Multiple publisher metadata entries match the tested release")
    if matches:
        row = matches[0]
        row.setdefault("status", {})["working"] = {"Working": True, "Not Working": False,
                                                    "Not Tested": None}[result["status"]]
        row.setdefault("testedon", {}).update(tldversion=result["game"], mlversion=result["loader"])


def save(path, document):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for field in ("repository", "version", "game", "loader", "status"):
        parser.add_argument(field)
    args = parser.parse_args()
    path = ROOT / "catalog.json"
    catalog = json.loads(path.read_text(encoding="utf-8"))
    result = update(catalog, **vars(args))
    source_path = ROOT / "modlist.json"
    source = json.loads(source_path.read_text(encoding="utf-8"))
    published = json.loads((ROOT / "unified-catalog.json").read_text(encoding="utf-8"))
    original = json.dumps(source)
    update_publisher_source(source, published, args.repository, result)
    if json.dumps(source) != original:
        save(source_path, source)
    save(path, catalog)
