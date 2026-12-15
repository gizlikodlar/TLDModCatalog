import copy
import unittest

import legacy_catalog_projection as projection
import refresh_extended as legacy


class LegacyProjectionTests(unittest.TestCase):
    def test_preserves_legacy_feeds_with_shared_release_metadata_offline(self):
        repo = "test-owner/weather"
        url = f"https://github.com/{repo}"
        collection = {"mods":[{"name":"Weather", "version":"1.0.0", "asset":"Weather.dll",
                              "repository":url, "compatibilityHistory":[{"version":"1.0.0","status":"Working"}]}]}
        community = [{"Name":"Weather", "Version":"1.0.0", "ModUrl":url,
                      "Download":url+"/releases/download/v1.0.0/Weather.dll"}]
        previous = {"community":community, "policy":{"currentVersion":"2.61"}}
        release = {"tag_name":"v1.1.0","published_at":"2026-12-14T18:00:00Z","draft":False,"prerelease":False,
                   "assets":[{"name":"Weather.dll","state":"uploaded","size":1024,"digest":"sha256:"+"a"*64,
                              "browser_download_url":url+"/releases/download/v1.1.0/Weather.dll"}]}
        owned, extended, valid = projection.build(collection, previous, None, None, lambda repo: [release])
        self.assertEqual(1, valid)
        self.assertEqual("1.1.0", owned["mods"][0]["version"])
        self.assertEqual(collection["mods"][0]["compatibilityHistory"], owned["mods"][0]["compatibilityHistory"])
        self.assertEqual(extended, legacy.build(community, previous["policy"], {}, lambda _: [release]))
        self.assertEqual("1.0.0", collection["mods"][0]["version"])

    def test_partial_release_failure_retains_legacy_snapshot(self):
        previous = {"schemaVersion":1,"community":[{"Name":"Weather","Version":"1.0.0",
                    "ModUrl":"https://github.com/test-owner/weather",
                    "Download":"https://github.com/test-owner/weather/releases/download/v1.0.0/Weather.dll"}],
                    "policy":{"currentVersion":"2.61","overrides":{}},
                    "releaseMetadata":{},"repositories":{"test-owner/weather":{"tag":"v1.0.0","published":"last good"}}}
        before = copy.deepcopy(previous)
        _, extended, _ = projection.build({"mods":[]}, previous, None, None, lambda _: None)
        self.assertEqual(before, extended)
        self.assertEqual(before, previous)
