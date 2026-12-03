"""Normalise the published site data into one SQLite index.

The source is ``src/data/*.json``: exactly what the public site shows, so the
API can never expose a wiki draft, a private note or an internal prompt. The
index is rebuilt after every ``site-data.sh`` run and swapped in atomically.
"""

import fcntl
import hashlib
import json
import os
import re
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

SITE = "https://aiwarroom.bennettlabs.dev"

# Taipei has no DST, so a fixed offset avoids a tzdata dependency on the VPS.
TAIPEI = timezone(timedelta(hours=8))

# Summary periods that are internal classification output, not readable text.
DAILY_REPORT_NAME = "AI War Room daily report"
SKIPPED_PERIODS = {"labs_classify"}
LABS_PERIODS = {"labs_daily", "labs_weekly"}

ARENA_PER_CATEGORY = 20
CLAIM_MAX_CHARS = 400

_REF_GROUP = re.compile(r"\s*[（(]\s*ref-\d+(?:\s*[,，、]\s*ref-\d+)*\s*[)）]")
_REF_NUM = re.compile(r"ref-(\d+)")
_BULLET = re.compile(r"^\s*[-*]\s+\*\*(?P<title>.+?)\*\*\s*[：:]\s*(?P<body>.*)$")
_BOLD_BULLET = re.compile(r"^\s*[-*]\s+\*\*(?P<title>.+?)\*\*")
_POST_LINK = re.compile(r"[（(]\s*\[貼文\]\((?P<url>https?://[^)\s]+)\)\s*[)）]")
_STATUS_ID = re.compile(r"/status/(\d+)")


def iso_utc(moment: datetime) -> str:
    """Format a datetime as second-precision UTC ISO 8601 with a Z suffix."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: str) -> datetime:
    """Parse an ISO timestamp, reading one without an offset as UTC (never host-local time)."""
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def taipei_date(iso: str) -> str:
    """Return the Asia/Taipei calendar date of a UTC ISO timestamp."""
    return datetime.fromisoformat(iso).astimezone(TAIPEI).strftime("%Y-%m-%d")


def from_naive_taipei(value: str) -> str:
    """Convert a naive timestamp written in Taipei time to UTC ISO."""
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TAIPEI)
    return iso_utc(moment)


def from_date_taipei(day: str) -> str:
    """Return the UTC ISO instant at which a Taipei calendar day starts."""
    return iso_utc(datetime.fromisoformat(day).replace(tzinfo=TAIPEI))


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


def first_sentence(text: str) -> str:
    """Return the text up to the first full stop, without citation markers.

    Report bullets put the fact first and the AI War Room commentary after it
    ("在工程意義上…"), so only the first sentence is offered as a claim.
    """
    cleaned = _REF_GROUP.sub("", text).strip()
    head = cleaned.split("。", 1)[0].strip()
    return head[:CLAIM_MAX_CHARS]


def clip(text: str, limit: int = CLAIM_MAX_CHARS) -> str:
    """Shorten English source text at a sentence end instead of mid-word."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = max(text.rfind(". ", 0, limit), text.rfind("\n", 0, limit))
    return text[: cut + 1].strip() if cut > limit // 2 else text[:limit].rstrip()


def _load(data_dir: Path, name: str):
    path = data_dir / name
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _item(**fields) -> dict:
    base = {
        "id": "",
        "source_type": "",
        "source_name": "",
        "title": "",
        "url": SITE,
        "original_url": None,
        "published_at": "",
        "updated_at": "",
        "language": "zh-Hant",
        "summary": "",
        "key_points": [],
        "claims": [],
        "entities": [],
        "tags": [],
        "metrics": {},
        "raw_text": None,
        "transcript_url": None,
        "image_urls": [],
        "translations": {},
        # Calendar day the item is filed under in /daily; defaults to published_at's Taipei date.
        "_day": None,
    }
    base.update(fields)
    if not base["updated_at"]:
        base["updated_at"] = base["published_at"]
    return base


def _translations(en: dict | None, *fields: str, lang: str = "en") -> dict:
    picked = {f: en[f] for f in fields if en and isinstance(en.get(f), str) and en[f]}
    return {lang: picked} if picked else {}


def report_claims(content: str, news_items: list, digest_url: str | None, day: str) -> list:
    """Extract one claim per cited bullet of a daily report.

    A bullet that cites no ref has no verifiable source, so it yields no claim.
    ref-0 is almost always the digest itself, so a more specific cited source
    wins over it.
    """
    claims = []
    for line in content.splitlines():
        match = _BULLET.match(line)
        if not match:
            continue
        refs = [int(n) for n in _REF_NUM.findall(match["body"])]
        urls = [
            news_items[n]["url"]
            for n in refs
            if n < len(news_items) and news_items[n].get("url")
        ]
        if not urls:
            continue
        specific = [u for u in urls if u != digest_url]
        text = first_sentence(f"{match['title']}：{match['body']}")
        claims.append({"text": text, "source_url": (specific or urls)[0], "source_date": day})
    return claims


def _headline_titles(content: str, limit: int = 12) -> list:
    titles = []
    for line in content.splitlines():
        match = _BOLD_BULLET.match(line)
        if match:
            titles.append(match["title"].strip())
        if len(titles) >= limit:
            break
    return titles


def _reports(data_dir: Path) -> list:
    out = []
    for r in _load(data_dir, "reports.json") or []:
        day = r["date"]
        content = r.get("content") or ""
        news = r.get("newsItems") or []
        digest = re.search(r"\[AINews\]\((https?://[^)\s]+)\)", content)
        digest_url = digest.group(1) if digest else (news[0].get("url") if news else None)
        tags = r.get("tags") or {}
        titles = _headline_titles(content)
        created = from_naive_taipei(r.get("createdAt") or f"{day}T00:00:00")
        out.append(
            _item(
                id=f"report_{day}_daily",
                _day=day,
                source_type="report",
                source_name=DAILY_REPORT_NAME,
                title=r["title"],
                url=f"{SITE}/reports/{day}",
                original_url=digest_url,
                published_at=created,
                summary="；".join(titles[:4]),
                key_points=titles,
                claims=report_claims(content, news, digest_url, day),
                entities=[*tags.get("companies", []), *tags.get("models", [])],
                tags=list(tags.get("topics", [])),
                raw_text=content,
                translations=_translations(r.get("en"), "title"),
            )
        )
    return out


def _labs_post_dates(labs: dict | None) -> dict:
    return {i["url"]: i["publishedAt"][:10] for i in (labs or {}).get("items", []) if i.get("url")}


def _summaries(data_dir: Path) -> list:
    post_dates = _labs_post_dates(_load(data_dir, "labs.json"))
    out = []
    for s in _load(data_dir, "summaries.json") or []:
        period = s["period"]
        if period in SKIPPED_PERIODS:
            continue
        content = s.get("content") or ""
        tags = s.get("tags") or {}
        claims = []
        if period in LABS_PERIODS:
            for line in content.splitlines():
                link = _POST_LINK.search(line)
                if not link:
                    continue
                text = first_sentence(_POST_LINK.sub("", line).lstrip("-* ").strip())
                url = link["url"]
                claims.append(
                    {"text": text, "source_url": url, "source_date": post_dates.get(url, s["endDate"])}
                )
        labs_digest = period in LABS_PERIODS
        out.append(
            _item(
                id=f"report_{s['endDate']}_{period}",
                _day=s["endDate"],
                source_type="report",
                source_name="AI War Room labs digest" if labs_digest else "AI War Room industry report",
                title=s["title"],
                url=f"{SITE}/{'labs' if labs_digest else 'trends'}",
                published_at=from_naive_taipei(s.get("createdAt") or f"{s['endDate']}T00:00:00"),
                summary=s["title"],
                key_points=_headline_titles(content),
                claims=claims,
                entities=[*tags.get("companies", []), *tags.get("models", [])],
                tags=[period, *tags.get("topics", [])],
                raw_text=content,
                translations=_translations(s.get("en"), "title"),
            )
        )
    return out


def _labs(data_dir: Path) -> list:
    labs = _load(data_dir, "labs.json") or {}
    names = {l["key"]: l["name"] for l in labs.get("labs", [])}
    out = []
    for p in labs.get("items", []):
        url = p["url"]
        status = _STATUS_ID.search(url)
        suffix = status.group(1) if status else hashlib.sha1(url.encode()).hexdigest()[:10]
        lab = names.get(p["lab"], p["lab"])
        content = p.get("content") or ""
        out.append(
            _item(
                id=f"lab_{p['date']}_{p['lab']}_{suffix}",
                source_type="lab_post",
                source_name=lab,
                title=p["title"],
                url=f"{SITE}/labs",
                original_url=url,
                published_at=iso_utc(parse_utc(p["publishedAt"])),
                summary=p.get("summary") or "",
                claims=(
                    [{"text": clip(content), "source_url": url, "source_date": p["publishedAt"][:10]}]
                    if content
                    else []
                ),
                entities=[lab],
                tags=[p["category"]] if p.get("category") else [],
                raw_text=content or None,
                translations=_translations(p.get("en"), "title", "summary"),
            )
        )
    return out


def _reading(data_dir: Path) -> list:
    reading = _load(data_dir, "reading.json") or {}
    names = {s["key"]: s["name"] for s in reading.get("sources", [])}
    langs = {s["key"]: s.get("lang", "en") for s in reading.get("sources", [])}
    out = []
    for r in reading.get("items", []):
        sections = r.get("sections") or []
        claims = [
            {
                "text": clip(s["summary"]),
                "source_url": s["url"],
                "source_date": r["date"],
            }
            for s in sections
            if s.get("url") and s.get("summary")
        ]
        raw = "\n\n".join(
            f"{s.get('title', '')}\n{s.get('summary', '')}".strip() for s in sections
        )
        out.append(
            _item(
                id=f"reading_{r['id']}",
                source_type="reading",
                source_name=names.get(r["source"], r["source"]),
                title=r["title"],
                url=f"{SITE}/reading/{r['id']}",
                original_url=r.get("url"),
                published_at=from_date_taipei(r["date"]),
                language="zh-Hant" if langs.get(r["source"]) == "zh" else "en",
                summary=r.get("summary") or "",
                key_points=[h for h in (r.get("headings") or []) if h][:12],
                claims=claims,
                raw_text=raw or r.get("summary") or None,
                translations=(
                    _translations(r.get("en"), "title", "summary", lang="en")
                    if langs.get(r["source"]) == "zh"
                    else _translations(r.get("zh"), "title", "summary", lang="zh")
                ),
            )
        )
    return out


def _transcript_text(transcript: list) -> str:
    parts = []
    for section in transcript or []:
        parts.append(f"## {section.get('title', '')}".strip())
        for turn in section.get("turns", []):
            parts.append(f"{turn.get('speaker', '')}: {turn.get('text', '')}".strip())
    return "\n".join(parts)


def _podcasts(data_dir: Path) -> list:
    out = []
    for e in (_load(data_dir, "podcasts.json") or {}).get("episodes", []):
        detail = _load(data_dir, f"podcasts/{e['slug']}.json") or {}
        text = _transcript_text(detail.get("transcript"))
        guests = [g["name"] for g in (e.get("guests") or []) if g.get("name")]
        out.append(
            _item(
                id=f"podcast_{e['date']}_{e['slug']}",
                source_type="podcast",
                source_name=e.get("show") or "Podcast",
                title=e["title"],
                url=f"{SITE}/podcasts/{e['slug']}",
                original_url=e.get("url"),
                published_at=from_date_taipei(e["date"]),
                summary=e.get("one_liner") or "",
                key_points=[t for t in (e.get("topics") or []) if isinstance(t, str)],
                entities=[e.get("show"), *guests] if e.get("show") else guests,
                raw_text=text or None,
                transcript_url=f"{SITE}/podcasts/{e['slug']}" if text else None,
                image_urls=[e["image"]] if e.get("image") else [],
                translations=_translations(
                    {"summary": (e.get("en") or {}).get("one_liner")}, "summary"
                ),
            )
        )
    return out


def _captured(data: dict, fallback: str) -> str:
    stamp = data.get("updatedAt")
    return iso_utc(parse_utc(stamp)) if stamp else fallback


def _trending(data_dir: Path, now: str) -> list:
    out = []

    board = _load(data_dir, "leaderboard.json") or {}
    captured = _captured(board, now)
    labels = board.get("categoryLabels", {})
    for category, rows in (board.get("categories") or {}).items():
        label = labels.get(category, category)
        for row in rows[:ARENA_PER_CATEGORY]:
            model = row["model"]
            out.append(
                _item(
                    id=f"trending_arena_{category}_{slugify(model)}",
                    source_type="trending",
                    source_name="arena.ai leaderboard",
                    title=f"{model} (#{row['rank']} in {label})",
                    url=f"{SITE}/leaderboard",
                    published_at=captured,
                    language="en",
                    summary=f"{model} by {row.get('org', '')} ranks #{row['rank']} in {label} with score {row.get('score')}.",
                    entities=[x for x in (model, row.get("org")) if x],
                    tags=["leaderboard", category],
                    metrics={**{k: v for k, v in row.items() if k != "model"}, "category": category, "captured_at": captured},
                )
            )

    papers = _load(data_dir, "papers.json") or {}
    captured = _captured(papers, now)
    merged: dict = {}
    for kind in ("hot", "likes"):
        for p in papers.get(kind, []):
            entry = merged.setdefault(p["arxivId"], {"paper": p, "ranks": {}})
            entry["ranks"][f"{kind}_rank"] = p["rank"]
    for arxiv_id, entry in merged.items():
        p = entry["paper"]
        out.append(
            _item(
                id=f"trending_paper_{arxiv_id}",
                source_type="trending",
                source_name="alphaXiv trending papers",
                title=p["title"],
                url=f"{SITE}/trending",
                original_url=p.get("url"),
                published_at=captured,
                language="en",
                summary=p.get("summary") or "",
                entities=list(p.get("authors") or []),
                tags=list(p.get("categories") or []),
                metrics={
                    **entry["ranks"],
                    "votes": p.get("votes"),
                    "visits": p.get("visits"),
                    "gh_stars": p.get("ghStars"),
                    "captured_at": captured,
                },
            )
        )

    market = _load(data_dir, "mcpmarket.json") or {}
    captured = _captured(market, now)
    for kind, label in (("servers", "mcp-server"), ("skills", "mcp-skill")):
        for m in market.get(kind, []):
            slug = slugify((m.get("url") or m["name"]).rstrip("/").rsplit("/", 1)[-1])
            out.append(
                _item(
                    id=f"trending_{label}_{slug}",
                    source_type="trending",
                    source_name="MCP Market",
                    title=m["name"],
                    url=f"{SITE}/trending",
                    original_url=m.get("url"),
                    published_at=captured,
                    language="en",
                    summary=m.get("description") or "",
                    tags=[label, *([m["category"]] if m.get("category") else [])],
                    metrics={"rank": m.get("rank"), "stars": m.get("stars"), "captured_at": captured},
                )
            )
    return out


def collect_items(data_dir: Path, now: str) -> list:
    """Return every normalised item with a unique, stable id."""
    items = [
        *_reports(data_dir),
        *_summaries(data_dir),
        *_labs(data_dir),
        *_reading(data_dir),
        *_podcasts(data_dir),
        *_trending(data_dir, now),
    ]
    seen: dict = {}
    for item in items:
        n = seen.get(item["id"], 0)
        seen[item["id"]] = n + 1
        if n:
            item["id"] = f"{item['id']}-{n + 1}"
    return items


def content_hash(item: dict) -> str:
    """Hash what a reader would see change.

    A scrape rewrites every trending snapshot's capture time on each run even when no rank moved, and
    counting that would make all ~190 trending rows look updated and flood /latest every time.
    """
    body = {k: v for k, v in item.items() if k not in ("updated_at", "published_at")}
    if item["source_type"] == "trending":
        body["metrics"] = {k: v for k, v in item["metrics"].items() if k != "captured_at"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE items (
    rowid INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    source_type TEXT NOT NULL,
    source_name TEXT NOT NULL,
    published_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    date_taipei TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    haystack TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX items_updated ON items (updated_at, id);
CREATE INDEX items_published ON items (published_at);
CREATE INDEX items_date ON items (date_taipei);
CREATE INDEX items_type ON items (source_type);
CREATE TABLE item_terms (item_rowid INTEGER NOT NULL, kind TEXT NOT NULL, term TEXT NOT NULL);
CREATE INDEX item_terms_lookup ON item_terms (kind, term);
CREATE VIRTUAL TABLE items_fts USING fts5(title, body, tokenize='trigram');
"""


class IndexBuildError(Exception):
    """The source data is missing or empty, so the index was left untouched."""


_UNREADABLE = object()


def _previous_state(path: Path):
    """Read id -> (hash, first_seen_at, updated_at) from the live index.

    Returns ``{}`` when there is no index yet and ``_UNREADABLE`` when one exists but cannot be read.
    """
    if not path.exists():
        return {}
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            rows = conn.execute("SELECT id, content_hash, first_seen_at, updated_at FROM items")
            return {r[0]: r[1:] for r in rows}
        finally:
            conn.close()
    except sqlite3.Error:
        return _UNREADABLE


def build_index(data_dir: Path, out_path: Path, now: datetime | None = None) -> dict:
    """Rebuild the index at ``out_path`` and swap it in atomically.

    ``updated_at`` has to mean "when the API started serving this version".
    Several sources only carry a date, so their own timestamps would sit
    before a client's previous ``since`` and the item would never show up in
    ``/latest``. Ids the previous index did not hold, and ids whose content
    changed, therefore take the build time. On a first build every item keeps
    its own timestamp instead, so the whole archive does not look new. If an
    index exists but cannot be read, every item counts as changed: repeating
    items is harmless, silently skipping them is not.

    Concurrent runs (the cron and a deploy) queue on a lock file, because two
    writers sharing one temp path swapped a half-written index into service.

    Returns:
        Counts per source type.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path.with_name(out_path.name + ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _build_locked(data_dir, out_path, now)


def _build_locked(data_dir: Path, out_path: Path, now: datetime | None) -> dict:
    stamp = iso_utc(now or datetime.now(UTC))
    previous = _previous_state(out_path)
    unreadable = previous is _UNREADABLE
    if unreadable:
        previous = {}
    first_build = not previous and not unreadable
    if not data_dir.is_dir():
        raise IndexBuildError(f"data directory not found: {data_dir}")
    items = collect_items(data_dir, stamp)
    if not items:
        # A wrong path or a half-written export must not replace a good index with an empty one.
        raise IndexBuildError(f"no items found under {data_dir}; keeping the current index")

    tmp = out_path.with_name(f"{out_path.name}.{os.getpid()}.tmp")
    for stale in (tmp, Path(str(tmp) + "-journal")):
        stale.unlink(missing_ok=True)
    conn = sqlite3.connect(tmp)
    try:
        conn.executescript(SCHEMA)
        counts: dict = {}
        for item in items:
            day = item.pop("_day") or taipei_date(item["published_at"])
            digest = content_hash(item)
            old = previous.get(item["id"])
            if old and old[0] == digest:
                first_seen, updated = old[1], old[2]
            elif first_build:
                first_seen, updated = item["updated_at"], item["updated_at"]
            else:
                first_seen = old[1] if old else stamp
                updated = stamp
            item["updated_at"] = updated
            body = "\n".join(
                [item["summary"], *item["key_points"], item["raw_text"] or ""]
            )
            haystack = "\n".join([item["title"], body, *item["entities"], *item["tags"]]).lower()
            cur = conn.execute(
                "INSERT INTO items (id, source_type, source_name, published_at, updated_at, date_taipei,"
                " content_hash, first_seen_at, haystack, payload) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    item["id"],
                    item["source_type"],
                    item["source_name"],
                    item["published_at"],
                    updated,
                    day,
                    digest,
                    first_seen,
                    haystack,
                    json.dumps(item, ensure_ascii=False),
                ),
            )
            rowid = cur.lastrowid
            conn.execute(
                "INSERT INTO items_fts (rowid, title, body) VALUES (?,?,?)",
                (rowid, item["title"], "\n".join([body, *item["entities"], *item["tags"]])),
            )
            conn.executemany(
                "INSERT INTO item_terms VALUES (?,?,?)",
                [(rowid, "entity", t.lower()) for t in item["entities"]]
                + [(rowid, "tag", t.lower()) for t in item["tags"]],
            )
            counts[item["source_type"]] = counts.get(item["source_type"], 0) + 1
        conn.execute("INSERT INTO meta VALUES ('built_at', ?)", (stamp,))
        conn.execute("INSERT INTO meta VALUES ('build_id', ?)", (hashlib.sha1(stamp.encode()).hexdigest()[:12],))
        conn.commit()
    finally:
        conn.close()
    os.replace(tmp, out_path)
    return counts
