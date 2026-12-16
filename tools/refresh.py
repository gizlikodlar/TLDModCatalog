import json
import os
import re
from pathlib import Path
from urllib.request import Request, urlopen
from package_size_policy import supported_size
from release_channels import is_preview

ROOT = Path(__file__).resolve().parents[1]
STABLE = re.compile(r"v?((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))$")


def refresh(catalog, releases):
    for mod in catalog["mods"]:
        repository = re.fullmatch(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)", mod["repository"])
        if not repository:
            raise ValueError("Invalid publisher repository")
        candidates = []
        for release in releases(repository[1]):
            version = STABLE.fullmatch(release["tag_name"])
            if not version or release["draft"] or is_preview(release, mod["asset"]):
                continue
            assets = [asset for asset in release["assets"] if asset["name"] == mod["asset"]
                      and asset["state"] == "uploaded" and supported_size(asset["name"], asset["size"])
                      and re.fullmatch(r"sha256:[0-9a-fA-F]{64}", asset.get("digest") or "")]
            if len(assets) == 1:
                candidates.append(version[1])
        if not candidates:
            raise ValueError(f"No verified stable release for {mod['name']}")
        ordered = lambda value: tuple(map(int, value.split(".")))
        newest = max(candidates, key=ordered)
        if ordered(newest) > ordered(mod["version"]):
            mod["version"] = newest


def github_releases(repository):
    request = Request(f"https://api.github.com/repos/{repository}/releases?per_page=25",
                      headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}",
                               "Accept": "application/vnd.github+json",
                               "User-Agent": "TLDModCatalog"})
    with urlopen(request, timeout=20) as response:
        return json.load(response)


if __name__ == "__main__":
    path = ROOT / "catalog.json"
    catalog = json.loads(path.read_text(encoding="utf-8"))
    original = json.dumps(catalog, sort_keys=True)
    refresh(catalog, github_releases)
    if json.dumps(catalog, sort_keys=True) != original:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
