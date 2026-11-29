"""Device sign-in (RFC 8628): how an agent gets a workspace token without driving a browser.

1. The agent calls `POST /v1/auth/device` and gets a secret `device_code`, a short `user_code` (`XXXX-XXXX`) and the
   page where a person approves it (`<sopops>/device`).
2. The agent shows the person the link and the code. The person opens the page, signs in the usual way (a provider's
   sign-in page on sopops.dev, so making an account still verifies their email there), checks the code matches, picks
   a workspace and approves, or denies.
3. Meanwhile the agent polls `POST /v1/auth/device/token` every `interval` seconds. Once approved, that answers with a
   new workspace token with the `ingest` scope, named after the agent, made by the person who approved it, and
   revocable in Settings › Access like any other. The device code is used up then: it works once.

Only the device code's sha256 is stored. The user code is short, so it's only good with a signed-in person looking at
it, for 10 minutes. Starting is limited per client (`STARTS_PER_CLIENT` in the password limits' 15-minute window),
keyed on a hash of the client's address. Nothing here logs a code, a token or an address.
"""

from __future__ import annotations

import hashlib
import secrets
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from sqlalchemy import delete, func, update
from sqlmodel import Session, select

from .auth import actor
from .auth.service import TRIES_WINDOW, TooManyTries
from .errors import NotFound
from .orm import DeviceAuthorization, User
from .tokens import INGEST

if TYPE_CHECKING:
    from .store import Store

ALPHABET = "BCDFGHJKLMNPQRSTVWXZ"  # RFC 8628's suggestion: no vowels (no words), nothing to mix up (0/O, 1/I)
CODE_LEN = 8
TTL = timedelta(minutes=10)
INTERVAL_S = 5
SLOW_DOWN_S = 5  # added to the interval at each slow_down, as the RFC says
STARTS_PER_CLIENT = 10
KEEP = timedelta(days=1)  # how long a row stays after it expires
NAME_LEN = 64
NAME_PUNCT = set(" .-_:/()@+")
DEFAULT_NAME = "Device sign-in"
SCOPES = [INGEST]
PENDING, APPROVED, DENIED, CONSUMED = "pending", "approved", "denied", "consumed"


class DeviceError(Exception):
    """A poll that doesn't give a token: RFC 8628's `error`, and what to do about it."""

    def __init__(self, error: str, detail: str, interval: int | None = None):
        super().__init__(detail)
        self.error, self.detail, self.interval = error, detail, interval


def clean_name(name: str | None) -> str:
    """A client's name as it's shown and kept: letters, digits, spaces and a little punctuation, one line, 64 at most."""
    kept = "".join(c for c in unicodedata.normalize("NFKC", name or "") if c in NAME_PUNCT or unicodedata.category(c)[0] in "LN")
    return " ".join(kept.split())[:NAME_LEN].strip()


def clean_code(code: str | None) -> str:
    """A user code as stored: upper case, without the dash or anything else that isn't in the alphabet."""
    return "".join(c for c in (code or "").upper() if c in ALPHABET)[:CODE_LEN]


def show_code(code: str) -> str:
    return f"{code[:4]}-{code[4:]}"


class DeviceAuth:
    def __init__(self, store: Store):
        self.store = store

    def _db(self) -> Session:
        return Session(self.store.engine, expire_on_commit=False)

    def start(self, client_name: str, ip: str | None) -> tuple[DeviceAuthorization, str]:
        """A new pending device sign-in, and its device code (shown only here). Raises TooManyTries past the limit."""
        now = _now()
        key = hashlib.sha256(f"sopops-device:{ip}".encode()).hexdigest() if ip else None
        device_code = secrets.token_urlsafe(32)
        with self._db() as db, db.begin():
            db.execute(delete(DeviceAuthorization).where(DeviceAuthorization.expires_at < now - KEEP))  # type: ignore[arg-type]
            if key is not None:
                since = now - TRIES_WINDOW
                started = db.exec(select(func.count()).select_from(DeviceAuthorization)
                                  .where(DeviceAuthorization.client_key == key, DeviceAuthorization.created_at > since)).one()
                if started >= STARTS_PER_CLIENT:
                    raise TooManyTries("too many device sign-ins started from here. Wait 15 minutes, then start again, and reuse the "
                                       "code you have while it's still good (10 minutes)")
            while True:
                code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))
                live = select(DeviceAuthorization.id).where(DeviceAuthorization.user_code == code, DeviceAuthorization.expires_at > now)
                if db.exec(live).first() is None:
                    break
            row = DeviceAuthorization(id=str(uuid.uuid4()), device_code_hash=_hash(device_code), user_code=code, client_name=clean_name(client_name),
                                      client_key=key, status=PENDING, interval=INTERVAL_S, created_at=now, expires_at=now + TTL)
            db.add(row)
        return row, device_code

    def pending(self, user_code: str) -> DeviceAuthorization:
        """The live, undecided device sign-in with this user code. Raises NotFound."""
        code = clean_code(user_code)
        with self._db() as db:
            row = db.exec(select(DeviceAuthorization).where(DeviceAuthorization.user_code == code, DeviceAuthorization.status == PENDING,
                                                            DeviceAuthorization.expires_at > _now())).first() if len(code) == CODE_LEN else None
        if row is None:
            raise NotFound("no device sign-in is waiting with that code. It may have expired (codes last 10 minutes), been used, or been "
                           "typed wrong: check it, or ask the agent to start again")
        return row

    def decide(self, user_code: str, approve: bool, user_id: str | None, workspace: str | None = None) -> DeviceAuthorization:
        """Approve (for `workspace`) or deny the device sign-in. Raises NotFound if it isn't waiting any more."""
        row = self.pending(user_code)
        now = _now()
        with self._db() as db, db.begin():
            done = db.execute(update(DeviceAuthorization).where(DeviceAuthorization.id == row.id, DeviceAuthorization.status == PENDING)  # type: ignore[arg-type]
                              .values(status=APPROVED if approve else DENIED, workspace=workspace if approve else None, approved_by=user_id,
                                      decided_at=now))
            if done.rowcount != 1:
                raise NotFound("that device sign-in was decided already")
            got = db.get(DeviceAuthorization, row.id)
        assert got is not None
        return got

    def poll(self, device_code: str) -> tuple[DeviceAuthorization, dict]:
        """The token for an approved device sign-in, made now, once; the code is used up. Raises DeviceError otherwise."""
        now = _now()
        waiting: DeviceError | None = None
        with self._db() as db, db.begin():
            row = db.exec(select(DeviceAuthorization).where(DeviceAuthorization.device_code_hash == _hash(device_code or ""))).first()
            if row is None:
                raise DeviceError("invalid_grant", "unknown device_code. Send the device_code from POST /v1/auth/device exactly, or start again there")
            if row.status == CONSUMED:
                raise DeviceError("invalid_grant", "this device_code was used already: its token was given out once and isn't shown again. "
                                                   "Use that token, or start again at POST /v1/auth/device for a new one")
            if row.status == DENIED:
                raise DeviceError("access_denied", "the person denied this sign-in. Don't poll again; start again at POST /v1/auth/device "
                                                   "only if they ask you to")
            if _utc(row.expires_at) <= now:
                raise DeviceError("expired_token", "the codes expired before anyone approved them (they last 10 minutes). Start again at "
                                                   "POST /v1/auth/device and give the person the new link")
            if row.status == PENDING:
                early = row.last_polled_at is not None and (now - _utc(row.last_polled_at)).total_seconds() < row.interval
                if early:
                    row.interval += SLOW_DOWN_S
                row.last_polled_at = now
                db.add(row)
                waiting = (DeviceError("slow_down", f"polled too soon. Wait {row.interval} seconds between polls from now on", row.interval) if early
                           else DeviceError("authorization_pending", f"the person hasn't approved this yet. Wait {row.interval} seconds and poll "
                                                                     "again; make sure they have the link and the code", row.interval))
        if waiting is not None:
            raise waiting  # after the poll's time is saved
        with self._db() as db, db.begin():
            # approved: use it up first, so two polls at once can't both get a token
            done = db.execute(update(DeviceAuthorization).where(DeviceAuthorization.id == row.id, DeviceAuthorization.status == APPROVED)  # type: ignore[arg-type]
                              .values(status=CONSUMED, last_polled_at=now))
            if done.rowcount != 1:
                raise DeviceError("invalid_grant", "this device_code was used already. Start again at POST /v1/auth/device")
            approver = db.get(User, row.approved_by) if row.approved_by else None
        workspace = row.workspace or ""
        # The token is made by whoever approved it, so the Tokens list says so, as if they'd made it there.
        who = actor.current.set(actor.Actor(user_id=approver.id, name=approver.name, email=approver.email, org_id=None, role=None)) if approver else None
        try:
            made = self.store.tokens.create(workspace, SCOPES, name=row.client_name or DEFAULT_NAME)
        finally:
            if who is not None:
                actor.current.reset(who)
        with self._db() as db, db.begin():
            db.execute(update(DeviceAuthorization).where(DeviceAuthorization.id == row.id).values(token_id=made["id"]))  # type: ignore[arg-type]
        return row, made


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(at: datetime) -> datetime:
    return at.astimezone(timezone.utc) if at.tzinfo else at.replace(tzinfo=timezone.utc)
