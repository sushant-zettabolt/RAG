"""Turns X-Auth-Groups into the logical group names documents are tagged with.

Entra's `groups` claim carries group *object IDs* (GUIDs), but securityGroups on a
DocumentChunk holds readable names ("Finance"). GROUP_MAP bridges the two — without it
the cloud filter compares GUIDs against names and matches nothing, so every authorized
caller silently gets zero results.
"""
import os


def group_map() -> dict[str, str]:
    """Parse GROUP_MAP ("<guid>=<name>,<guid>=<name>"). Empty dict when unset."""
    out: dict[str, str] = {}
    for pair in os.getenv("GROUP_MAP", "").split(","):
        pair = pair.strip()
        if not pair:
            continue
        key, sep, value = pair.partition("=")
        if not (sep and key.strip() and value.strip()):
            raise ValueError(f"Malformed GROUP_MAP entry {pair!r}; want '<guid>=<name>'")
        out[key.strip()] = value.strip()
    return out


def resolve_groups(raw_header: str | None) -> list[str]:
    claimed = [g.strip() for g in (raw_header or "").split(",") if g.strip()]
    mapping = group_map()
    if not mapping:
        # Local dev: no APIM, so the header already carries logical names.
        return claimed
    # Cloud: only mapped GUIDs count. Anything else — including a literal "Finance" from
    # a caller who reached the container app directly — is dropped rather than trusted.
    return [mapping[g] for g in claimed if g in mapping]
