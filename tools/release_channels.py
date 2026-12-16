"""Conservative channel classification shared by the catalog projections."""
import re


PREVIEW = re.compile(r"(?<![a-z0-9])(?:alpha|beta|pre[- ]?release|preview|nightly|experimental|rc)(?=$|[^a-z])", re.I)


def is_preview(release, asset_name=None):
    return (release.get("prerelease") is True or
            any(PREVIEW.search(value or "") for value in
                (release.get("tag_name"), release.get("name"), asset_name)))
