import argparse
import json
import re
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for field in ("repository", "version", "game", "loader", "status"):
        parser.add_argument(field)
    args = parser.parse_args()
    path = ROOT / "catalog.json"
    catalog = json.loads(path.read_text(encoding="utf-8"))
    update(catalog, **vars(args))
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
