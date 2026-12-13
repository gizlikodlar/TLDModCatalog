# gizlikodlar Collection

A public collection of The Long Dark mods for TLD Mod Manager. It lists stable releases of Bear Claw Knife & Moose Hide Wrap, Selecting Bad, Smart Fire Starting, and Smart Radial Menu. Each mod is distributed by its own GitHub repository.

## Add this catalog

Open **Mods → Browse Mods → Catalog Source → Add Custom Catalog**. If **gizlikodlar Collection** is already listed, select it there.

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

The [refresh workflow](.github/workflows/refresh.yml) runs every two hours. To run it immediately, open **Actions → Refresh stable catalog versions → Run workflow**. It also accepts a `stable-release` repository dispatch when an authorized publisher integration is configured.

The workflow considers stable releases with the exact asset name and a published SHA-256 digest. It skips drafts and pre-releases and preserves the current catalog if a check fails. It never assigns a tested game version automatically. A withdrawn release needs a manual catalog correction if its version is still listed.
