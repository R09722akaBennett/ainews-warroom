"""HTTP layer: auth, rate limit, audit and the five read endpoints."""

import hashlib
import json
import logging
import re
import sys
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import query
from .auth import RateLimiter, TokenStore
from .config import Settings
from .query import QueryError, IndexUnavailable

PREFIX = "/api/v1"
CACHE_CONTROL = "private, max-age=300"
MAX_LIMIT = 50
# A day's trending snapshot is ~100 rows; the bundle keeps each list's top few.
DAILY_TRENDING_RANK = 5
DEFAULT_LIMIT = 20
MAX_OFFSET = 1_000_000

audit_log = logging.getLogger("warroom_api.audit")


def _setup_audit() -> None:
    if audit_log.handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    audit_log.addHandler(handler)
    audit_log.setLevel(logging.INFO)
    audit_log.propagate = False


def error(status: int, code: str, message: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message}}, status_code=status, headers=headers
    )


def _bearer(request: Request) -> tuple[str | None, str | None]:
    """Return (token, failure); failure is "missing" or "malformed" when there is no usable token."""
    header = request.headers.get("authorization", "")
    if not header.strip():
        # Some connector platforms swap a placeholder into the Authorization header and never replace it, so
        # a client can send the same token in X-API-Key instead. Authorization wins when both are present.
        key = request.headers.get("x-api-key", "").strip()
        if not key:
            # Last resort for connectors that can only place a credential in the query string. The URL then
            # shows up in Cloudflare's request logs, so a client should use a token of its own for this.
            key = request.query_params.get("api_key", "").strip()
        return (key, None) if key else (None, "missing")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None, "malformed"
    return token.strip(), None


def _only_params(request: Request, allowed: set) -> None:
    unknown = sorted(set(request.query_params) - allowed - {"api_key"})
    if unknown:
        raise QueryError(
            f"unknown parameter: {', '.join(unknown)} (allowed: {', '.join(sorted(allowed))})"
        )


def _limit(request: Request) -> int:
    raw = request.query_params.get("limit")
    if raw is None:
        return DEFAULT_LIMIT
    if not re.fullmatch(r"\d+", raw) or not 1 <= int(raw) <= MAX_LIMIT:
        raise QueryError(f"limit must be between 1 and {MAX_LIMIT}")
    return int(raw)


def _types(request: Request) -> list:
    values = []
    for raw in request.query_params.getlist("source_type"):
        values.extend(v for v in raw.split(",") if v)
    bad = [v for v in values if v not in query.SOURCE_TYPES]
    if bad:
        raise QueryError(
            f"source_type must be one of: {', '.join(query.SOURCE_TYPES)} (got {bad[0]})"
        )
    return values


def _list_param(request: Request, name: str) -> list:
    return [v for v in request.query_params.getlist(name) if v.strip()]


def _brief(item: dict) -> dict:
    """Drop the heavy body; lists point at /items/{id} for the full text."""
    return {k: v for k, v in item.items() if k != "raw_text"}


def _etag_response(request: Request, payload, *, etag: str | None = None, cache: str = CACHE_CONTROL):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    tag = '"' + (etag or hashlib.sha256(body).hexdigest()[:32]) + '"'
    headers = {"ETag": tag, "Cache-Control": cache}
    candidates = [c.strip().removeprefix("W/") for c in request.headers.get("if-none-match", "").split(",")]
    if tag in candidates or "*" in candidates:
        return Response(status_code=304, headers=headers)
    request.state.result_count = _count(payload)
    return Response(body, media_type="application/json", headers=headers)


def _count(payload) -> int:
    if "items" in payload:
        return len(payload["items"])
    if "counts" in payload:
        return sum(payload["counts"].values())
    return 1


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    _setup_audit()
    store = TokenStore(settings.tokens_path)
    limiter = RateLimiter(limit=settings.rate_limit)
    # redirect_slashes off: behind the tunnel the redirect would name http://warroom-origin... to the client.
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        request.state.result_count = None
        token_id = None
        failure = token_len = None
        token, failure = _bearer(request)
        if token is not None:
            token_id = store.authenticate(token)
            if token_id is None:
                # The length alone tells a truncated paste or a doubled "Bearer " prefix from a wrong value.
                failure, token_len = "unknown", len(token)
        if token_id is None:
            response = error(
                401, "unauthorized", "missing or invalid bearer token",
                {"WWW-Authenticate": "Bearer"},
            )
        else:
            wait = limiter.check(token_id)
            if wait:
                response = error(
                    429, "rate_limited", f"more than {limiter.limit} requests per minute",
                    {"Retry-After": str(wait)},
                )
            else:
                try:
                    response = await call_next(request)
                except Exception as exc:  # noqa: BLE001 - last resort, must still answer in JSON and be audited
                    print(f"unhandled {type(exc).__name__}: {exc}", file=sys.stderr)
                    response = error(500, "internal_error", "unexpected server error")
        # Never log the Authorization header or the query string.
        entry = {
            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "token_id": token_id,
            "method": request.method,
            "path": request.url.path,
            "status": response.status_code,
            "result_count": getattr(request.state, "result_count", None),
        }
        if failure:
            entry["auth_failure"] = failure
            if token_len is not None:
                entry["token_len"] = token_len
        audit_log.info(json.dumps(entry))
        return response

    @app.exception_handler(QueryError)
    async def _query_error(request, exc):
        return error(400, "invalid_query", str(exc))

    @app.exception_handler(IndexUnavailable)
    async def _unavailable(request, exc):
        # The detail names a server path, so it goes to the log, not the client.
        print(f"index unavailable: {exc}", file=sys.stderr)
        return error(503, "upstream_unavailable", "the data index is not available yet")

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request, exc):
        if exc.status_code == 404:
            return error(404, "not_found", "no such endpoint")
        if exc.status_code == 405:
            return error(403, "forbidden", "this API is read-only")
        return error(exc.status_code, "invalid_query", str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def _validation(request, exc):
        return error(400, "invalid_query", "invalid request")

    def conn():
        return query.open_index(settings.index_path)

    @app.get(f"{PREFIX}/health")
    def health(request: Request):
        c = conn()
        try:
            data = query.freshness(c)
        finally:
            c.close()
        payload = {
            "ok": True,
            "latest_item_at": data["latest_item_at"],
            "sources": data["sources"],
            "index_built_at": data["index_built_at"],
            "item_count": data["item_count"],
        }
        return _etag_response(request, payload, cache="private, no-cache")

    @app.get(f"{PREFIX}/search")
    def search(request: Request):
        _only_params(request, {"q", "source_type", "from", "to", "tag", "entity", "limit", "cursor", "sort"})
        limit = _limit(request)
        sort = request.query_params.get("sort", "relevance")
        if sort not in ("relevance", "newest"):
            raise QueryError("sort must be relevance or newest")
        since = request.query_params.get("from")
        until = request.query_params.get("to")
        since = query.parse_moment(since, "from") if since else None
        until = query.parse_moment(until, "to", end_of_day=True) if until else None
        c = conn()
        try:
            offset = 0
            cursor = request.query_params.get("cursor")
            if cursor:
                data = query.decode_cursor(cursor)
                current = query.freshness(c)["build_id"]
                offset = data.get("o")
                if data.get("b") != current or not isinstance(offset, int) or not 0 <= offset <= MAX_OFFSET:
                    raise QueryError("cursor is stale or invalid; repeat the search without it")
            items, total = query.search_items(
                c,
                q=request.query_params.get("q"),
                types=_types(request),
                since=since,
                until=until,
                tags=_list_param(request, "tag"),
                entities=_list_param(request, "entity"),
                sort=sort,
                limit=limit,
                offset=offset,
            )
            build_id = query.freshness(c)["build_id"]
        finally:
            c.close()
        more = offset + len(items) < total
        payload = {
            "items": [_brief(i) for i in items],
            "next_cursor": query.encode_cursor({"o": offset + len(items), "b": build_id}) if more else None,
            "total_estimate": total,
        }
        return _etag_response(request, payload)

    @app.get(f"{PREFIX}/latest")
    def latest(request: Request):
        _only_params(request, {"source_type", "since", "limit", "cursor"})
        limit = _limit(request)
        since = request.query_params.get("since")
        since = query.parse_moment(since, "since") if since else None
        after = None
        cursor = request.query_params.get("cursor")
        if cursor:
            data = query.decode_cursor(cursor)
            if not isinstance(data.get("u"), str) or not isinstance(data.get("i"), str):
                raise QueryError("cursor is not valid")
            after = (data["u"], data["i"])
        c = conn()
        try:
            rows = query.latest_items(c, types=_types(request), since=since, limit=limit, after=after)
        finally:
            c.close()
        page = rows[:limit]
        nxt = None
        if len(rows) > limit and page:
            nxt = query.encode_cursor({"u": page[-1]["updated_at"], "i": page[-1]["id"]})
        return _etag_response(request, {"items": [_brief(i) for i in page], "next_cursor": nxt})

    @app.get(f"{PREFIX}/items/{{item_id:path}}")
    def item(item_id: str, request: Request):
        _only_params(request, set())
        c = conn()
        try:
            found = query.get_item(c, item_id)
        finally:
            c.close()
        if not found:
            return error(404, "not_found", f"no item with id {item_id}")
        payload, version = found
        return _etag_response(request, payload, etag=hashlib.sha256(version.encode()).hexdigest()[:32])

    @app.get(f"{PREFIX}/daily/{{day}}")
    def daily(day: str, request: Request):
        _only_params(request, set())
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise QueryError("date must be YYYY-MM-DD")
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except ValueError as exc:
            raise QueryError("date is not a real calendar date") from exc
        c = conn()
        try:
            rows = query.daily_items(c, day)
        finally:
            c.close()
        groups = {
            "labs_digest": [], "reports": [], "lab_posts": [], "reading": [], "podcasts": [], "trending": [],
        }
        for row in rows:
            kind = row["source_type"]
            if kind == "report":
                digest = "labs_daily" in row["tags"] or "labs_weekly" in row["tags"]
                key = "labs_digest" if digest else "reports"
            else:
                key = {"lab_post": "lab_posts", "reading": "reading", "podcast": "podcasts", "trending": "trending"}[kind]
            if kind == "trending":
                ranks = [row["metrics"].get(k) for k in ("rank", "hot_rank", "likes_rank")]
                if min([r for r in ranks if r] or [DAILY_TRENDING_RANK + 1]) > DAILY_TRENDING_RANK:
                    continue
            # Transcripts run to hundreds of KB; /items/{id} serves them.
            groups[key].append(_brief(row) if kind == "podcast" else row)
        payload = {
            "date": day,
            "timezone": "Asia/Taipei",
            "counts": {k: len(v) for k, v in groups.items()},
            **groups,
        }
        return _etag_response(request, payload)

    return app
