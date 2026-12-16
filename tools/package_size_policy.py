"""Payload limits shared with the Manager and its embedded transaction helper."""
import json
from pathlib import Path

POLICY = json.loads((Path(__file__).resolve().parents[1] / "package-size-policy.json").read_text(encoding="utf-8-sig"))
DLL_BYTES = POLICY["dllBytes"]
ARCHIVE_BYTES = POLICY["archiveBytes"]
EXPANDED_BYTES = POLICY["expandedBytes"]
METADATA_BYTES = POLICY["metadataBytes"]
if not (0 < METADATA_BYTES <= DLL_BYTES <= ARCHIVE_BYTES <= EXPANDED_BYTES):
    raise ValueError("Invalid package size policy")


def asset_limit(name):
    suffix = Path(name).suffix.lower()
    if suffix == ".dll":
        return DLL_BYTES
    return ARCHIVE_BYTES


def supported_size(name, size):
    return type(size) is int and 0 < size <= asset_limit(name)
