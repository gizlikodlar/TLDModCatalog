"""Project the legacy Manager feeds from the same release responses as the unified catalog."""
import copy

import refresh
import refresh_extended as extended


def build(collection, previous, discovery, policy, get_releases):
    """Keep the legacy rules and the original 25-release response window."""
    updated = copy.deepcopy(collection)
    owned_valid = 0
    for index, mod in enumerate(collection["mods"]):
        row = {"mods": [copy.deepcopy(mod)]}
        repository = mod["repository"].split("https://github.com/", 1)[-1].lower()
        releases = get_releases(repository)
        if releases is None:
            continue
        try:
            refresh.refresh(row, lambda _: releases[:25])
        except ValueError:
            continue
        updated["mods"][index] = row["mods"][0]
        owned_valid += 1
    if not isinstance(policy, dict) or not policy.get("currentVersion"):
        policy = previous["policy"]
    community = discovery if discovery is not None else previous["community"]
    def lookup(url):
        repo = url.split("/repos/", 1)[1].split("/releases?", 1)[0]
        result = get_releases(repo)
        return result[:25] if result is not None else None

    snapshot = extended.build(
        community, policy, previous.get("releaseMetadata", {}), lookup, previous.get("repositories")
    )
    return updated, snapshot, owned_valid


def audit(collection, previous, updated, projected, owned_valid):
    old_owned = {row["repository"]: row for row in collection["mods"]}
    new_owned = {row["repository"]: row for row in updated["mods"]}
    assert old_owned.keys() == new_owned.keys()
    for repo in old_owned:
        assert {k: v for k, v in old_owned[repo].items() if k != "version"} == {
            k: v for k, v in new_owned[repo].items() if k != "version"}
    old_metadata = previous.get("releaseMetadata", {})
    old_repos = previous.get("repositories", {})
    new_metadata = projected["releaseMetadata"]
    new_repos = projected["repositories"]
    return {
        "collectionRows": len(new_owned), "collectionVerified": owned_valid,
        "collectionVersionsChanged": sum(old_owned[key]["version"] != row["version"] for key, row in new_owned.items()),
        "communityRowsBefore": len(previous["community"]), "communityRows": len(projected["community"]),
        "releaseMetadataBefore": len(old_metadata), "releaseMetadata": len(new_metadata),
        "repositoryRowsBefore": len(old_repos), "repositoryRows": len(new_repos),
        "releaseMetadataRemoved": sorted(old_metadata.keys() - new_metadata.keys()),
        "repositoriesRemoved": sorted(old_repos.keys() - new_repos.keys()),
    }
