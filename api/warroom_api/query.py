"""Query helpers over the read-only index."""

import base64
import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .index import DAILY_REPORT_NAME, TAIPEI, iso_utc

SOURCE_TYPES = ("report", "reading", "podcast", "trending", "lab_post")
# /health names sources by section of the site, not by item type.
HEALTH_NAMES = {
    "lab_post": "labs",
    "report": "reports",
    "reading": "reading",
    "podcast": "podcasts",
    "trending": "trending",
}


class QueryError(Exception):
    """A client-side problem with the query; carries an invalid_query message."""


class IndexUnavailable(Exception):
    """The index file is missing or unreadable."""


def open_index(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise IndexUnavailable(f"index not found: {path}")
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.execute("SELECT 1 FROM meta LIMIT 1")
    except sqlite3.Error as exc:
        raise IndexUnavailable(f"index unreadable: {exc}") from exc
    return conn


def parse_moment(value: str, name: str, end_of_day: bool = False) -> str:
    """Parse an ISO date or datetime into a UTC ISO string.

    A bare date means that Asia/Taipei day. A datetime without an offset is
    read as Taipei time too, matching the daily bundles. Query strings turn
    a raw ``+`` into a space, so ``T00:00:00 08:00`` is repaired.
    """
    text = value.strip()
    text = re.sub(r"(\d{2}:\d{2}(?::\d{2})?)\s(\d{2}:\d{2})$", r"\1+\2", text)
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            moment = datetime.fromisoformat(text).replace(tzinfo=TAIPEI)
            if end_of_day:
                moment += timedelta(days=1) - timedelta(seconds=1)
        else:
            moment = datetime.fromisoformat(text)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=TAIPEI)
        return iso_utc(moment.astimezone(UTC))
    except (ValueError, OverflowError) as exc:
        # OverflowError: year 0001 minus the Taipei offset falls off the calendar.
        raise QueryError(f"{name} must be an ISO date or datetime") from exc


def encode_cursor(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> dict:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded))
        if not isinstance(data, dict):
            raise ValueError
        return data
    except ValueError as exc:
        raise QueryError("cursor is not valid") from exc


def _terms(q: str) -> list:
    if "\x00" in q:
        raise QueryError("q must not contain NUL characters")
    return [t for t in re.split(r"\s+", q.strip().lower()) if t]


def _term_filter(kind: str, values: list, params: list) -> str:
    marks = ",".join("?" * len(values))
    params.extend(v.lower() for v in values)
    return (
        "items.rowid IN (SELECT item_rowid FROM item_terms"
        f" WHERE kind = '{kind}' AND term IN ({marks}))"
    )


def search_items(
    conn: sqlite3.Connection,
    *,
    q: str | None,
    types: list,
    since: str | None,
    until: str | None,
    tags: list,
    entities: list,
    sort: str,
    limit: int,
    offset: int,
) -> tuple[list, int]:
    """Return (payload rows, total matches) for /search.

    Terms of three or more characters go through the trigram FTS index and
    are ranked by bm25. Trigram cannot match one- or two-character terms, and
    Chinese words are often two characters, so any short term sends the whole
    query to a substring scan, which is newest-first.
    """
    where, params, join = [], [], ""
    order = "items.published_at DESC, items.id"
    terms = _terms(q) if q else []
    if terms:
        if all(len(t) >= 3 for t in terms):
            match = " AND ".join('"' + t.replace('"', '""') + '"' for t in terms)
            join = "JOIN items_fts ON items_fts.rowid = items.rowid"
            where.append("items_fts MATCH ?")
            params.append(match)
            if sort == "relevance":
                order = "bm25(items_fts, 5.0, 1.0), items.published_at DESC"
        else:
            for t in terms:
                where.append("items.haystack LIKE ? ESCAPE '\\'")
                params.append("%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    if types:
        where.append(f"items.source_type IN ({','.join('?' * len(types))})")
        params.extend(types)
    if since:
        where.append("items.published_at >= ?")
        params.append(since)
    if until:
        where.append("items.published_at <= ?")
        params.append(until)
    if tags:
        where.append(_term_filter("tag", tags, params))
    if entities:
        where.append(_term_filter("entity", entities, params))
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    try:
        total = conn.execute(f"SELECT COUNT(*) FROM items {join} {clause}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT items.payload FROM items {join} {clause} ORDER BY {order} LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
    except (sqlite3.OperationalError, OverflowError) as exc:
        raise QueryError("the search expression could not be evaluated") from exc
    return [json.loads(r[0]) for r in rows], total


def latest_items(
    conn: sqlite3.Connection,
    *,
    types: list,
    since: str | None,
    limit: int,
    after: tuple | None,
) -> list:
    """Return items by updated_at, newest first, after a keyset position."""
    where, params = [], []
    if types:
        where.append(f"source_type IN ({','.join('?' * len(types))})")
        params.extend(types)
    if since:
        where.append("updated_at > ?")
        params.append(since)
    if after:
        where.append("(updated_at < ? OR (updated_at = ? AND id > ?))")
        params.extend([after[0], after[0], after[1]])
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    rows = conn.execute(
        f"SELECT payload FROM items {clause} ORDER BY updated_at DESC, id LIMIT ?",
        [*params, limit + 1],
    ).fetchall()
    return [json.loads(r[0]) for r in rows]


def get_item(conn: sqlite3.Connection, item_id: str):
    row = conn.execute(
        "SELECT payload, content_hash, updated_at FROM items WHERE id = ?", (item_id,)
    ).fetchone()
    if not row:
        return None
    return json.loads(row[0]), row[1] + row[2]


def daily_items(conn: sqlite3.Connection, day: str) -> list:
    rows = conn.execute(
        "SELECT payload FROM items WHERE date_taipei = ? ORDER BY published_at DESC, id", (day,)
    ).fetchall()
    return [json.loads(r[0]) for r in rows]


def freshness(conn: sqlite3.Connection) -> dict:
    out = {"sources": {}, "latest_item_at": None}
    for source_type, name in HEALTH_NAMES.items():
        # "reports" means the daily report: the labs digest lands at 17:30, hours before it, and a week-old
        # roll-up would otherwise make a client think today's report is already out.
        extra = " AND source_name = ?" if source_type == "report" else ""
        args = (source_type, DAILY_REPORT_NAME) if extra else (source_type,)
        row = conn.execute(
            f"SELECT MAX(published_at) FROM items WHERE source_type = ?{extra}", args
        ).fetchone()
        out["sources"][name] = row[0]
    row = conn.execute("SELECT MAX(updated_at) FROM items").fetchone()
    out["latest_item_at"] = row[0]
    meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    out["index_built_at"] = meta.get("built_at")
    out["build_id"] = meta.get("build_id")
    out["item_count"] = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    return out
