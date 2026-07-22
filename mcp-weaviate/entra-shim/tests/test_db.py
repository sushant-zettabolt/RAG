import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import db
import rotation


def test_process_refresh_token_rotates_on_current_hash_match(session_factory, make_device):
    client_id = make_device(opaque_refresh_hash="rhash-1")
    with session_factory() as s:
        outcome, device = db.process_refresh_token(s, client_id, "rhash-1", "rhash-2")
        assert outcome == rotation.RefreshOutcome.ROTATE
        assert device.opaque_refresh_token_hash == "rhash-2"
        assert device.previous_opaque_refresh_token_hash == "rhash-1"
        s.commit()


def test_process_refresh_token_detects_replay_of_previous_hash(session_factory, make_device):
    # Simulates: legit refresh already rotated rhash-1 -> rhash-2, and now the
    # ORIGINAL rhash-1 gets presented again (a stolen-then-replayed token).
    client_id = make_device(opaque_refresh_hash="rhash-2", previous_refresh_hash="rhash-1")
    with session_factory() as s:
        outcome, device = db.process_refresh_token(s, client_id, "rhash-1", "rhash-3")
        assert outcome == rotation.RefreshOutcome.REUSE_DETECTED
        assert device.revoked is True
        s.commit()

    # And the device is now fully dead — even the legitimately-rotated current token
    # must stop working, since the whole device is revoked, not just the bad token.
    with session_factory() as s:
        outcome2, _ = db.process_refresh_token(s, client_id, "rhash-2", "rhash-4")
        assert outcome2 == rotation.RefreshOutcome.REJECT_REVOKED


def test_process_refresh_token_unknown_hash_rejected(session_factory, make_device):
    client_id = make_device(opaque_refresh_hash="rhash-1")
    with session_factory() as s:
        outcome, _ = db.process_refresh_token(s, client_id, "never-issued", "rhash-2")
        assert outcome == rotation.RefreshOutcome.REJECT_UNKNOWN


def test_process_refresh_token_unknown_client_id_rejected(session_factory):
    with session_factory() as s:
        outcome, device = db.process_refresh_token(s, "no-such-client", "anything", "new")
        assert outcome == rotation.RefreshOutcome.REJECT_UNKNOWN
        assert device is None


def test_revoke_device_sets_flag(session_factory, make_device):
    client_id = make_device()
    with session_factory() as s:
        assert db.revoke_device(s, client_id, reason="admin-single") is True
        s.commit()
    with session_factory() as s:
        device = s.get(db.Device, client_id)
        assert device.revoked is True
        assert device.revoked_reason == "admin-single"


def test_revoke_device_idempotent_second_call_reports_no_change(session_factory, make_device):
    client_id = make_device()
    with session_factory() as s:
        db.revoke_device(s, client_id, reason="first")
        s.commit()
    with session_factory() as s:
        # Already revoked -> WHERE revoked = false matches nothing.
        assert db.revoke_device(s, client_id, reason="second") is False


def test_revoke_all_devices_for_user_hits_only_matching_sub(session_factory, make_device):
    make_device(client_id="dev-a", sub="user-1")
    make_device(client_id="dev-b", sub="user-1")
    make_device(client_id="dev-c", sub="user-2")
    with session_factory() as s:
        count = db.revoke_all_devices_for_user(s, "user-1", reason="offboarding")
        s.commit()
    assert count == 2
    with session_factory() as s:
        assert s.get(db.Device, "dev-a").revoked is True
        assert s.get(db.Device, "dev-b").revoked is True
        assert s.get(db.Device, "dev-c").revoked is False


def test_audit_log_entries_are_recorded(session_factory, make_device):
    client_id = make_device()
    with session_factory() as s:
        db.audit(s, "register", client_id=client_id, detail="test")
        s.commit()
    with session_factory() as s:
        from sqlalchemy import select
        rows = s.execute(select(db.AuditLogEntry)).scalars().all()
        assert len(rows) == 1
        assert rows[0].event_type == "register"
        assert rows[0].client_id == client_id
