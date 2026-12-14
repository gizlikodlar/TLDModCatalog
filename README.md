# gizlikodlar Collection

A public collection of The Long Dark mods for TLD Mod Manager. It lists stable releases of Bear Claw Knife & Moose Hide Wrap, Selecting Bad, Smart Fire Starting, Smart Radial Menu, and [TLD Mod Manager](https://github.com/gizlikodlar/TLDModManager). Each mod is distributed by its own GitHub repository. TLD Mod Manager appears as Installed in the collection and updates through its verified self-update channel.

## Add this catalog

Open **Mods â†’ Browse Mods â†’ Catalog Source â†’ Add Custom Catalog**. If **gizlikodlar Collection** is already listed, select it there.

Use this [raw catalog URL](https://raw.githubusercontent.com/gizlikodlar/TLDModCatalog/main/catalog.json):

```text
https://raw.githubusercontent.com/gizlikodlar/TLDModCatalog/main/catalog.json
```

## Create your own catalog

1. Put a UTF-8 JSON file in a public GitHub repository.
2. Start with the example below and declare an exact release asset for each mod.
3. Open **Raw** on the JSON file and share its direct HTTPS address. TLD Mod Manager accepts JSON URLs on `raw.githubusercontent.com` without credentials, query strings, or fragments.
4. Add the URL in Browse Mods and check the displayed mod name, version and publisher before sharing it.

```json
{
  "schemaVersion": 1,
  "mods": [
    {
      "name": "Example Mod",
      "repository": "https://github.com/example-owner/example-mod",
      "asset": "ExampleMod.dll",
      "version": "1.0.0",
      "author": "Example Author",
      "description": "A short explanation of the mod.",
      "category": "Quality of Life",
      "dependencies": [],
      "testedGame": "2.61"
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `schemaVersion` | Required. Use the number `1`. |
| `mods` | Required. An array of up to 500 entries. The entire file is limited to 512 KiB. |
| `name` | Required. Use the mod name from the DLL's MelonInfo or its assembly name. |
| `repository` | Required. Publisher's GitHub repository URL. |
| `asset` | Required. Exact release filename for a DLL or supported ZIP. |
| `version` | Required. Stable release version, for example `1.0.0`. |
| `author` | Optional. If supplied, use the author from the DLL's MelonInfo. |
| `description`, `category` | Optional descriptions used in Browse Mods. |
| `dependencies` | Optional list of up to 32 required mod or assembly names. Required dependencies must be backed by the verified DLL. Leave optional integrations out. |
| `testedGame` | Optional. Most recent The Long Dark version the publisher tested. Leave it empty if unconfirmed. |

Publisher-supplied compatibility information is displayed separately from the community catalog. Installation and updates still pass release, package identity, dependency and SHA-256 checks.

## Version refresh

The [refresh workflow](.github/workflows/refresh.yml) runs every two hours. To run it immediately, open **Actions â†’ Refresh stable catalog versions â†’ Run workflow**. It also accepts a `stable-release` repository dispatch when an authorized publisher integration is configured.

The workflow considers stable releases with the exact asset name and a published SHA-256 digest. It skips drafts and pre-releases and preserves the current catalog if a check fails. It never assigns a tested game version automatically. A withdrawn release needs a manual catalog correction if its version is still listed.

## Extended Community Catalog

The Extended Community Catalog mirrors every record from the [tldmods.net details feed](https://tldmods.net/api.json?details) and includes the [upstream compatibility policy](https://raw.githubusercontent.com/TLD-Mods/ModLists/master/SiteData.json). Its raw address after publication will be:

```text
https://raw.githubusercontent.com/gizlikodlar/TLDModCatalog/main/extended-community.json
```

The envelope uses schema version 1. The `community` array retains the original upstream records, `policy` supplies the upstream game version and compatibility overrides, `repositories` records stable repository tags, and `releaseMetadata` records the newest stable release matched to each package. The upstream version remains in the original community record. Packages remain listed when that evidence is unavailable or when the manager cannot install them. Display and compatibility data come from tldmods.net. The game does not use the mirror's release evidence in place of package verification.

The [Extended refresh workflow](.github/workflows/refresh-extended.yml) checks for new records and changed versions every two hours. A failed upstream fetch leaves the current snapshot intact. The workflow reads the 25 most recent release records once per GitHub repository during each refresh. Stable releases are matched by the package filename and tag family. A repository tag alone is insufficient to identify a package in a shared repository. A failed release lookup leaves the upstream entry intact and can reuse evidence for the same upstream version and download URL. GitHub metadata requests run in the workflow. Browsing the mirror uses a single raw JSON request on a cache miss.

Community Catalog remains the default and primary source for routine update checks. When Extended Community Catalog is selected, Refresh can compare a repository-bound DLL with the snapshot's stable package version when the asset name, mod identity and SHA-256 evidence agree. Other rows still use the existing check path. GitHub and community versions are displayed separately. A community compatibility label applies to the version listed by the community. Transfers still require the manager's normal remote release, asset and file verification.
## Recording publisher compatibility

Run **Actions → Update Mod Compatibility** on the default branch. Select a mod
and enter the tested mod, TLD and MelonLoader versions, then choose the result.
The workflow records the result in `compatibilityHistory` and updates the
current compatibility fields when the test matches the listed release.
Release synchronization preserves these records. Compatibility for a new
release requires its own test result. This workflow covers the publisher's
collection.
