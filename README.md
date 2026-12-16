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

Save the result for a published release in Mod Manager's Developer Tools. A
change to `modlist.json` on the default branch queues **Refresh independent mod
catalog**. The refresh uses the publisher's current result when the repository,
tag, asset and release version match. The scheduled refresh also picks up these
changes.

For the publisher collection, **Actions → Update Mod Compatibility** also
accepts stable and historical results. Select the mod and enter the tested mod,
TLD and MelonLoader versions. For a matching stable release it updates the same
publisher source, records the test history and queues the catalog refresh.
Historical results remain in `compatibilityHistory`.


### Verified package records for the unified catalog

The unified catalog is generated locally from the durable registry and GitHub release metadata. Registry IDs survive repository moves. Repository aliases remain discovery inputs and canonical repositories are checked against their GitHub repository IDs.

A reviewed asset records its exact name, SHA-256, publisher and mod identity, and the version read from MelonInfo or ModComponent build information. A release tag and a mod version are independent. Verified mappings are reused by the scheduled scanner without downloading package bytes. A changed or missing digest on the latest known asset requires a new review. Stable and prerelease results are considered independently.

The scanner verifies a DLL and ZIP published side by side as alternative downloads when the ZIP contains exactly one root-level DLL with the same name, size, and SHA-256 as the standalone release asset. Both release files must have published digests. A changed asset is checked again before the ZIP is listed as an alternative.

In the publisher collection, the displayed author comes from the collection entry. For a hash-verified standalone DLL with the matching mod name and version, the scanner records a different author declared in MelonInfo as that release's DLL identity.

For releases with separate components, a reviewed package record identifies each required asset by exact name and SHA-256. Release-specific membership and variants are scoped to that release. A version match can coexist with incomplete package membership, so consumers must continue applying installer verification and must not construct a partial install from a version result. Separate local observations of assets without a published digest never become trusted install or update metadata. Compatibility remains scoped to the version that was tested.

Record packages for different game versions in `gameVariants` under the reviewed entry for the exact tag. Each alternative includes its asset name, SHA-256, mod version, game version bounds and, when necessary, `manualOnly`. Publication checks the primary and every alternative against the current GitHub assets, rejects overlapping game ranges and requires a new review when a package changes or a new package appears. The public catalog keeps required files in `otherAssets` and alternatives in `gameVariants`.

`package-size-policy.json` supplies the limits shared with the Manager and its transaction helper. The catalog accepts DLL assets up to 512 MiB and archives up to 1 GiB. Its ZIP inspection limits expanded contents to 2 GiB and reads at most 64 MiB of CLR metadata per assembly. Downloads, hashing and extracted DLL copies use streams.

The optional Windows inspection tool in `tools/inspect_catalog_packages.py` checks official release bytes against the cached GitHub digest and reads assembly attributes with a locally supplied Mono.Cecil DLL. It never executes the inspected binaries. It also records bounded observations for content packages and assets without published digests. Keep these and downloaded packages local. Routine catalog publication does not require the inspection tool.

The optional observedGitHubVersions field reports version metadata read from an official asset without a published digest. It describes the dated inspection and is never an update decision or a verified installation plan.

### Catalog-calculated SHA-256

The unified catalog separates `publisherSha256`, `githubAssetDigest`, and `catalogSha256` inside each reviewed asset's `hashes` record. The legacy `sha256` field represents GitHub's asset digest. `expectedSha256` identifies the exact bytes a consumer must verify before staging the package. Catalog-calculated hashes apply to reviewed community packages. They do not satisfy the Manager self-update publisher checksum requirement.

A catalog review binds the locally calculated digest to the canonical GitHub repository ID, release ID, asset ID, size, and asset update timestamp. Each required companion asset is bound and hashed individually. A changed pin or disagreement with a published digest makes the release require new review. At download time, consumers must still hash every file and reject a mismatch even if release metadata appears unchanged. New release bytes require static inspection before a new local digest is recorded.

`installationStatus: catalogReady` means the catalog has a reviewed version and package plan. The current Manager has not been integrated with these fields. Runtime compatibility, dependencies, user consent, and transaction safety still belong to the Manager.

### Automatic discovery, retirement, and publication

The **Refresh independent mod catalog** workflow runs every two hours. It
validates the full tldmods.net response and compares it with the last accepted
community snapshot. It adds new entries and refreshes community metadata, then
scans GitHub releases with the existing shared repository cache. Stable and
prerelease channels stay separate. The publisher collection, custom entries,
registry aliases, asset selectors, and verified package evidence are retained.

An upstream entry is retired after it is missing from two consecutive accepted
snapshots. The first absence is stored in `community-sync.json` and the entry
remains active. Failed pulls are ignored when counting accepted snapshots.
Reappearance clears the pending absence or restores the original registry ID.
Retired community-only records remain in the registry so verified evidence and
identity are retained. Retirement changes catalogue visibility only. It does
not remove installed mods.

An unavailable, empty, malformed, or suspiciously incomplete upstream response
leaves the last accepted community snapshot in place. The scanner continues
updating releases for known repositories. A snapshot that loses more than 5%
of the old entries, with an absolute ceiling of 20 and a minimum allowance
of one, is rejected even if it includes replacement entries.

The workflow validates and publishes the unified and legacy feeds in the same
Git commit. Runs that only revalidate unchanged data do not create a commit.
Scheduled, targeted release, and compatibility writes share the existing
catalogue write queue and check out the latest main before updating. The
targeted workflow scans only its repository and does not change discovery
state. Manager Catalog Only refreshes use the public unified JSON over HTTPS
and do not spend GitHub REST quota.


#### Protecting a catalogue entry from retirement

Entries whose canonical GitHub repository is owned by `gizlikodlar` are
protected automatically. The owner comes from the repository path, independently
of the developer display name. To protect a specific entry from another owner,
set `"protected": true` on that entry in `mod-registry.json`. Publisher
collection and custom entries retain their existing protection. Protected
entries stay active if tldmods.net stops listing them, and the same scheduled
scan continues to track their stable and prerelease releases.

### Static release package metadata

The scheduled full scan and targeted release update inspect official DLL and ZIP assets
without loading their assemblies. The catalog stores the inspected SHA-256, primary DLL
paths, raw MelonLoader assembly reference, publisher-declared build version when available,
and explicit exact or minimum version requirements in the selected channel's
`packageMetadata`. Compatibility tests stay in the separate `compatibility` record.

The scanner reuses successful results for unchanged assets and rereads changed uploads.
For legacy GitHub assets that have no published digest it computes SHA-256 during download
and associates the inspection with the GitHub asset ID, upload metadata and size.
Ambiguous packages and packages outside the inspection limits have no inferred version.
This inspection supplies display metadata and does not grant permission to install a package.
