import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from rotation import DeviceRefreshState, RefreshOutcome, decide_refresh_outcome


def test_current_token_rotates():
    state = DeviceRefreshState(matches_current=True, matches_previous=False, revoked=False)
    assert decide_refresh_outcome(state) == RefreshOutcome.ROTATE


def test_previous_token_replay_detected_as_theft():
    # The core security property: presenting the immediately-prior (already-rotated-
    # away) refresh token is treated as compromise, not a benign retry or a typo.
    state = DeviceRefreshState(matches_current=False, matches_previous=True, revoked=False)
    assert decide_refresh_outcome(state) == RefreshOutcome.REUSE_DETECTED


def test_revoked_device_rejected_even_if_current_matches():
    state = DeviceRefreshState(matches_current=True, matches_previous=False, revoked=True)
    assert decide_refresh_outcome(state) == RefreshOutcome.REJECT_REVOKED


def test_revoked_takes_precedence_over_previous_match():
    state = DeviceRefreshState(matches_current=False, matches_previous=True, revoked=True)
    assert decide_refresh_outcome(state) == RefreshOutcome.REJECT_REVOKED


def test_unknown_hash_rejected():
    state = DeviceRefreshState(matches_current=False, matches_previous=False, revoked=False)
    assert decide_refresh_outcome(state) == RefreshOutcome.REJECT_UNKNOWN
