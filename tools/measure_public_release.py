"""Measure when public raw/main first exposes this release-event receipt."""
import datetime as dt
import json
import os
import sys
import time
from urllib.request import urlopen

repository = os.environ["TARGET_REPOSITORY"]
release = int(os.environ["RELEASE_ID"])
channel = os.environ["RELEASE_CHANNEL"]
replay = os.environ.get("REPLAY_ID") or None
published = dt.datetime.fromisoformat(os.environ["RELEASE_PUBLISHED_AT"].replace("Z", "+00:00"))
receipt_key = f"replay-{channel}" if replay else channel
started = time.monotonic()
url = "https://raw.githubusercontent.com/gizlikodlar/TLDModCatalog/main/unified-catalog.json"
while time.monotonic() - started < 430:
    try:
        with urlopen(url, timeout=8) as response:
            payload = json.load(response)
        for row in payload["mods"]:
            if row["repository"] != repository:
                continue
            receipt = row.get("releaseTrigger", {}).get(receipt_key, {})
            published_release = (row["channels"].get(channel) or {}).get("releaseId")
            if receipt.get("releaseId") == release and receipt.get("replayId") == replay and published_release == release:
                now = dt.datetime.now(dt.timezone.utc)
                print(json.dumps({"repository": repository, "releaseId": release, "replayId": replay,
                                  "visibleAt": now.isoformat(),
                                  "secondsAfterPublication": None if replay else (now - published).total_seconds(),
                                  "pollSeconds": round(time.monotonic() - started, 2)}))
                sys.exit(0)
    except (OSError, ValueError, KeyError):
        pass
    time.sleep(5)
sys.exit("Timed out waiting for the public raw main catalog to report this release")
