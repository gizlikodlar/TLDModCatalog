import copy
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


if __name__ == "__main__":
    unittest.main()
