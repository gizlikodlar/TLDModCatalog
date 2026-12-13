import importlib.util
from pathlib import Path

path = Path(__file__).with_name("refresh_extended.py")
spec = importlib.util.spec_from_file_location("refresh_extended", path)
refresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresh)
download = "https://github.com/publisher/project/releases/download/v1.0.0/Example.dll"
mod = {"Name": "Example", "Version": "1.0.0", "Download": download,
       "Author": "Original developer", "Status": {"working": False}, "Dependencies": ["Other"]}
asset = {"name": "Example.dll", "state": "uploaded", "browser_download_url": download,
         "digest": "sha256:" + "a" * 64, "size": 123}
release = {"tag_name": "v1.0.0", "assets": [asset], "draft": False, "prerelease": False}
policy = {"currentVersion": "2.61"}
new_mod = {"Name": "Discovered", "Download": "https://example.org/manual.zip"}
calls = []
snapshot = refresh.build([mod, mod, new_mod], policy, {}, lambda url: (calls.append(url), [release])[1])
assert len(calls) == 1
assert snapshot["community"] == [mod, mod, new_mod]
assert len(snapshot["releaseMetadata"]) == 1
key = next(iter(snapshot["releaseMetadata"]))
assert snapshot["releaseMetadata"][key]["sha256"] == "a" * 64
for response in (dict(release, prerelease=True), dict(release, draft=True),
                 dict(release, tag_name="v2.0.0"), dict(release, assets=[dict(asset, digest=None)])):
    result = refresh.build([mod], policy, snapshot["releaseMetadata"], lambda _: [response])
    assert result["community"] == [mod]
    assert all(e["sha256"] is None for e in result["releaseMetadata"].values())
new_url = download.replace("v1.0.0", "v1.1.0")
new_release = dict(release, tag_name="v1.1.0", assets=[dict(asset, browser_download_url=new_url)])
upgraded = refresh.build([mod], policy, {}, lambda _: [release, new_release])
assert upgraded["community"] == [mod]
assert upgraded["releaseMetadata"][key]["version"] == "1.1.0"
fallback = refresh.build([mod], policy, snapshot["releaseMetadata"], lambda _: None)
assert fallback["releaseMetadata"] == snapshot["releaseMetadata"]
try:
    refresh.build([], policy, {}, lambda _: [release])
except ValueError:
    pass
else:
    raise AssertionError("An invalid upstream response could replace the snapshot")
print("Extended catalog preservation, discovery, request deduplication, digest, version, channel and failure checks passed.")
