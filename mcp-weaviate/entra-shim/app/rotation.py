"""Refresh-token rotation + reuse-detection decision logic (DESIGN-oauth-entra-dcr-shim.md
§6): "Each use of an opaque refresh token invalidates it ... If an already-used opaque
refresh token is ever presented again, treat it as a theft signal ... set revoked = true
on that device row immediately."

Pulled out as a pure decision function, separate from db.py's I/O, specifically so the
theft-detection branch — the one branch that's nearly impossible to exercise honestly
against a real Entra tenant — gets real unit-test coverage instead of only being
exercised (if ever) by accident in production.
"""
from dataclasses import dataclass
from enum import Enum, auto


class RefreshOutcome(Enum):
    ROTATE = auto()  # valid, unused token: mint new opaque access+refresh, mark used
    REUSE_DETECTED = auto()  # already-used token presented again: revoke the device
    REJECT_REVOKED = auto()  # device already revoked (independent of reuse)
    REJECT_UNKNOWN = auto()  # hash doesn't match any stored row (bad token / typo)


@dataclass(frozen=True)
class DeviceRefreshState:
    """The subset of a device-registry row this decision needs. Constructed by db.py
    from the actual row; kept as a plain dataclass so this module has zero DB coupling.

    A device row tracks the CURRENT valid refresh-token hash plus the ONE PREVIOUS hash
    it was just rotated from — not a boolean "used" flag. A boolean flag can't
    distinguish "this exact token was already used and rotated away" (a theft signal)
    from "this token has never been valid at all" (a typo/garbage token), because once
    rotation overwrites the current hash, the old hash no longer matches anything
    stored — it becomes indistinguishable from "unknown" unless the previous value is
    kept around specifically to catch a replay of it.
    """
    matches_current: bool
    matches_previous: bool
    revoked: bool


def decide_refresh_outcome(state: DeviceRefreshState) -> RefreshOutcome:
    if state.revoked:
        return RefreshOutcome.REJECT_REVOKED
    if state.matches_current:
        return RefreshOutcome.ROTATE
    if state.matches_previous:
        return RefreshOutcome.REUSE_DETECTED
    return RefreshOutcome.REJECT_UNKNOWN
