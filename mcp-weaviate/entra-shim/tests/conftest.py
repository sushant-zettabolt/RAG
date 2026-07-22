import sys
import os
import datetime as dt

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import pytest

import db


@pytest.fixture()
def session_factory():
    engine = db.make_engine("sqlite:///:memory:")
    db.init_schema(engine)
    factory = db.make_session_factory(engine)
    yield factory
    engine.dispose()


@pytest.fixture()
def make_device(session_factory):
    def _make(client_id="shim_test", sub="user-1", opaque_refresh_hash="rhash",
              previous_refresh_hash=None, revoked=False):
        with session_factory() as s:
            device = db.Device(
                client_id=client_id,
                redirect_uris_json="[]",
                registration_expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=90),
                sub=sub,
                opaque_refresh_token_hash=opaque_refresh_hash,
                previous_opaque_refresh_token_hash=previous_refresh_hash,
                revoked=revoked,
            )
            s.add(device)
            s.commit()
        return client_id
    return _make
