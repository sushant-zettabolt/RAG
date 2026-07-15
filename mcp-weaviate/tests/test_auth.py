"""Covers the Entra-GUID -> logical-name mapping behind X-Auth-Groups.

These run in-process because they're the only tests that can reach the cloud path: local
mode has no APIM and no GROUP_MAP, so every end-to-end test sees plain names instead of
the group object IDs a real Entra token carries.
"""
import pytest
from auth import group_map, resolve_groups

FIN = "8f4a1c2e-0000-0000-0000-000000000001"
LEG = "9b2c3d4e-0000-0000-0000-000000000002"


def test_no_map_passes_names_through(monkeypatch):
    monkeypatch.delenv("GROUP_MAP", raising=False)
    assert resolve_groups("Finance,Legal") == ["Finance", "Legal"]


def test_map_translates_guids_to_names(monkeypatch):
    # The bug this exists to prevent: unmapped, these GUIDs reach contains_any() and
    # match no document, so an authorized caller silently gets nothing.
    monkeypatch.setenv("GROUP_MAP", f"{FIN}=Finance,{LEG}=Legal")
    assert resolve_groups(f"{FIN},{LEG}") == ["Finance", "Legal"]


def test_map_drops_unmapped_guid(monkeypatch):
    monkeypatch.setenv("GROUP_MAP", f"{FIN}=Finance")
    assert resolve_groups(f"{FIN},{LEG}") == ["Finance"]


def test_map_rejects_spoofed_group_name(monkeypatch):
    # A caller reaching the container app directly sends the name rather than a GUID.
    # With a map configured it isn't a known key, so it's dropped instead of honored.
    monkeypatch.setenv("GROUP_MAP", f"{FIN}=Finance")
    assert resolve_groups("Finance") == []


def test_surrounding_whitespace_is_ignored(monkeypatch):
    monkeypatch.setenv("GROUP_MAP", f" {FIN} = Finance ")
    assert resolve_groups(f"  {FIN} ,  ") == ["Finance"]


def test_empty_header_fails_closed(monkeypatch):
    monkeypatch.setenv("GROUP_MAP", f"{FIN}=Finance")
    assert resolve_groups("") == []
    assert resolve_groups(None) == []


def test_malformed_map_raises(monkeypatch):
    # main.py calls group_map() at startup so a typo'd map fails the boot rather than
    # every request.
    monkeypatch.setenv("GROUP_MAP", "no-equals-sign")
    with pytest.raises(ValueError):
        group_map()
