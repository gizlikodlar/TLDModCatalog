import copy
import unittest

import central_catalog as catalog
import community_sync as community
from test_central_catalog import OfflineUpstream, release


def row(name, repository=None, version="1.0.0"):
    repo = repository or name.lower()
    url = "https://github.com/qa-owner/" + repo
    return {"Name": name, "DisplayName": name, "Author": "QA", "Version": version,
            "ModUrl": url, "Download": f"{url}/releases/download/v{version}/{name}.dll",
            "Dependencies": [], "Status": {}, "TestedOn": {}}


class CommunitySyncTests(unittest.TestCase):
    def setUp(self):
        self.old = [row(f"Mod{i:02d}") for i in range(25)]

    def sync(self, old, new, pending=()):
        return community.reconcile(old, new, list(pending), catalog.community_mod, catalog.community_disambiguator)

    def test_discover_and_update_metadata_with_a_stable_registry_id(self):
        old = self.old[0]
        new = row(old["Name"], version="1.1.0")
        new.update(DisplayName="Longer title", Author="Updated publisher", Dependencies=["Runtime"])
        accepted, pending, removed, stats = self.sync(self.old, [new, *self.old[1:], row("NewMod")])
        master = catalog.sync_registry([], [], self.old, [])
        previous_id = next(item["id"] for item in master if item["name"] == old["Name"])
        merged = catalog.sync_registry(master, [], accepted, removed)
        changed = next(item for item in merged if item["id"] == previous_id)
        self.assertEqual(("Longer title", "Updated publisher", ["Runtime"]),
                         (changed["name"], changed["author"], changed["dependencies"]))
        self.assertEqual((1, 1, [], []), (stats["added"], stats["updated"], pending, removed))
        self.assertEqual(26, len(merged))

    def test_two_successes_with_outage_between_retire_but_reappearance_restores(self):
        only = self.old[1:]
        accepted, pending, removed, _ = self.sync(self.old, only)
        self.assertEqual([self.old[0]["Name"].lower()], pending)
        self.assertEqual([], removed)
        self.assertEqual(25, len(accepted))
        rejected, same, _, _ = self.sync(accepted, None, pending)
        self.assertIsNone(rejected)
        self.assertEqual(pending, same)
        accepted, pending, removed, _ = self.sync(accepted, only, same)
        self.assertEqual([self.old[0]], removed)
        master = catalog.sync_registry([], [], self.old, [])
        target = next(item for item in master if item["name"] == "Mod00")
        target["verifiedIdentities"] = [{"identity": {"name": "Curated alias"}}]
        catalog.sync_registry(master, [], accepted, removed)
        self.assertTrue(target["communityInactive"])
        self.assertEqual("Curated alias", target["verifiedIdentities"][0]["identity"]["name"])
        catalog.sync_registry(master, [], self.old, [])
        self.assertNotIn("communityInactive", target)

    def test_malformed_empty_and_bulk_even_with_replacements_are_rejected(self):
        truncated = dict(self.old[0])
        del truncated["Dependencies"]
        duplicate = [*self.old, {**self.old[0], "Author": "Conflicting metadata"}]
        replacements = [row("Replacement1"), row("Replacement2"), *self.old[2:]]
        for sample in (None, [], [truncated, *self.old[1:]], duplicate, replacements):
            with self.subTest(sample=sample is not None):
                accepted, same, removed, _ = self.sync(self.old, sample, ["mod00"])
                self.assertIsNone(accepted)
                self.assertEqual(["mod00"], same)
                self.assertEqual([], removed)

    def test_same_name_different_repositories_and_exact_duplicates(self):
        original = self.old[0]
        sibling = row(original["Name"], "another-repository")
        accepted, pending, removed, stats = self.sync(self.old, [*self.old, original, sibling])
        self.assertEqual(26, len(accepted))
        self.assertEqual(1, stats["duplicateRowsCollapsed"])
        self.assertEqual(1, stats["repeatedNames"])
        self.assertEqual(([], []), (pending, removed))
        accepted, pending, removed, _ = self.sync(accepted, self.old)
        self.assertEqual(26, len(accepted))
        self.assertEqual(1, len(pending))
        accepted, pending, removed, _ = self.sync(accepted, self.old, pending)
        self.assertEqual([sibling], removed)
        self.assertEqual(25, len(accepted))

    def test_custom_and_repository_siblings_are_independent(self):
        records = [row("First", "shared"), row("Second", "shared"), row("Custom")]
        master = catalog.sync_registry([], [], records, [])
        custom = next(item for item in master if item["name"] == "Custom")
        custom["origins"].append("custom")
        first = next(item for item in master if item["name"] == "First")
        first["assetSelectors"] = ["First.dll"]
        original = copy.deepcopy(master)
        catalog.sync_registry(master, [], records[1:2], [records[0], records[2]])
        self.assertTrue(first["communityInactive"])
        self.assertEqual(original[-1]["repository"], master[-1]["repository"])
        self.assertNotIn("communityInactive", custom)
        self.assertNotIn("communityInactive", next(item for item in master if item["name"] == "Second"))
        self.assertEqual(["First.dll"], first["assetSelectors"])

    def test_protection_uses_canonical_owner_or_explicit_registry_flag(self):
        owner = row("Owned")
        owner.update(ModUrl="https://github.com/GiZlIkOdLaR/owned",
                     Download="https://github.com/GiZlIkOdLaR/owned/releases/download/v1.0.0/Owned.dll",
                     Author="Different display name")
        impersonator = row("Impersonator")
        impersonator.update(Author="gizlikodlar", protected=True)
        third_party = row("ThirdParty")
        old = [*self.old, owner, impersonator, third_party]
        master = catalog.sync_registry([], [], old, [])
        owned = next(item for item in master if item["name"] == "Owned")
        owned.update(protected=False, communityInactive=True)
        explicit = next(item for item in master if item["name"] == "ThirdParty")
        explicit.update(protected=True, communityInactive=True, assetSelectors=["ThirdParty.dll"],
                        repositoryAliases=["previous-owner/thirdparty"])
        fake = next(item for item in master if item["name"] == "Impersonator")
        self.assertTrue(catalog.registry_protected(owned))
        self.assertTrue(catalog.registry_protected(explicit))
        self.assertFalse(catalog.registry_protected(fake))

        def protected(raw):
            return catalog.protected_community_row(master, raw)

        source = [*self.old, owner, third_party]
        accepted, pending, removed, _ = community.reconcile(
            old, source, [], catalog.community_mod, catalog.community_disambiguator, protected)
        accepted, pending, removed, _ = community.reconcile(
            accepted, source, pending, catalog.community_mod, catalog.community_disambiguator, protected)
        self.assertEqual([impersonator], removed)
        catalog.sync_registry(master, [], accepted, removed)
        self.assertNotIn("communityInactive", owned)
        self.assertNotIn("communityInactive", explicit)
        self.assertTrue(fake["communityInactive"])
        self.assertEqual(["ThirdParty.dll"], explicit["assetSelectors"])
        self.assertEqual(["previous-owner/thirdparty"], explicit["repositoryAliases"])

        # An unlisted protected entry still participates in both release channels.
        new = release("v1.1.0", "Owned.dll", repo="gizlikodlar/owned")
        beta = release("v1.2.0-beta", "Owned.dll", preview=True, repo="gizlikodlar/owned")
        result, _, _ = catalog.publish([owned], {}, OfflineUpstream([new, beta]))
        channels = result["mods"][0]["channels"]
        self.assertEqual("1.1.0", channels["stable"]["version"])
        self.assertEqual("1.2.0-beta", channels["prerelease"]["version"])

    def test_legacy_keeps_protected_rows_missing_from_upstream(self):
        rows = [*self.old, row("Protected")]
        master = catalog.sync_registry([], [], rows, [])
        target = next(entry for entry in master if entry["name"] == "Protected")
        target["protected"] = True
        accepted, pending, removed, report = community.reconcile(
            rows, self.old, ["protected"], catalog.community_mod, catalog.community_disambiguator,
            lambda raw: catalog.protected_community_row(master, raw))
        self.assertEqual(26, len(accepted))
        self.assertEqual(([], [], 1), (pending, removed, report["retainedProtected"]))

    def test_unchanged_scan_does_not_bump_public_timestamps(self):
        master = catalog.sync_registry([], [], [row("Example")], [])
        client = OfflineUpstream([release("v1.0.0", "Example.dll", repo="qa-owner/example")])
        before, _, _ = catalog.publish(master, {}, client)
        before["generatedAt"] = before["mods"][0]["checkedAt"] = "2026-01-01T00:00:00Z"
        after, _, _ = catalog.publish(master, before, client)
        self.assertEqual(before, after)

    def test_sibling_release_event_survives_scheduled_snapshot(self):
        owner = {"name": "Example", "repository": "https://github.com/qa-owner/example",
                 "asset": "Example.dll", "version": "1.0.0"}
        master = catalog.sync_registry([], [owner], self.old, [])
        stable = release("v1.0.0", "Example.dll", repo="qa-owner/example")
        newer = release("v1.1.0", "Example.dll", repo="qa-owner/example")
        newer.update(id=11, published_at="2026-12-15T12:00:00Z")
        old, _, _ = catalog.publish(master, {}, OfflineUpstream([stable]))
        targeted, scans, _ = catalog.publish(master, old, OfflineUpstream([newer]), {"qa-owner/example"})
        event = catalog.apply_release_event(old, targeted, scans, "qa-owner/example", 11, "qa")
        self.assertFalse(event["duplicate"])
        scheduled, _, _ = catalog.publish(master, targeted, OfflineUpstream([newer]))
        event_row = next(item for item in scheduled["mods"] if item["name"] == "Example")
        self.assertEqual(11, event_row["releaseTrigger"]["replay-stable"]["releaseId"])
        self.assertEqual(len(old["mods"]), len(scheduled["mods"]))


if __name__ == "__main__":
    unittest.main()
