"""Device registry persistence (DESIGN-oauth-entra-dcr-shim.md §6, §11 item 3: Postgres).

Schema:
  * devices          — one row per synthetic client_id (§3). Created at /register,
                        populated with real Entra + opaque tokens at /token completion.
  * auth_sessions     — ephemeral, correlates one /authorize round trip (§4 steps 2-6):
                        device PKCE challenge, device redirect_uri/state, and the
                        upstream `state` sent to Entra.
  * shim_auth_codes    — the shim's OWN short-lived authorization code (§4 step 6),
                        carrying the just-obtained (encrypted) Entra tokens from the
                        callback to the device's POST /token.
  * audit_log         — append-only (§8): registration, consent, login, refresh,
                        reuse-detection, and both revocation actions.

SQLAlchemy Core-style engine/session factory, driven by SHIM_DATABASE_URL. Tests use an
in-memory SQLite engine (see tests/conftest.py) to exercise the atomic
compare-and-set used for refresh-token reuse detection without needing a real Postgres.
"""
from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    select,
    update,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

import rotation


class Base(DeclarativeBase):
    pass


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def ensure_aware(value: dt.datetime) -> dt.datetime:
    """SQLite (used in tests) doesn't preserve tzinfo through a round trip the way
    Postgres does — a value read back can come out naive even though it was stored
    aware. Treat a naive value as UTC (everything in this module is always UTC) so
    comparisons against now_utc() are safe regardless of backend."""
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value


class Device(Base):
    """One row per synthetic client_id — the entire "which device is this" state."""
    __tablename__ = "devices"

    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    redirect_uris_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    registration_expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    consent_given_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    sub: Mapped[str | None] = mapped_column(String(128), default=None, index=True)
    upn: Mapped[str | None] = mapped_column(String(256), default=None)
    roles_json: Mapped[str | None] = mapped_column(Text, default=None)

    # Envelope-encrypted real Entra tokens (crypto.py). Rotated on every mint/refresh.
    wrapped_dek: Mapped[str | None] = mapped_column(Text, default=None)
    access_token_ciphertext: Mapped[str | None] = mapped_column(Text, default=None)
    refresh_token_ciphertext: Mapped[str | None] = mapped_column(Text, default=None)
    entra_access_expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    # Device-facing opaque tokens — only hashes are ever stored. `previous_...hash`
    # retains the one hash just rotated out, so a replay of it can be recognized as
    # theft (rotation.py) rather than looking identical to an unknown/garbage token.
    opaque_access_token_hash: Mapped[str | None] = mapped_column(String(64), default=None, index=True)
    opaque_access_token_expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    opaque_refresh_token_hash: Mapped[str | None] = mapped_column(String(64), default=None, index=True)
    previous_opaque_refresh_token_hash: Mapped[str | None] = mapped_column(String(64), default=None, index=True)

    revoked: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    revoked_reason: Mapped[str | None] = mapped_column(String(64), default=None)

    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now_utc, onupdate=now_utc)


class AuthSession(Base):
    """Ephemeral correlation row for one /authorize round trip (§4 steps 2-6)."""
    __tablename__ = "auth_sessions"

    session_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), ForeignKey("devices.client_id"))
    device_code_challenge: Mapped[str] = mapped_column(String(128))
    device_code_challenge_method: Mapped[str] = mapped_column(String(16))
    device_redirect_uri: Mapped[str] = mapped_column(Text)
    device_state: Mapped[str | None] = mapped_column(String(256), default=None)
    upstream_state: Mapped[str] = mapped_column(String(64))
    upstream_verifier: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    consumed: Mapped[bool] = mapped_column(Boolean, default=False)


class ShimAuthCode(Base):
    """The shim's own short-lived auth code (§4 step 6) — bridges the Entra callback to
    the device's POST /token. code_hash only; the raw code is never persisted."""
    __tablename__ = "shim_auth_codes"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_key: Mapped[str] = mapped_column(String(64), ForeignKey("auth_sessions.session_key"))
    client_id: Mapped[str] = mapped_column(String(64), ForeignKey("devices.client_id"))
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    consumed: Mapped[bool] = mapped_column(Boolean, default=False)


class AuditLogEntry(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    event_type: Mapped[str] = mapped_column(String(64))
    client_id: Mapped[str | None] = mapped_column(String(64), default=None)
    sub: Mapped[str | None] = mapped_column(String(128), default=None)
    detail: Mapped[str | None] = mapped_column(Text, default=None)


def new_client_id() -> str:
    return f"shim_{uuid.uuid4().hex}"


def make_engine(database_url: str):
    return create_engine(database_url, pool_pre_ping=True, future=True)


def make_session_factory(engine) -> sessionmaker:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def init_schema(engine) -> None:
    Base.metadata.create_all(engine)


def audit(session: Session, event_type: str, *, client_id: str | None = None,
          sub: str | None = None, detail: str | None = None) -> None:
    session.add(AuditLogEntry(event_type=event_type, client_id=client_id, sub=sub, detail=detail))


def process_refresh_token(session: Session, client_id: str, presented_hash: str, new_refresh_hash: str):
    """Atomic classify-and-transition for one refresh attempt (rotation.py's decision
    table), locked with SELECT ... FOR UPDATE so two concurrent refreshes with the same
    (stolen) token can't both win the race.

    Returns (RefreshOutcome, device_or_None):
      * ROTATE: previous_hash <- current_hash, current_hash <- new_refresh_hash, applied
        in this same transaction. Caller still owns committing + minting the access
        token and re-encrypting the real Entra tokens.
      * REUSE_DETECTED: the device row is revoked in this same transaction — the replay
        of an already-rotated-out token is treated as theft of that device's session.
      * REJECT_REVOKED / REJECT_UNKNOWN: no state change.
    """
    stmt = select(Device).where(Device.client_id == client_id).with_for_update()
    device = session.execute(stmt).scalar_one_or_none()
    if device is None:
        return rotation.RefreshOutcome.REJECT_UNKNOWN, None

    state = rotation.DeviceRefreshState(
        matches_current=(device.opaque_refresh_token_hash == presented_hash),
        matches_previous=(
            device.previous_opaque_refresh_token_hash is not None
            and device.previous_opaque_refresh_token_hash == presented_hash
        ),
        revoked=device.revoked,
    )
    outcome = rotation.decide_refresh_outcome(state)

    if outcome == rotation.RefreshOutcome.ROTATE:
        device.previous_opaque_refresh_token_hash = device.opaque_refresh_token_hash
        device.opaque_refresh_token_hash = new_refresh_hash
    elif outcome == rotation.RefreshOutcome.REUSE_DETECTED:
        device.revoked = True
        device.revoked_at = now_utc()
        device.revoked_reason = "refresh_token_reuse_detected"

    return outcome, device


def revoke_device(session: Session, client_id: str, reason: str) -> bool:
    stmt = (
        update(Device)
        .where(Device.client_id == client_id, Device.revoked.is_(False))
        .values(revoked=True, revoked_at=now_utc(), revoked_reason=reason)
    )
    result = session.execute(stmt)
    return result.rowcount > 0


def revoke_all_devices_for_user(session: Session, sub: str, reason: str) -> int:
    """§6's "instant, all-devices-for-a-user" layer — the offboarding action."""
    stmt = (
        update(Device)
        .where(Device.sub == sub, Device.revoked.is_(False))
        .values(revoked=True, revoked_at=now_utc(), revoked_reason=reason)
    )
    result = session.execute(stmt)
    return result.rowcount
