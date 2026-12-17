import copy
import hashlib
import io
from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile

import package_metadata as metadata


class PackageMetadataTests(unittest.TestCase):
    @staticmethod
    def snapshot(digest):
        release = {"tag": "v2", "asset": {"name": "Mod.zip", "size": 32, "sha256": digest,
                    "url": "https://github.com/owner/mod/releases/download/v2/Mod.zip"},
                   "compatibility": {"game": "2.61", "loader": "0.7.2", "status": "Working"}}
        return {"mods": [{"id": "identity", "repository": "owner/mod", "name": "Mod",
                          "channels": {"stable": release}}]}

    @staticmethod
    def inspect_result(reference="0.7.3.0", path="Mod/Mod.dll"):
        return {"assembly": "Mod", "modName": "Mod", "declaresMod": True, "path": path,
                "assemblyVersion": "2.0.0.0",
                "references": [reference], "requirements": [{"kind": "minimum", "version": "0.7.2"}],
                "unsupportedRequirement": False}

    def test_exact_asset_reuse_without_overwriting_test_result(self):
        digest = "a" * 64
        catalog, cache = self.snapshot(digest), {}
        with patch.object(metadata, "examine", return_value={"assetSha256": digest,
                          "binaries": [self.inspect_result()]}) as reader:
            metadata.enrich(catalog, {}, cache, Path("unused"))
            metadata.enrich(catalog, copy.deepcopy(catalog), cache, Path("unused"))
        self.assertEqual(reader.call_count, 1)
        release = catalog["mods"][0]["channels"]["stable"]
        self.assertEqual(release["packageMetadata"]["assemblyReference"], "0.7.3.0")
        self.assertEqual(release["packageMetadata"]["assemblyVersion"], "2.0.0.0")
        self.assertEqual(release["compatibility"]["loader"], "0.7.2")

    def test_changed_asset_does_not_reuse_previous_metadata_if_download_fails(self):
        digest = "a" * 64
        old = self.snapshot(digest)
        with patch.object(metadata, "examine", return_value={"assetSha256": digest,
                          "binaries": [self.inspect_result()]}):
            metadata.enrich(old, {}, {}, Path("unused"))
        new = self.snapshot("b" * 64)
        with patch.object(metadata, "examine", side_effect=metadata.Rejected("download_failed")):
            metadata.enrich(new, old, {}, Path("unused"))
        self.assertNotIn("packageMetadata", new["mods"][0]["channels"]["stable"])

    def test_component_members_are_backfilled_from_verified_cache(self):
        digest = "a" * 64
        old, cache = self.snapshot(digest), {}
        inspected = {"assetSha256": digest, "binaries": [self.inspect_result()],
                     "members": ["Mod/Content.modcomponent", "Mod/Rarity.json"]}
        with patch.object(metadata, "examine", return_value=inspected) as reader:
            metadata.enrich(old, {}, cache, Path("unused"))
            old_release = old["mods"][0]["channels"]["stable"]
            del old_release["packageMetadata"]["componentMembers"]
            updated = self.snapshot(digest)
            metadata.enrich(updated, old, cache, Path("unused"))
        self.assertEqual(reader.call_count, 1)
        result = updated["mods"][0]["channels"]["stable"]["packageMetadata"]
        self.assertEqual(result["componentMembers"], ["Mod/Content.modcomponent"])
        self.assertEqual(result["assetSha256"], digest)

    def test_variant_consensus_requires_identical_evidence(self):
        row = self.snapshot("a" * 64)["mods"][0]
        asset = {"assetSha256": "a" * 64, "binaries":
                 [self.inspect_result(), self.inspect_result(path="Variant/Mod.dll")]}
        self.assertEqual(len(metadata.select_result(row, {}, asset)["dlls"]), 2)
        asset["binaries"][1]["references"] = ["0.7.2.0"]
        with self.assertRaisesRegex(metadata.Rejected, "ambiguous_mod_dll"):
            metadata.select_result(row, {}, asset)

    def test_zip_rejects_unsafe_and_conflicting_paths(self):
        for paths in (("../Mod.dll",), ("con.dll",), ("Mod.dll", "mod.dll"),
                      ("mod", "mod/Mod.dll"), ("mod/Mod.dll", "mod")):
            with self.subTest(paths=paths):
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w") as archive:
                    for path in paths:
                        archive.writestr(path, b"fixture")
                with zipfile.ZipFile(buffer) as archive:
                    with self.assertRaises(metadata.Rejected):
                        metadata.archive_dlls(archive)

    @staticmethod
    def dll_with_alternate(files):
        payload = b"main DLL"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for path, data in files:
                archive.writestr(path, data)
        zipped = buffer.getvalue()
        digest = hashlib.sha256(payload).hexdigest()
        catalog = PackageMetadataTests.snapshot(digest)
        row = catalog["mods"][0]
        release = row["channels"]["stable"]
        release.update({"version": "2.0.0", "packageMembership": "requiresReview", "alternateZipCandidate": True})
        release["asset"].update({"name": "Mod.dll", "size": len(payload),
                                 "url": "https://github.com/owner/mod/releases/download/v2/Mod.dll"})
        release["otherAssets"] = [{"name": "Mod.zip", "size": len(zipped), "sha256": hashlib.sha256(zipped).hexdigest(),
                                   "url": "https://github.com/owner/mod/releases/download/v2/Mod.zip"}]
        return catalog, release, digest, zipped

    def test_only_an_identical_single_dll_is_an_alternate(self):
        for files, identical in (
                ([("Mod.dll", b"main DLL")], True),
                ([("Mod.dll", b"diff DLL")], False),
                ([("Other.dll", b"main DLL")], False),
                ([("Mod.dll", b"main DLL"), ("texture.bundle", b"asset")], False),
                ([("../Mod.dll", b"main DLL")], False)):
            with self.subTest(files=files):
                catalog, release, digest, zipped = self.dll_with_alternate(files)

                def save_zip(url, path, size, expected):
                    self.assertEqual(size, len(zipped))
                    self.assertEqual(expected, hashlib.sha256(zipped).hexdigest())
                    path.write_bytes(zipped)

                with (patch.object(metadata, "examine", return_value={"assetSha256": digest,
                                                                    "binaries": [self.inspect_result(path="Mod.dll")]}),
                      patch.object(metadata, "download", side_effect=save_zip)):
                    metadata.enrich(catalog, {}, {}, Path("unused"))
                self.assertEqual(release["packageMembership"], "singleReleaseAsset" if identical else "requiresReview")
                self.assertEqual(release["otherAssets"] == [], identical)
                self.assertEqual("alternativeAssets" in release, identical)

    def test_alternate_evidence_is_reused_only_at_the_same_digests(self):
        initial, initial_release, digest, _ = self.dll_with_alternate([("Mod.dll", b"main DLL")])
        inspected = {"assetSha256": digest, "binaries": [self.inspect_result(path="Mod.dll")]}
        with (patch.object(metadata, "examine", return_value=inspected),
              patch.object(metadata, "identical_dll_in_zip", return_value=True)):
            metadata.enrich(initial, {}, {}, Path("unused"))
        self.assertEqual(initial_release["packageMembership"], "singleReleaseAsset")
        same, same_release, _, _ = self.dll_with_alternate([("Mod.dll", b"main DLL")])
        changed, next_release, _, _ = self.dll_with_alternate([("Mod.dll", b"diff DLL")])
        with (patch.object(metadata, "examine", return_value=inspected),
              patch.object(metadata, "identical_dll_in_zip", return_value=False) as verify):
            metadata.enrich(same, initial, {}, Path("unused"))
            metadata.enrich(changed, initial, {}, Path("unused"))
        verify.assert_called_once()
        self.assertEqual(same_release["packageMembership"], "singleReleaseAsset")
        self.assertEqual(next_release["packageMembership"], "requiresReview")

    def test_collection_identity_is_exact_and_preserves_the_publisher(self):
        catalog, release, digest, _ = self.dll_with_alternate([("Mod.dll", b"main DLL")])
        release.pop("alternateZipCandidate")
        row = catalog["mods"][0]
        row.update({"author": "GitHub Publisher", "origins": ["collection"]})
        result = {"assetSha256": digest, "binaries": [{**self.inspect_result(path="Mod.dll"),
                  "modVersion": "2.0.0", "modAuthor": "Declared Author"}]}
        with patch.object(metadata, "examine", return_value=result) as inspect:
            metadata.enrich(catalog, {}, {}, Path("unused"))
            metadata.enrich(catalog, copy.deepcopy(catalog), {}, Path("unused"))
        inspect.assert_called_once()
        self.assertEqual(row["author"], "GitHub Publisher")
        self.assertEqual(release["identity"]["author"], "Declared Author")
        self.assertEqual(release["identitySource"], "packageMetadata")
        release["asset"]["sha256"] = "b" * 64
        with patch.object(metadata, "examine", side_effect=metadata.Rejected("checksum_mismatch")):
            metadata.enrich(catalog, copy.deepcopy(catalog), {}, Path("unused"))
        self.assertNotIn("identity", release)


if __name__ == "__main__":
    unittest.main()
