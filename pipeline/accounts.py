"""Customer accounts for the customer site (OWNER 2026-12-09, "set up the different logins ... a free plan and a premium
plan"): users, sessions and the video queue.

WHERE (OWNER 2026-12-10, "use the postgres ... make a new schema for this"): the owner's PostgreSQL 16 (Docker
`postgres-db` on this PC), database `postgres`, schema `alfa_studio`, its own login `alfa_studio` (no rights outside its
schema), URL in .env `CUSTOMER_DATABASE_URL` (never printed). Driver pg8000 (pure Python: Smart App Control blocks
psycopg-binary's unsigned DLLs). Without that URL (tests, or a PC without it) the same tables live in ONE SQLite file
(runs_app/customers/accounts.db). The SQL is written once with `?` placeholders and `returning id`; both engines run it.

Passwords: hashlib.scrypt (salted), never stored or logged in clear. Sessions: a random token in the browser's cookie;
the database keeps only its sha256. Usage: a month's queued / making / done jobs count; failed and cancelled ones don't
(the credit comes back). Nothing here touches the owner's app, approvals or calendar.
"""

from __future__ import annotations

import base64
import calendar
import hashlib
import hmac
import json
import re
import secrets
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from pipeline import ROOT

DB = Path("runs_app") / "customers" / "accounts.db"
SESSION_DAYS = 30
MIN_PASSWORD = 10
COUNTED = ("queued", "running", "done", "expired", "deleted")  # these use a credit; failed / cancelled give it back
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")
_SCRYPT = (2**14, 8, 1)  # n, r, p (~16 MB, ~50 ms)

URL_ENV = "CUSTOMER_DATABASE_URL"
_SCHEMA = """
create table if not exists users (
  id {ID}, email text unique not null, pw_hash text not null,
  plan text not null default 'free', created {REAL} not null, disabled integer not null default 0);
create table if not exists sessions (
  token_sha256 text primary key, user_id integer not null, created {REAL} not null, expires {REAL} not null);
create table if not exists jobs (
  id {ID}, user_id integer not null, kind text not null, title text not null,
  params text not null, plan text not null, priority integer not null, status text not null,
  created {REAL} not null, started {REAL}, finished {REAL}, run_id text, video text, error text, note text, cost_usd {REAL});
create table if not exists kv (key text primary key, value text);
create index if not exists jobs_user on jobs(user_id, created);
create index if not exists jobs_queue on jobs(status, priority, created);
"""
SCHEMA = {"sqlite": _SCHEMA.format(ID="integer primary key autoincrement", REAL="real"),
          "postgres": _SCHEMA.format(ID="bigserial primary key", REAL="double precision")}


def database_url(root: Path | None = None) -> str:
    """CUSTOMER_DATABASE_URL from the environment or .env ("" = use the SQLite file)."""
    if os.environ.get(URL_ENV):
        return os.environ[URL_ENV]
    f = (root or ROOT) / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            k, _, v = line.strip().partition("=")
            if k.strip() == URL_ENV and v.strip():
                return v.strip().strip('"').strip("'")
    return ""


def where(url: str) -> str:
    """Where the accounts are, safe to show (no password)."""
    u = urlparse(url)
    schema = (parse_qs(u.query).get("schema") or ["alfa_studio"])[0]
    return f"PostgreSQL {u.username}@{u.hostname}:{u.port or 5432}/{u.path.lstrip('/') or 'postgres'} schema {schema}"


class _Rows:
    """The rows of one statement as dicts, the same for both engines."""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    def fetchone(self) -> dict | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[dict]:
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class _Conn:
    def __init__(self, raw, kind: str) -> None:
        self.raw, self.kind = raw, kind

    def execute(self, sql: str, params: tuple = ()) -> _Rows:
        if self.kind == "postgres":
            sql = sql.replace("?", "%s")  # our SQL never has a literal "?"; values always go as parameters
        cur = self.raw.cursor()
        try:
            cur.execute(sql, tuple(params))
            if not cur.description:
                return _Rows([])
            names = [d[0] for d in cur.description]
            return _Rows([dict(zip(names, r)) for r in cur.fetchall()])
        finally:
            cur.close()

    def script(self, sql: str) -> None:
        for stmt in (x.strip() for x in sql.split(";")):
            if stmt:
                self.execute(stmt)


class AccountError(ValueError):
    """A message the customer can read (bad email, wrong password, limit reached ...)."""


def hash_password(pw: str) -> str:
    n, r, p = _SCRYPT
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=64 * 1024 * 1024, dklen=32)
    return f"scrypt${n}${r}${p}${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def check_password(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, h = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode("utf-8"), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             maxmem=64 * 1024 * 1024, dklen=32)  # fmt: skip
        return hmac.compare_digest(got, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


def password_problem(pw: str) -> str | None:
    if len(pw or "") < MIN_PASSWORD:
        return f"use a password of at least {MIN_PASSWORD} characters"
    if len(pw) > 200:
        return "that password is too long"
    return None


def clean_email(email: str) -> str:
    e = (email or "").strip().lower()
    if not EMAIL.match(e):
        raise AccountError("that doesn't look like an email address")
    return e


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def month_start(now: float | None = None) -> float:
    """The start of this calendar month (UTC): a plan's videos are counted from here."""
    t = time.gmtime(now if now is not None else time.time())
    return float(calendar.timegm((t.tm_year, t.tm_mon, 1, 0, 0, 0)))


class Store:
    """The customer database: Postgres (`url`, or .env CUSTOMER_DATABASE_URL when no path is given) or a SQLite file
    (`path`). Thread-safe: a few reused Postgres connections / a short-lived SQLite one per call, writes under a lock."""

    def __init__(self, path: Path | None = None, *, url: str | None = None) -> None:
        self._lock = threading.Lock()
        self._idle: list = []
        self.url = url if url is not None else ("" if path else database_url())
        if self.url:
            u = urlparse(self.url)
            if u.scheme not in ("postgresql", "postgres"):
                raise ValueError(f"{URL_ENV} must start with postgresql://")
            self.kind, self.path = "postgres", None
            self.schema = (parse_qs(u.query).get("schema") or ["alfa_studio"])[0]
            if not self.schema.replace("_", "").isalnum():
                raise ValueError("bad schema name")
            self._pg = {"user": unquote(u.username or ""), "password": unquote(u.password or ""), "host": u.hostname or "127.0.0.1",
                        "port": u.port or 5432, "database": u.path.lstrip("/") or "postgres", "timeout": 15}  # fmt: skip
        else:
            self.kind = "sqlite"
            self.path = Path(path) if path else ROOT / DB
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._db() as db:
            db.script(SCHEMA[self.kind])

    def describe(self) -> str:
        return where(self.url) if self.kind == "postgres" else f"SQLite {self.path}"

    def _connect(self):
        if self.kind == "sqlite":
            raw = sqlite3.connect(self.path, timeout=15)
            raw.execute("pragma journal_mode=wal")
            return raw
        import pg8000.dbapi

        raw = pg8000.dbapi.connect(**self._pg)
        cur = raw.cursor()
        cur.execute(f'set search_path to "{self.schema}"')
        cur.close()
        raw.commit()
        return raw

    @contextmanager
    def _db(self):
        raw = None
        if self.kind == "postgres":
            try:
                raw = self._idle.pop()  # list.pop is atomic under the GIL
            except IndexError:
                raw = None
        raw = raw or self._connect()
        ok = False
        try:
            yield _Conn(raw, self.kind)
            raw.commit()
            ok = True
        finally:
            if self.kind == "postgres" and ok and len(self._idle) < 4:
                self._idle.append(raw)  # reused: a new Postgres login costs ~50 ms (SCRAM in pure Python)
            else:
                try:
                    if not ok:
                        raw.rollback()
                except Exception:  # noqa: BLE001 - a broken connection is simply dropped
                    pass
                try:
                    raw.close()
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------------ users
    def create_user(self, email: str, password: str, *, max_users: int = 1000, plan: str = "free") -> dict:
        e = clean_email(email)
        if p := password_problem(password):
            raise AccountError(p)
        with self._lock, self._db() as db:
            if db.execute("select count(*) as n from users").fetchone()["n"] >= max_users:
                raise AccountError("sign-ups are full right now: try again later")
            if db.execute("select 1 from users where email = ?", (e,)).fetchone():
                raise AccountError("there is already an account with that email: log in instead")
            uid = db.execute("insert into users (email, pw_hash, plan, created) values (?, ?, ?, ?) returning id",
                             (e, hash_password(password), plan, time.time())).fetchone()["id"]  # fmt: skip
        return self.user(uid)

    def user(self, uid: int) -> dict | None:
        with self._db() as db:
            r = db.execute("select id, email, plan, created, disabled from users where id = ?", (uid,)).fetchone()
        return dict(r) if r else None

    def user_by_email(self, email: str) -> dict | None:
        with self._db() as db:
            r = db.execute("select id, email, plan, created, disabled from users where email = ?", ((email or "").strip().lower(),)).fetchone()
        return dict(r) if r else None

    def verify(self, email: str, password: str) -> dict | None:
        """The user if the email + password are right and the account is on, else None (same answer for both)."""
        e = (email or "").strip().lower()
        with self._db() as db:
            r = db.execute("select id, pw_hash, disabled from users where email = ?", (e,)).fetchone()
        if not r:
            check_password(password or "", hash_password("x" * MIN_PASSWORD))  # same time whether the email exists or not
            return None
        if not check_password(password or "", r["pw_hash"]) or r["disabled"]:
            return None
        return self.user(r["id"])

    def set_password(self, uid: int, password: str) -> None:
        if p := password_problem(password):
            raise AccountError(p)
        with self._lock, self._db() as db:
            db.execute("update users set pw_hash = ? where id = ?", (hash_password(password), uid))
            db.execute("delete from sessions where user_id = ?", (uid,))  # signed out everywhere

    def set_plan(self, uid: int, plan: str) -> None:
        with self._lock, self._db() as db:
            db.execute("update users set plan = ? where id = ?", (plan, uid))

    def set_disabled(self, uid: int, disabled: bool) -> None:
        with self._lock, self._db() as db:
            db.execute("update users set disabled = ? where id = ?", (1 if disabled else 0, uid))
            if disabled:
                db.execute("delete from sessions where user_id = ?", (uid,))

    def delete_user(self, uid: int) -> list[dict]:
        """Removes the account, its sessions and job rows; returns the jobs so the caller deletes their files."""
        jobs = self.jobs_of(uid, limit=100000)
        with self._lock, self._db() as db:
            for t in ("sessions", "jobs"):
                db.execute(f"delete from {t} where user_id = ?", (uid,))
            db.execute("delete from users where id = ?", (uid,))
        return jobs

    def users(self) -> list[dict]:
        start = month_start()
        q = ("select u.id, u.email, u.plan, u.created, u.disabled, "
             f"(select count(*) from jobs j where j.user_id = u.id and j.created >= ? and j.status in ({','.join('?' * len(COUNTED))})) as used, "
             "(select coalesce(sum(cost_usd), 0) from jobs j where j.user_id = u.id) as cost_usd "
             "from users u order by u.id")  # fmt: skip
        with self._db() as db:
            return [dict(r) for r in db.execute(q, (start, *COUNTED))]

    def count_users(self) -> int:
        with self._db() as db:
            return db.execute("select count(*) as n from users").fetchone()["n"]

    # ------------------------------------------------------------------ sessions
    def new_session(self, uid: int, days: int = SESSION_DAYS) -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock, self._db() as db:
            db.execute("insert into sessions (token_sha256, user_id, created, expires) values (?, ?, ?, ?)", (_sha(token), uid, now, now + days * 86400))
            db.execute("delete from sessions where expires < ?", (now,))
        return token

    def session_user(self, token: str | None) -> dict | None:
        if not token or len(token) > 200:
            return None
        with self._db() as db:
            r = db.execute("select user_id, expires from sessions where token_sha256 = ?", (_sha(token),)).fetchone()
        if not r or r["expires"] < time.time():
            return None
        u = self.user(r["user_id"])
        return u if u and not u["disabled"] else None

    def end_session(self, token: str | None) -> None:
        if token:
            with self._lock, self._db() as db:
                db.execute("delete from sessions where token_sha256 = ?", (_sha(token),))

    # ------------------------------------------------------------------ jobs
    def used_this_month(self, uid: int, now: float | None = None) -> int:
        with self._db() as db:
            return db.execute(f"select count(*) as n from jobs where user_id = ? and created >= ? and status in ({','.join('?' * len(COUNTED))})",
                              (uid, month_start(now), *COUNTED)).fetchone()["n"]  # fmt: skip

    def add_job(self, uid: int, kind: str, title: str, params: dict, plan: str, priority: int, *, limit: int) -> dict:
        """Queue a video; refuses when the month's videos are used up (checked and added under one lock)."""
        with self._lock, self._db() as db:
            used = db.execute(f"select count(*) as n from jobs where user_id = ? and created >= ? and status in ({','.join('?' * len(COUNTED))})",
                              (uid, month_start(), *COUNTED)).fetchone()["n"]  # fmt: skip
            if used >= limit:
                raise AccountError(f"you have used all {limit} videos of your plan this month")
            if db.execute("select count(*) as n from jobs where user_id = ? and status in ('queued', 'running')", (uid,)).fetchone()["n"] >= 3:
                raise AccountError("you already have 3 videos waiting: wait for one to finish")
            jid = db.execute("insert into jobs (user_id, kind, title, params, plan, priority, status, created) values (?, ?, ?, ?, ?, ?, 'queued', ?) returning id",
                             (uid, kind, title[:120], json.dumps(params), plan, priority, time.time())).fetchone()["id"]  # fmt: skip
        return self.job(jid)

    def job(self, jid: int, uid: int | None = None) -> dict | None:
        """One job; with uid, only if it belongs to that user (so nobody can see another user's video)."""
        with self._db() as db:
            r = (db.execute("select * from jobs where id = ? and user_id = ?", (jid, uid)) if uid is not None
                 else db.execute("select * from jobs where id = ?", (jid,))).fetchone()  # fmt: skip
        if not r:
            return None
        d = dict(r)
        d["params"] = json.loads(d["params"] or "{}")
        return d

    def jobs_of(self, uid: int, limit: int = 100) -> list[dict]:
        with self._db() as db:
            rows = db.execute("select * from jobs where user_id = ? order by id desc limit ?", (uid, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["params"] = json.loads(d["params"] or "{}")
            out.append(d)
        return out

    def queue(self) -> list[dict]:
        """Waiting jobs in the order they will run: priority (config; OWNER 2026-12-10: both plans equal), then oldest first."""
        with self._db() as db:
            return [dict(r) for r in db.execute("select id, user_id, kind, title, plan, priority, created from jobs "
                                                 "where status = 'queued' order by priority, created, id")]  # fmt: skip

    def position(self, jid: int) -> int | None:
        ids = [j["id"] for j in self.queue()]
        return ids.index(jid) + 1 if jid in ids else None

    def next_job(self) -> dict | None:
        q = self.queue()
        return self.job(q[0]["id"]) if q else None

    def update_job(self, jid: int, **fields) -> None:
        allowed = {"status", "started", "finished", "run_id", "video", "error", "note", "cost_usd"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown job fields {bad}")
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self._lock, self._db() as db:
            db.execute(f"update jobs set {sets} where id = ?", (*fields.values(), jid))

    def delete_job(self, jid: int) -> None:
        with self._lock, self._db() as db:
            db.execute("delete from jobs where id = ?", (jid,))

    def all_jobs(self, statuses: tuple[str, ...] | None = None) -> list[dict]:
        with self._db() as db:
            if statuses:
                rows = db.execute(f"select * from jobs where status in ({','.join('?' * len(statuses))})", statuses).fetchall()
            else:
                rows = db.execute("select * from jobs").fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ settings
    def get(self, key: str, default: str = "") -> str:
        with self._db() as db:
            r = db.execute("select value from kv where key = ?", (key,)).fetchone()
        return r["value"] if r else default

    def put(self, key: str, value: str) -> None:
        with self._lock, self._db() as db:
            db.execute("insert into kv (key, value) values (?, ?) on conflict (key) do update set value = excluded.value", (key, value))
