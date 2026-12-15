"""Reconcile a validated upstream snapshot without treating an outage as removal."""


def index(rows):
    if not isinstance(rows, list) or not 0 < len(rows) <= 5000:
        raise ValueError("empty or invalid community snapshot")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid community row")
        name = row.get("Name")
        required = {"Name", "Author", "Version", "ModUrl", "Download", "Dependencies", "Status", "TestedOn"}
        if (not isinstance(name, str) or not name.strip() or not required <= row.keys() or
                any(row[key] is not None and not isinstance(row[key], str)
                    for key in ("Author", "Version", "ModUrl", "Download")) or
                (row.get("DisplayName") is not None and not isinstance(row["DisplayName"], str)) or
                not isinstance(row["Status"], dict) or not isinstance(row["TestedOn"], dict) or
                (row["Dependencies"] is not None and not isinstance(row["Dependencies"], list))):
            raise ValueError("incomplete community row")
        key = name.strip().casefold()
        if key in result:
            raise ValueError("duplicate community row")
        result[key] = row
    return result


def reconcile(previous, incoming, pending, to_selector):
    """A failed pull leaves both the accepted snapshot and pending removals intact."""
    stats = {"added": 0, "updated": 0, "pendingRemoval": len(pending), "removed": 0}
    try:
        current = index(incoming)
        old = index(previous) if previous else {}
        missing = old.keys() - current.keys()
        # Check lost identities, not net size: additions cannot mask bulk loss.
        limit = min(20, max(1, len(old) // 20))
        if len(missing) > limit:
            raise ValueError("community snapshot exceeded removal limit")
        old_sources = {key for key, row in old.items() if to_selector(row)}
        dropped_sources = {key for key in old_sources & current.keys() if not to_selector(current[key])}
        if dropped_sources:
            raise ValueError("community snapshot lost existing repository metadata")
    except (TypeError, ValueError) as error:
        return None, pending, [], {**stats, "reason": str(error)}

    removed = sorted(missing & set(pending))
    next_pending = sorted(missing - set(pending))
    accepted = [*current.values(), *(old[key] for key in next_pending)]
    accepted.sort(key=lambda row: (row.get("DisplayName") or row["Name"]).casefold())
    return accepted, next_pending, [old[key] for key in removed], {
        "added": len(current.keys() - old.keys()),
        "updated": sum(current[key] != old[key] for key in old.keys() & current.keys()),
        "pendingRemoval": len(next_pending), "removed": len(removed),
    }
