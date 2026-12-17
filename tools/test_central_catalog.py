import copy
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

import central_catalog as catalog
import package_metadata
from package_size_policy import ARCHIVE_BYTES, DLL_BYTES, supported_size


class PackageSizePolicyTests(unittest.TestCase):
    def test_dll_and_archive_limits_are_inclusive(self):
        self.assertTrue(supported_size("Mod.dll", DLL_BYTES))
        self.assertFalse(supported_size("Mod.dll", DLL_BYTES + 1))
        self.assertTrue(supported_size("Mod.7z", ARCHIVE_BYTES))
        self.assertFalse(supported_size("Mod.7z", ARCHIVE_BYTES + 1))

    def test_generic_single_dll_uses_current_limit(self):
        target = mod()
        item = release("v1.0.0", target["asset"])
        for size, blocked in ((128_483_840, False), (DLL_BYTES + 1, True)):
            item["assets"][0]["size"] = size
            channels, status = catalog.choose(target, [item], True)
            self.assertEqual("matched", status)
            self.assertEqual(blocked, bool(channels["stable"].get("installationBlockers")))

    def test_legacy_size_marker_preserves_other_blockers(self):
        release = {"asset": {"name": "Mod.dll", "size": DLL_BYTES}, "packageMembership": "manualOversizeDll"}
        self.assertEqual(catalog.apply_package_size_policy(release)["packageMembership"], "singleReleaseAsset")
        release["installationBlockers"] = ["Unsupported content"]
        self.assertEqual(catalog.apply_package_size_policy(release)["packageMembership"], "manualOversizeDll")

    def test_required_split_files_use_combined_limit(self):
        release = {"asset": {"name": "Mod.dll", "size": DLL_BYTES},
                   "otherAssets": [{"name": "Mod.modcomponent", "size": ARCHIVE_BYTES}],
                   "packageMembership": "publisherDeclaredMembers"}
        self.assertIn("installationBlockers", catalog.apply_package_size_policy(release))


class StandalonePredecessorTests(unittest.TestCase):
    def check_transition(self, other_assembly=False, conflicting_hash=False, shared_track=False):
        target = catalog.merge([], [mod()])[0]
        old = release("v1.0.0", target["asset"])
        old["assets"][0]["digest"] = "sha256:" + "a" * 64
        new = release("v1.1.0", target["asset"])
        new["id"] = 11
        new["assets"][0].update(id=101, digest="sha256:" + "b" * 64)
        new["published_at"] = "2026-12-15T12:00:00Z"
        snapshot, scans, _ = catalog.publish([target], {}, OfflineUpstream([new, old]))
        current = snapshot["mods"][0]["channels"]["stable"]
        self.assertEqual("1.1.0", current["version"])
        current["packageMetadata"] = {"assetSha256": "b" * 64, "assembly": "WeatherTweaks"}

        def inspect(plan, reader):
            previous = plan[3] == "a" * 64
            return {"assetSha256": "c" * 64 if previous and conflicting_hash else plan[3], "components": [],
                    "binaries": [{"declaresMod": True, "modName": target["name"],
                                  "modAuthor": "WeatherTweaks" if previous else target["author"],
                                  "assembly": "AnotherMod" if previous and other_assembly else "WeatherTweaks",
                                  "modVersion": "1.0.0" if previous else "1.1.0"}]}

        registry = [target, {**target, "id": "other"}] if shared_track else [target]
        with patch.object(package_metadata, "examine", side_effect=inspect):
            count = catalog.retain_standalone_predecessors(snapshot, registry, scans, {}, object(), None)
        return count, current

    def test_verified_same_asset_and_mod_can_record_an_older_author_string(self):
        count, current = self.check_transition()
        self.assertEqual(1, count)
        evidence, = current["verifiedPredecessors"]
        self.assertTrue(evidence["standaloneDll"])
        self.assertEqual(("v1.0.0", "a" * 64), (evidence["tag"], evidence["sha256"]))

    def test_other_assembly_wrong_hash_and_shared_track_are_refused(self):
        for case in ("other_assembly", "conflicting_hash", "shared_track"):
            with self.subTest(case=case):
                count, current = self.check_transition(**{case: True})
                self.assertEqual(0, count)
                self.assertNotIn("verifiedPredecessors", current)


class StableFallbackTests(unittest.TestCase):
    def resolve(self, previous_assembly="WeatherTweaks", previous_version="1.0.0", previous_digest="a" * 64):
        target = catalog.merge([], [mod(tag="v1.1.0", version="1.1.0")])[0]
        latest = release("v1.1.0", target["asset"])
        latest["id"] = 11
        latest["assets"][0].update(id=101, digest="sha256:" + "b" * 64)
        previous = release("v1.0.0", target["asset"])
        previous["published_at"] = "2026-12-13T12:00:00Z"
        result, scans, _ = catalog.publish([target], {}, OfflineUpstream([latest, previous]))

        def inspect(plan, reader):
            newest = plan[3] == "b" * 64
            return {"assetSha256": plan[3] if newest else previous_digest, "components": [], "binaries": [{
                "path": "WeatherTweaks.dll", "declaresMod": True, "modName": "Weather Tweaks",
                "modAuthor": "Test Publisher", "assembly": "WeatherTweaks" if newest else previous_assembly,
                "assemblyVersion": "1.1.0.0" if newest else "1.0.0.0",
                "modVersion": "1.2.0-alpha.1" if newest else previous_version,
                "references": [], "requirements": [], "unsupportedRequirement": False,
                "requiredMods": ["PreviewDependency" if newest else "StableDependency"],
            }]}

        cache = {}
        with patch.object(package_metadata, "examine", side_effect=inspect) as examine:
            package_metadata.enrich(result, {}, cache, None)
            stats = catalog.resolve_inspected_channels(result, [target], scans, cache, object())
        catalog.scope_release_metadata(result)
        return result["mods"][0]["channels"], stats, examine.call_count

    def test_fallback_uses_previous_verified_stable_and_its_own_dependencies(self):
        channels, stats, inspections = self.resolve()
        self.assertEqual({"verified": 1}, stats)
        self.assertEqual(2, inspections)
        self.assertEqual("1.0.0", channels["stable"]["version"])
        self.assertEqual("1.1.0", channels["stable"]["stableFallbackFor"])
        self.assertEqual(["StableDependency"], channels["stable"]["dependencies"])
        self.assertEqual("1.2.0-alpha.1", channels["prerelease"]["version"])
        self.assertIn("PreviewDependency", channels["prerelease"]["dependencies"])

    def test_fallback_requires_the_same_mod_a_stable_version_and_the_expected_hash(self):
        for arguments in ({"previous_assembly": "DifferentMod"}, {"previous_version": "1.0.0-beta"},
                          {"previous_version": "0.9.0"}, {"previous_digest": "c" * 64}):
            with self.subTest(arguments=arguments):
                channels, stats, _ = self.resolve(**arguments)
                self.assertIsNone(channels["stable"])
                self.assertNotIn("verified", stats)
                self.assertEqual("1.2.0-alpha.1", channels["prerelease"]["version"])


class OfflineUpstream:
    def __init__(self, releases, public=True, budget=100):
        self.releases = releases
        self.public = public
        self.requests = 0
        self.stopped = False
        self.budget = budget

    def fetch(self, url, github):
        if not github:
            raise AssertionError("The release scanner contacted an upstream discovery source.")
        self.requests += 1
        if "/releases?" in url:
            return self.releases
        return {"id": 100, "full_name": url.split("/repos/", 1)[1], "private": not self.public}


def mod(name="Weather Tweaks", asset="WeatherTweaks.dll", tag="v1.0.0", version="1.0.0"):
    return catalog.community_mod({"Name": name, "ModUrl": "https://github.com/test-owner/weather",
                                  "Download": f"https://github.com/test-owner/weather/releases/download/{tag}/{asset}",
                                  "Version": version, "Author": "Test Publisher", "Dependencies": ["ModSettings"],
                                  "Status": {"working": True}, "TestedOn": {"tld": "2.61", "ml": "0.7.2"}})


def release(tag, *names, draft=False, preview=False, repo="test-owner/weather"):
    return {"id": 10, "tag_name": tag, "draft": draft, "prerelease": preview,
            "published_at": "2026-12-14T12:00:00Z",
            "assets": [{"id": 100 + i, "name": name, "state": "uploaded", "size": 1024,
                        "digest": "sha256:" + "a" * 64,
                        "browser_download_url": f"https://github.com/{repo}/releases/download/{tag}/{name}"}
                       for i, name in enumerate(names)]}


class CentralCatalogTests(unittest.TestCase):
    def test_prerelease_metadata_cannot_replace_stable(self):
        target = mod()
        for preview in (
            release("v2.0.0-alpha.1", target["asset"]),
            release("v2.0.0", target["asset"], preview=True),
            {**release("v2.0.0", target["asset"]), "name": "2.0.0 Beta"},
        ):
            channels, _ = catalog.choose(target, [preview, release("v1.0.0", target["asset"])], True)
            self.assertEqual("v1.0.0", channels["stable"]["tag"])
            self.assertEqual(preview["tag_name"], channels["prerelease"]["tag"])
            preview_only, _ = catalog.choose(target, [preview], True)
            self.assertIsNone(preview_only["stable"])

    def test_unknown_file_change_does_not_assert_current(self):
        target = catalog.merge([], [mod(asset="WeatherTweaks.zip")])[0]
        old = release("v1.0.0", target["asset"])
        new = release("v2.0.0", "NewWeatherPackage.zip")
        new["published_at"] = "2026-12-15T12:00:00Z"
        generated, scans, _ = catalog.publish([target], {}, OfflineUpstream([new, old]))
        catalog.reconcile_new_assets(generated, [target], scans, {}, None)
        row = generated["mods"][0]
        self.assertEqual("v1.0.0", row["channels"]["stable"]["tag"])
        self.assertEqual("v2.0.0", row["unverifiedReleases"]["stable"]["tag"])

    def test_shared_track_never_uses_another_mod_asset_for_a_rename(self):
        first, second = catalog.merge([], [mod(), mod("Other Mod", "Other.dll")])
        new = release("v2.0.0", "Other.dll")
        old = release("v1.0.0", "WeatherTweaks.dll", "Other.dll")
        generated, scans, _ = catalog.publish([first, second], {}, OfflineUpstream([new, old]))
        catalog.reconcile_new_assets(generated, [first, second], scans, {}, None)
        self.assertTrue(all("unverifiedReleases" not in row for row in generated["mods"]))

    def test_release_dependencies_are_scoped_by_exact_tag_and_inspection(self):
        target = catalog.merge([], [mod(asset="WeatherTweaks.zip")])[0]
        target["dependencies"] = ["Legacy Dependency"]
        old = release("v1.0.0", "WeatherTweaks.zip")
        new = release("v2.0.0", "WeatherTweaks.zip", preview=True)
        generated, _, _ = catalog.publish([target], {}, OfflineUpstream([new, old]))
        channels = generated["mods"][0]["channels"]
        channels["prerelease"]["packageMetadata"] = {
            "requiredMods": ["New Dependency", "Optional Addon"],
            "optionalMods": ["Optional Addon"],
            "assemblyReferenceVersions": {"New Dependency": "3.0.0.0", "Optional Addon": "4.0.0.0"}
        }
        catalog.scope_release_metadata(generated)
        self.assertEqual(["Legacy Dependency"], channels["stable"]["dependencies"])
        self.assertEqual(["New Dependency"], channels["prerelease"]["dependencies"])
        self.assertEqual(["Optional Addon"], channels["prerelease"]["optionalDependencies"])
        self.assertEqual({"New Dependency": "3.0.0.0"}, channels["prerelease"]["requiredAssemblyVersions"])
        self.assertNotIn("requiredAssemblyVersions", channels["stable"])

    def test_game_variants_survive_repeated_publication(self):
        target = catalog.merge([], [mod()])[0]
        item = release("v1.0.0", target["asset"], "Legacy.zip")
        item["assets"][1]["digest"] = "sha256:" + "b" * 64
        target["verifiedPackages"] = [{
            "asset": target["asset"], "sha256": "a" * 64, "membershipTag": "v1.0.0",
            "version": "1.0.0", "versionSource": "melonInfo", "identity": {"name": target["name"]},
            "packageMembership": "singleReleaseAsset", "minimumGame": "2.60", "requiresDlc": True,
            "gameVariants": [{"name": "Legacy.zip", "sha256": "b" * 64, "version": "1.1.0-alpha.1",
                              "minimumGame": "2.55", "maximumGame": "2.55", "manualOnly": True}],
        }]
        first, _, _ = catalog.publish([target], {}, OfflineUpstream([item]))
        second, _, _ = catalog.publish([target], first, OfflineUpstream([item]))
        stable = second["mods"][0]["channels"]["stable"]
        self.assertEqual(first["mods"][0]["channels"], second["mods"][0]["channels"])
        self.assertEqual("singleReleaseAsset", stable["packageMembership"])
        self.assertEqual([], stable["otherAssets"])
        self.assertEqual("2.60", stable["minimumGame"])
        self.assertTrue(stable["requiresDlc"])
        self.assertTrue(stable["gameVariants"][0]["manualOnly"])
        self.assertEqual("b" * 64, stable["gameVariants"][0]["asset"]["expectedSha256"])

        changed_archive = copy.deepcopy(item)
        changed_archive["assets"][1]["digest"] = "sha256:" + "c" * 64
        added_member = release("v1.0.0", target["asset"], "Legacy.zip", "Unreviewed.modcomponent")
        added_member["assets"][1]["digest"] = "sha256:" + "b" * 64
        for invalid in (changed_archive, added_member):
            result, _, _ = catalog.publish([target], second, OfflineUpstream([invalid]))
            self.assertEqual("asset_changed_requires_verification", result["mods"][0]["status"])
            self.assertIsNone(result["mods"][0]["channels"]["stable"])

        target["verifiedPackages"][0]["gameVariants"][0]["maximumGame"] = "2.60"
        result, status = catalog.choose(target, [item], True, 100)
        self.assertEqual("asset_changed_requires_verification", status)
        self.assertIsNone(result["stable"])

    def test_aliases_are_retained_without_crossing_shared_repository_asset_tracks(self):
        one = {"Name": "FirstTechnical", "DisplayName": "First Mod", "Version": "1.0.0",
               "ModUrl": "https://github.com/test-owner/weather",
               "Download": "https://github.com/test-owner/weather/releases/download/v1.0.0/First.dll"}
        two = {**one, "Name": "SecondTechnical", "DisplayName": "Second Mod",
               "Download": one["Download"].replace("First.dll", "Second.dll")}
        ambiguous = {**one, "Name": "UnknownTechnical", "Download": "https://github.com/test-owner/weather/releases/latest"}
        master = catalog.merge([], [catalog.community_mod(one), catalog.community_mod(two)])
        ids = [row["id"] for row in master]
        unresolved = catalog.remember_catalog_aliases(master, [one, two, ambiguous])
        self.assertEqual(ids, [row["id"] for row in master])
        self.assertEqual({"First.dll": ["FirstTechnical"], "Second.dll": ["SecondTechnical"]},
                         {row["asset"]: row["aliases"] for row in master})
        self.assertEqual(["UnknownTechnical"], [row["name"] for row in unresolved])
        catalog.remember_catalog_aliases(master, [one, two])
        self.assertEqual(2, sum(len(row["aliases"]) for row in master))

    def test_catalog_sync_uses_workflow_schedule_and_rolls_over_midnight(self):
        workflow = (catalog.ROOT / ".github/workflows/refresh-unified-catalog.yml").read_text(encoding="utf-8")
        now = catalog.dt.datetime.fromisoformat("2026-12-15T23:37:00+00:00")
        self.assertEqual("2026-12-16T01:37:00+00:00", catalog.next_catalog_sync(now, workflow).isoformat())
        changed = "- cron: '11 4-20/4 * * *'"
        self.assertEqual("2026-12-16T04:11:00+00:00", catalog.next_catalog_sync(now, changed).isoformat())

    def test_targeted_publication_does_not_skip_an_overdue_scheduled_sync(self):
        now = catalog.dt.datetime.fromisoformat("2026-12-15T16:00:00+00:00")
        workflow = "- cron: '37 1-23/2 * * *'"
        previous = {"mods": [1], "sync": {"lastSuccessfulUpdate": "2026-12-15T13:40:00+00:00",
                                          "nextScheduledSync": "2026-12-15T15:37:00+00:00"}}
        unchanged = {"mods": [1]}
        catalog.record_catalog_sync(unchanged, previous, now, workflow, targeted=True)
        self.assertEqual(previous, unchanged)
        targeted = {"mods": [2]}
        catalog.record_catalog_sync(targeted, previous, now, workflow, targeted=True)
        self.assertEqual(previous["sync"]["nextScheduledSync"], targeted["sync"]["nextScheduledSync"])
        self.assertEqual(now.isoformat(), targeted["sync"]["lastSuccessfulUpdate"])
        catalog.record_catalog_sync(targeted, previous, now, workflow, targeted=False)
        self.assertEqual("2026-12-15T17:37:00+00:00", targeted["sync"]["nextScheduledSync"])

    def test_release_event_only_reads_target_and_tracks_prerelease_separately(self):
        owned = catalog.owned_mod({"name":"Weather", "repository":"https://github.com/test-owner/weather",
                                    "asset":"WeatherTweaks.dll","version":"1.0.0"})
        other = mod("Night", "Night.dll")
        other["repository"] = "test-owner/night"
        master = catalog.merge([], [owned, other])
        stable = release("v1.0.0", "WeatherTweaks.dll")
        preview = release("v1.1.0-beta", "WeatherTweaks.dll", preview=True)
        preview["id"] = 11
        previous = {"mods":[{**row,"channels":{}} for row in master]}
        server = OfflineUpstream([stable, preview])
        result, scanned, _ = catalog.publish(master, previous, server, {"test-owner/weather"})
        self.assertEqual({"test-owner/weather"}, set(scanned))
        self.assertEqual(2, server.requests)
        event = catalog.apply_release_event(previous, result, scanned, "test-owner/weather", 11, None)
        self.assertEqual("prerelease", event["channel"])
        staged = next(row for row in result["mods"] if row["repository"] == "test-owner/weather")
        self.assertEqual("1.0.0", staged["channels"]["stable"]["version"])
        repeated, scans, _ = catalog.publish(master, result, server, {"test-owner/weather"})
        self.assertTrue(catalog.apply_release_event(result, repeated, scans, "test-owner/weather", 11, None)["duplicate"])
        with self.assertRaises(ValueError):
            catalog.apply_release_event(result, repeated, scans, "test-owner/weather", 777, None)
    def test_verified_identity_is_scoped_to_release_asset_digest(self):
        target = mod(asset="WeatherPack.zip")
        target["verifiedIdentities"] = [{
            "tag": "v1.0.0", "asset": "WeatherPack.zip", "sha256": "a" * 64,
            "identity": {"name": "WinterWeather", "assembly": "WinterWeather", "author": "Test_Publisher"},
            "version": "1.0.0",
        }]
        same = release("v1.0.0", "WeatherPack.zip")
        candidate = catalog.choose(target, [same], True)[0]["stable"]
        self.assertEqual("WinterWeather", candidate["identity"]["name"])
        same["assets"][0]["digest"] = "sha256:" + "b" * 64
        self.assertNotIn("identity", catalog.choose(target, [same], True)[0]["stable"])
        newer = release("v1.1.0", "WeatherPack.zip")
        candidate = catalog.choose(target, [newer], True)[0]["stable"]
        self.assertEqual("1.1.0", candidate["version"])
        self.assertNotIn("identity", candidate)

    def test_catalog_checksum_requires_reviewed_release_asset_and_version(self):
        target = mod()
        item = release("Latest", target["asset"])
        raw = item["assets"][0]
        raw.update(digest=None, updated_at="2026-12-14T12:00:00Z")
        target["verifiedPackages"] = [{
            "asset": target["asset"], "sha256": "c" * 64, "version": "2.0.0",
            "versionSource": "melonInfo", "identity": {"name": target["name"]},
            "packageMembership": "singleReleaseAsset",
            "catalogPin": {"repositoryId": 100, "releaseId": 10, "assetId": 100,
                           "size": 1024, "updatedAt": raw["updated_at"]},
        }]
        channels, status = catalog.choose(target, [item], True, 100)
        self.assertEqual("matched", status)
        asset = channels["stable"]["asset"]
        self.assertIsNone(asset["sha256"])
        self.assertEqual({"catalogSha256": "c" * 64}, asset["hashes"])
        self.assertEqual("c" * 64, asset["expectedSha256"])
        raw["updated_at"] = "2026-12-14T13:00:00Z"
        self.assertIsNone(catalog.choose(target, [item], True, 100)[0]["stable"])
        raw["updated_at"] = "2026-12-14T12:00:00Z"
        self.assertIsNone(catalog.choose(target, [item], True, 999)[0]["stable"])
        raw["digest"] = "sha256:" + "d" * 64
        self.assertIsNone(catalog.choose(target, [item], True, 100)[0]["stable"])
        raw["digest"] = None
        target["origins"] = ["collection", "community"]
        self.assertIsNone(catalog.choose(target, [item], True, 100)[0]["stable"])

    def test_hash_sources_are_distinct_and_release_conflicts_stop_selection(self):
        item = release("v1.0.0", "WeatherTweaks.dll")
        asset = catalog.release_asset("test-owner/weather", "v1.0.0", item["assets"][0])
        proof = {"sha256": "a" * 64, "publisherSha256": "a" * 64}
        result = catalog.resolved_asset(asset, proof, 100, 10, True)
        self.assertEqual({"publisherSha256": "a" * 64, "githubAssetDigest": "a" * 64}, result["hashes"])
        proof["publisherSha256"] = "b" * 64
        self.assertIsNone(catalog.resolved_asset(asset, proof, 100, 10, True))

    def test_unsupported_member_keeps_catalog_package_manual(self):
        channels = {"stable": {"reviewedAsset": True, "packageMembership": "publisherDeclaredMembers",
                               "asset": {"expectedSha256": "a" * 64},
                               "installationBlockers": ["Unsupported content"]}}
        self.assertEqual("manual", catalog.installation_status({}, channels, "matched"))
    def test_official_bytes_without_digest_are_information_only(self):
        target = mod()
        target["unattestedObservations"] = [{
            "tag": "Latest", "asset": target["asset"], "assetId": 100, "size": 1024,
            "version": "2.0.0", "versionSource": "melonInfo", "declaredName": "Weather",
            "observedAt": 1797294685,
        }]
        item = release("Latest", target["asset"])
        item["assets"][0]["digest"] = None
        result, _, _ = catalog.publish([dict(target, id="test")], {}, OfflineUpstream([item]))
        output = result["mods"][0]
        self.assertEqual("2.0.0", output["observedGitHubVersions"]["stable"]["version"])
        self.assertIsNone(output["channels"]["stable"])
        item["assets"][0]["id"] += 1
        self.assertEqual({}, catalog.observed_versions(target, [item]))
    def test_verified_non_numeric_tag_keeps_independent_dll_version(self):
        target = mod()
        target["verifiedPackages"] = [{
            "asset": target["asset"], "sha256": "a" * 64, "version": "2.0.2",
            "versionSource": "melonInfo", "identity": {"name": target["name"]},
            "packageMembership": "singleReleaseAsset",
        }]
        chosen, status = catalog.choose(target, [release("Latest", target["asset"])], True)
        self.assertEqual("matched", status)
        self.assertIsNone(chosen["stable"]["releaseVersion"])
        self.assertEqual("2.0.2", chosen["stable"]["version"])

    def test_replaced_asset_does_not_reuse_evidence_or_fall_back_to_old_release(self):
        target = mod()
        target["verifiedPackages"] = [{
            "asset": target["asset"], "sha256": "a" * 64, "version": "1.0.0",
            "versionSource": "melonInfo", "identity": {"name": target["name"]},
            "packageMembership": "singleReleaseAsset",
        }]
        old = release("v1.0.0", target["asset"])
        new = release("v1.0.1", target["asset"])
        new["published_at"] = "2026-12-15T12:00:00Z"
        new["assets"][0]["digest"] = "sha256:" + "b" * 64
        chosen, status = catalog.choose(target, [old, new], True)
        self.assertEqual("asset_changed_requires_verification", status)
        self.assertIsNone(chosen["stable"])
        new["assets"][0]["digest"] = None
        self.assertIsNone(catalog.choose(target, [old, new], True)[0]["stable"])

    def test_reviewed_packages_rank_by_verified_version_within_channel(self):
        target = mod()
        target["tagPrefix"] = "weather/"
        versions = [("weather/2.1", "2.1.0", "a"), ("weather/1.9", "1.9.0", "b"),
                    ("weather/3.0-rc.1", "3.0.0-rc.1", "c")]
        releases = []
        target["verifiedPackages"] = []
        for index, (tag, version, digit) in enumerate(versions):
            item = release(tag, target["asset"])
            item["published_at"] = f"2026-12-{10 + index}T12:00:00Z"
            item["assets"][0]["digest"] = "sha256:" + digit * 64
            releases.append(item)
            target["verifiedPackages"].append({
                "asset": target["asset"], "membershipTag": tag, "sha256": digit * 64,
                "version": version, "versionSource": "melonInfo", "identity": {"name": target["name"]},
                "packageMembership": "singleReleaseAsset", "requiredAssembly": {"Toolbox": "2.1.0.0"},
            })
        unrelated = release("other/9.0", target["asset"])
        unrelated["published_at"] = "2026-12-16T12:00:00Z"
        releases.append(unrelated)
        for history in (releases, list(reversed(releases))):
            with self.subTest(history=history[0]["tag_name"]):
                chosen, status = catalog.choose(target, history, True)
                self.assertEqual("matched", status)
                self.assertEqual("weather/2.1", chosen["stable"]["tag"])
                self.assertEqual("weather/3.0-rc.1", chosen["prerelease"]["tag"])
                self.assertEqual({"Toolbox": "2.1.0.0"}, chosen["stable"]["requiredAssembly"])

    def test_unorderable_reviewed_packages_require_review(self):
        target = mod()
        target["verifiedPackages"] = [{
            "asset": target["asset"], "sha256": "a" * 64, "version": "unknown",
            "versionSource": "melonInfo", "identity": {"name": target["name"]},
            "packageMembership": "singleReleaseAsset",
        }]
        first = release("Latest", target["asset"])
        selected, status = catalog.choose(target, [first], True)
        self.assertEqual("asset_changed_requires_verification", status)
        self.assertIsNone(selected["stable"])
        target["verifiedPackages"][0]["version"] = "1.0.0"
        selected, status = catalog.choose(target, [first, release("Current", target["asset"])], True)
        self.assertEqual("asset_changed_requires_verification", status)
        self.assertIsNone(selected["stable"])

    def test_verified_members_and_prerelease_are_pinned(self):
        target = mod()
        target["verifiedPackages"] = [{
            "asset": target["asset"], "sha256": "a" * 64, "version": "1.2.0",
            "versionSource": "melonInfo", "identity": {"name": target["name"]},
            "packageMembership": "publisherDeclaredMembers", "membershipTag": "v1.2.0-beta",
            "members": [{"name": "DifferentName.modcomponent", "sha256": "a" * 64}],
        }]
        beta = release("v1.2.0-beta", target["asset"], "DifferentName.modcomponent")
        chosen, status = catalog.choose(target, [beta], True)
        self.assertEqual("matched", status)
        self.assertIsNone(chosen["stable"])
        self.assertEqual("DifferentName.modcomponent", chosen["prerelease"]["otherAssets"][0]["name"])
        beta["assets"][1]["digest"] = "sha256:" + "b" * 64
        self.assertIsNone(catalog.choose(target, [beta], True)[0]["prerelease"])

    def test_discovery_keeps_verified_identity_after_repository_rename(self):
        original = mod()
        master = catalog.merge([], [original])
        target = master[0]
        target["repositoryAliases"] = [target["repository"]]
        target["repository"] = "test-owner/new-weather"
        target["asset"] = "ConfirmedName.dll"
        target["verifiedPackages"] = [{"asset": "ConfirmedName.dll"}]
        target["compatibility"] = {"source": "publisher", "version": "2.0.0", "game": "2.61"}
        after = catalog.merge(master, [mod()])
        self.assertEqual(1, len(after))
        self.assertEqual("test-owner/new-weather", after[0]["repository"])
        self.assertEqual("ConfirmedName.dll", after[0]["asset"])
        self.assertEqual("2.0.0", after[0]["compatibility"]["version"])
    def test_updates_continue_after_discovery_disappears(self):
        master = catalog.merge([], [mod()])
        initial, _, _ = catalog.publish(master, {}, OfflineUpstream([release("v1.0.0", "WeatherTweaks.dll")]))
        survivor = catalog.merge(master, [])
        updated, _, _ = catalog.publish(survivor, initial, OfflineUpstream([release("v1.2.0", "WeatherTweaks.dll")]))
        old, new = initial["mods"][0], updated["mods"][0]
        self.assertEqual(old["id"], new["id"])
        self.assertEqual("1.0.0", new["compatibility"]["version"])
        self.assertEqual("1.2.0", new["channels"]["stable"]["version"])

    def test_publisher_history_survives_discovery_and_registry_id_is_retained(self):
        owned = catalog.owned_mod({"name": "Weather", "repository": "https://github.com/test-owner/weather",
                                    "asset": "WeatherTweaks.dll", "version": "1.2.0", "testedVersion": "1.2.0",
                                    "testedGame": "2.61", "testedLoader": "0.7.2", "testedStatus": "Not Tested",
                                    "compatibilityHistory": [{"version": "1.0.0", "game": "2.60", "status": "Working"}]})
        master = catalog.merge([], [owned])
        original_id = master[0]["id"]
        master = catalog.merge(master, [mod()])
        self.assertEqual(1, len(master))
        self.assertEqual(original_id, master[0]["id"])
        self.assertEqual("publisher", master[0]["compatibility"]["source"])
        self.assertEqual("Not Tested", master[0]["compatibility"]["status"])
        self.assertIn("1.0.0", [item["version"] for item in master[0]["compatibilityHistory"]])

    def test_shared_repository_queries_once_and_keeps_channels_separate(self):
        master = catalog.merge([], [mod(), mod("Night Tweaks", "NightTweaks.7z", "night/v1.0.0")])
        server = OfflineUpstream([
            release("v1.2.0", "WeatherTweaks.dll"),
            release("night/v2.0.0", "NightTweaks.7z"),
            release("night/v3.0.0-beta.1", "NightTweaks.7z", preview=True),
            release("night/v9.0.0", "NightTweaks.7z", draft=True),
        ])
        result, _, _ = catalog.publish(master, {}, server)
        rows = {row["name"]: row for row in result["mods"]}
        self.assertEqual(2, server.requests)
        self.assertEqual("1.2.0", rows["Weather Tweaks"]["channels"]["stable"]["version"])
        self.assertEqual("2.0.0", rows["Night Tweaks"]["channels"]["stable"]["version"])
        self.assertEqual("3.0.0-beta.1", rows["Night Tweaks"]["channels"]["prerelease"]["version"])

    def test_detects_conflicts_and_does_not_infer_package_members(self):
        target = mod()
        channels, status = catalog.choose(target, [release("v1.1.0", "WeatherTweaks.dll", "Optional.raw")], True)
        self.assertEqual("matched", status)
        self.assertEqual("requiresReview", channels["stable"]["packageMembership"])
        channels, status = catalog.choose(target, [release("v1.1.0", "WeatherTweaks.dll")] * 2, True)
        self.assertEqual("ambiguous_release", status)
        self.assertIsNone(channels["stable"])

    def test_only_a_dll_with_a_zip_and_known_checksum_files_gets_an_alternate_review(self):
        for siblings, review in ((("WeatherTweaks.zip", "SHA256SUMS.txt"), True),
                                 (("WeatherTweaks.zip", "Mod.ini"), False),
                                 (("WeatherTweaks.zip", "Extra.dll"), False),
                                 (("WeatherTweaks.zip", "Other.zip"), False)):
            with self.subTest(siblings=siblings):
                channels, _ = catalog.choose(mod(), [release("v1.1.0", "WeatherTweaks.dll", *siblings)], True)
                self.assertEqual(channels["stable"].get("alternateZipCandidate", False), review)
                self.assertEqual(channels["stable"]["packageMembership"], "requiresReview")

    def test_collection_publishes_the_current_source_result_for_the_exact_package(self):
        import community_metadata

        url = "https://github.com/test-owner/weather/releases/download/v1.0.0/WeatherTweaks.dll"
        tested = {"source": "publisher", "version": "1.0.0", "game": "2.61", "loader": "0.7.2",
                  "working": True, "status": "Working"}
        channel = {"tag": "v1.0.0", "version": "1.0.0", "asset": {"name": "WeatherTweaks.dll"}}
        snapshot = {"mods": [{"repository": "test-owner/weather", "origins": ["collection"],
                              "asset": "WeatherTweaks.dll", "channels": {"stable": channel},
                              "compatibility": tested}]}
        legacy = {"name": "WeatherTweaks", "version": "1.0.0", "downloadURL": url,
                  "status": {"working": False}, "testedon": {"tldversion": "2.61", "mlversion": "0.7.2"}}
        row = snapshot["mods"][0]
        for working, status in ((False, "Not Working"), (True, "Working"), (None, "Not Tested")):
            with self.subTest(status=status):
                legacy["status"]["working"] = working
                results = community_metadata.apply(snapshot, [], [legacy])
                record = channel["compatibility"]
                self.assertEqual(record["status"], status)
                self.assertIs(record["working"], working)
                self.assertEqual(row["compatibility"], record)
                self.assertEqual(results[("test-owner/weather", "weathertweaks.dll", "1.0.0")], record)
        legacy["status"]["working"] = True
        community_metadata.apply(snapshot, [], [legacy], {"WeatherTweaks": {"broken": True}})
        self.assertEqual(channel["compatibility"]["status"], "Not Working")
        legacy["downloadURL"] = url.replace("v1.0.0", "v1.1.0")
        self.assertEqual({}, community_metadata.apply(snapshot, [], [legacy]))
        self.assertNotIn("metadataSource", row)
        legacy["downloadURL"] = url
        self.assertEqual({}, community_metadata.apply(snapshot, [], [legacy, copy.deepcopy(legacy)]))

    def test_legacy_workflow_updates_only_the_exact_owned_publisher_source(self):
        from update_compatibility import update, update_publisher_source

        owner = "gizlikodlar"
        repo = "TestWeather"
        url = f"https://github.com/{owner}/{repo}"
        asset = "WeatherTweaks.dll"
        channel = {"tag": "v1.0.0", "version": "1.0.0", "asset": {"name": asset}}
        published = {"mods": [{"repository": f"{owner}/{repo.lower()}", "origins": ["collection"],
                               "asset": asset, "channels": {"stable": channel}}]}
        catalog_doc = {"mods": [{"repository": url, "asset": asset, "version": "1.0.0"}]}
        source = {"mods": [
            {"modURL": url, "downloadURL": f"{url}/releases/download/v1.0.0/{asset}", "name": "Weather",
             "version": "1.0.0", "status": {"working": True, "beta": False},
             "testedon": {"tldversion": "2.60", "mlversion": "0.7.1"}},
            {"modURL": url, "downloadURL": f"{url}/releases/download/v2.0.0-beta/{asset}",
             "name": "Weather Beta", "version": "2.0.0-beta", "status": {"working": False, "beta": True}},
        ]}
        preview = copy.deepcopy(source["mods"][1])
        previous = copy.deepcopy(source)
        historical = update(catalog_doc, repo, "0.9.0", "2.60", "0.7.1", "Not Working")
        update_publisher_source(source, published, repo, historical)
        self.assertEqual(previous, source)
        current = update(catalog_doc, repo, "1.0.0", "2.61", "0.7.2", "Not Tested")
        update_publisher_source(source, published, repo, current)
        self.assertEqual(source["mods"][0]["status"], {"working": None, "beta": False})
        self.assertEqual(source["mods"][0]["testedon"], {"tldversion": "2.61", "mlversion": "0.7.2"})
        self.assertEqual(source["mods"][1], preview)
        source["mods"].append(copy.deepcopy(source["mods"][0]))
        with self.assertRaisesRegex(ValueError, "Multiple publisher metadata"):
            update_publisher_source(source, published, repo, current)

    def test_shared_tag_does_not_claim_independent_dll_versions(self):
        master = catalog.merge([], [mod(), mod("Other Mod", "Other.dll")])
        snapshot, _, _ = catalog.publish(master, {},
                                         OfflineUpstream([release("v1.2.0", "WeatherTweaks.dll", "Other.dll")]))
        for row in snapshot["mods"]:
            self.assertEqual("shared_release_version_unverified", row["status"])
            self.assertEqual("1.2.0", row["channels"]["stable"]["releaseVersion"])
            self.assertIsNone(row["channels"]["stable"]["version"])

    def test_independent_mod_version_does_not_inherit_new_release_tag(self):
        target = mod(tag="v2.0.0", version="1.0.0")
        channels, status = catalog.choose(target, [release("v2.0.0", "WeatherTweaks.dll"),
                                                   release("v3.0.0", "WeatherTweaks.dll")], True)
        self.assertEqual("independent_version_requires_mapping", status)
        self.assertEqual("3.0.0", channels["stable"]["releaseVersion"])
        self.assertIsNone(channels["stable"]["version"])

    def test_bad_repository_keeps_only_old_verified_result(self):
        master = catalog.merge([], [mod()])
        initial, _, _ = catalog.publish(master, {}, OfflineUpstream([release("v1.0.0", "WeatherTweaks.dll")]))
        hidden = OfflineUpstream([release("v2.0.0", "WeatherTweaks.dll")], public=False)
        result, _, _ = catalog.publish(master, initial, hidden)
        self.assertEqual(1, hidden.requests)
        self.assertEqual("repository_unverified", result["mods"][0]["status"])
        self.assertEqual(initial["mods"][0]["checkedAt"], result["mods"][0]["checkedAt"])
        self.assertEqual(initial["mods"][0]["channels"], result["mods"][0]["channels"])

    def test_versioned_archive_and_wrong_download_origin(self):
        target = mod(asset="WeatherTweaks-1.0.0.rar")
        self.assertEqual("matched", catalog.choose(target, [release("v1.1.0", "WeatherTweaks-1.1.0.rar")], True)[1])
        self.assertEqual("no_matching_release", catalog.choose(target, [
            release("v1.1.0", "WeatherTweaks-1.1.0.rar", repo="other-owner/weather")], True)[1])

    def test_old_numbering_scheme_cannot_claim_a_newer_version(self):
        target = mod(tag="v1.2.3.1", version="1.2.3.1")
        stale = {**release("v1.21", "WeatherTweaks.dll"), "published_at": "2022-05-01T00:00:00Z"}
        current = {**release("v1.2.3.1", "WeatherTweaks.dll"), "published_at": "2026-05-01T00:00:00Z"}
        channels, status = catalog.choose(target, [stale, current], True)
        self.assertEqual("version_order_conflict", status)
        self.assertEqual("v1.2.3.1", channels["stable"]["tag"])
        self.assertIsNone(channels["stable"]["version"])

    def test_quota_stop_leaves_a_cursor_and_last_valid_data(self):
        master = catalog.merge([], [mod(), {**mod(), "repository": "zz/pending"}])
        result, scanned, cursor = catalog.publish(master, {}, OfflineUpstream([], budget=2))
        self.assertEqual({"test-owner/weather"}, set(scanned))
        self.assertEqual("zz/pending", cursor)
        self.assertEqual("scan_pending", result["mods"][1]["status"])

    def test_etag_reuses_validated_response_and_rate_limit_stops_queue(self):
        url = "https://api.github.com/repos/test-owner/weather"
        expected = {"id": 100, "full_name": "test-owner/weather", "private": False}
        client = catalog.Client({url: {"etag": '"checkpoint"', "value": expected}}, "fixture")

        class ResponseSequence:
            def open(self, request, timeout):
                self_outer.assertEqual('"checkpoint"', request.get_header("If-none-match"))
                if client.requests == 1:
                    raise HTTPError(url, 304, "", {"X-RateLimit-Remaining": "100"}, None)
                raise HTTPError(url, 429, "", {"X-RateLimit-Remaining": "0"}, None)

        self_outer = self
        client.opener = ResponseSequence()
        self.assertEqual(expected, client.fetch(url, github=True))
        self.assertEqual(1, client.not_modified)
        self.assertIsNone(client.fetch(url, github=True))
        self.assertIsNone(client.fetch(url, github=True))
        self.assertEqual(2, client.requests)
        self.assertEqual(1, client.deferred)

    def test_release_cache_missing_title_is_refreshed_before_channel_selection(self):
        url = "https://api.github.com/repos/test-owner/weather/releases"
        cached_release = release("v2.0.0", "WeatherTweaks.dll")
        client = catalog.Client({url: {"etag": '"old"', "value": [cached_release]}}, "fixture")

        class Reply:
            def open(self, request, timeout):
                self_outer.assertIsNone(request.get_header("If-none-match"))
                raise HTTPError(url, 404, "", {}, None)

        self_outer = self
        client.opener = Reply()
        self.assertIsNone(client.fetch(url, github=True))
        self.assertEqual(0, client.conditionals)


if __name__ == "__main__":
    unittest.main()
