import json
import logging

from fastapi.testclient import TestClient

from warroom_api import auth
from warroom_api.app import create_app
from warroom_api.index import build_index
from conftest import T0, write_data

from datetime import UTC, datetime, timedelta


def ids(resp):
    return [i["id"] for i in resp.json()["items"]]


def test_health_reports_freshness_per_source(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert set(body["sources"]) == {"labs", "reports", "reading", "podcasts", "trending"}
    assert body["sources"]["labs"] == "2026-12-03T09:12:10Z"
    assert body["sources"]["trending"] == "2026-12-03T13:30:00Z"
    assert r.headers["cache-control"] == "private, no-cache"


def test_missing_and_invalid_token_get_401_without_data(env):
    c = TestClient(create_app(env["settings"]))
    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic abc"}):
        r = c.get("/api/v1/search?q=Gemini", headers=headers)
        assert r.status_code == 401
        assert r.json() == {"error": {"code": "unauthorized", "message": "missing or invalid bearer token"}}
        assert "Gemini" not in r.text
    assert c.get("/api/v1/nothing-here").status_code == 401


def test_revoked_token_is_rejected_without_restart(client, env):
    assert client.get("/api/v1/health").status_code == 200
    auth.revoke_token(env["settings"].tokens_path, "muse")
    assert client.get("/api/v1/health").status_code == 401


def test_token_file_holds_only_a_hash(env):
    text = env["settings"].tokens_path.read_text()
    assert env["token"] not in text
    assert oct(env["settings"].tokens_path.stat().st_mode & 0o777) == "0o600"


def test_rate_limit_returns_429_with_retry_after(env):
    settings = type(env["settings"])(env["settings"].index_path, env["settings"].tokens_path, rate_limit=3)
    c = TestClient(create_app(settings))
    c.headers["Authorization"] = f"Bearer {env['token']}"
    assert [c.get("/api/v1/health").status_code for _ in range(3)] == [200, 200, 200]
    r = c.get("/api/v1/health")
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limited"
    assert int(r.headers["retry-after"]) >= 1


def test_search_lab_posts_has_stable_ids_and_original_urls(client):
    r = client.get("/api/v1/search?q=Gemini&source_type=lab_post&limit=5")
    assert r.status_code == 200
    items = r.json()["items"]
    assert [i["id"] for i in items] == ["lab_2026-12-03_google_222"]
    assert items[0]["original_url"] == "https://x.com/GoogleDeepMind/status/222"
    assert items[0]["source_name"] == "Google DeepMind"
    assert "raw_text" not in items[0]
    assert r.json()["total_estimate"] == 1
    assert r.headers["cache-control"] == "private, max-age=300"


def test_search_two_character_chinese_term_uses_substring_match(client):
    r = client.get("/api/v1/search?q=翻譯")
    assert "lab_2026-12-03_google_222" in ids(r)


def test_search_filters(client):
    assert ids(client.get("/api/v1/search?source_type=podcast")) == ["podcast_2026-12-02_tenex"]
    both = client.get("/api/v1/search?source_type=podcast&source_type=reading")
    assert sorted(ids(both)) == ["podcast_2026-12-02_tenex", "reading_how-llms-work-abc"]
    assert ids(client.get("/api/v1/search?source_type=podcast,reading")) == ids(both)
    assert ids(client.get("/api/v1/search?entity=Amazon&source_type=report")) == ["report_2026-12-03_daily"]
    assert ids(client.get("/api/v1/search?tag=open-weights")) == ["report_2026-12-03_daily"]
    only_dec_1 = client.get("/api/v1/search?source_type=lab_post&from=2026-12-01&to=2026-12-01")
    assert ids(only_dec_1) == ["lab_2026-12-01_openai_111"]


def test_search_rejects_bad_input(client):
    cases = {
        "limit=0": "limit must be between 1 and 50",
        "limit=51": "limit must be between 1 and 50",
        "source_type=blog": "source_type must be one of",
        "sort=oldest": "sort must be",
        "from=yesterday": "from must be an ISO date",
        "foo=1": "unknown parameter: foo",
    }
    for qs, text in cases.items():
        r = client.get(f"/api/v1/search?{qs}")
        assert r.status_code == 400, qs
        assert r.json()["error"]["code"] == "invalid_query"
        assert text in r.json()["error"]["message"], qs


def test_search_pagination_walks_every_item_once(client):
    seen, cursor = [], None
    while True:
        url = "/api/v1/search?sort=newest&limit=3" + (f"&cursor={cursor}" if cursor else "")
        body = client.get(url).json()
        seen += [i["id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if not cursor:
            break
    total = client.get("/api/v1/search?limit=1").json()["total_estimate"]
    assert len(seen) == len(set(seen)) == total


def test_search_cursor_goes_stale_after_reindex(client, env):
    cursor = client.get("/api/v1/search?limit=1").json()["next_cursor"]
    build_index(env["data"], env["settings"].index_path, now=T0 + timedelta(hours=1))
    r = client.get(f"/api/v1/search?limit=1&cursor={cursor}")
    assert r.status_code == 400
    assert "stale" in r.json()["error"]["message"]


def test_latest_since_with_offset_and_raw_plus(client):
    """first build keeps each item's own timestamp, so since filters on those."""
    for since in ("2026-12-03T00:00:00%2B08:00", "2026-12-03T00:00:00+08:00"):
        r = client.get(f"/api/v1/latest?since={since}")
        assert r.status_code == 200, since
        got = ids(r)
        assert "report_2026-12-03_daily" in got and "lab_2026-12-03_google_222" in got
        assert "lab_2026-12-01_openai_111" not in got
        assert "report_2026-12-02_daily" not in got


def test_latest_cursor_pagination(client):
    seen, cursor = [], None
    while True:
        body = client.get("/api/v1/latest?limit=4" + (f"&cursor={cursor}" if cursor else "")).json()
        seen += [i["id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) > 8


def test_new_item_takes_build_time_so_it_is_not_missed(client, env):
    """a date-only source for an earlier day must still show up after the previous run."""
    write_data(env["data"], extra_lab=True)
    later = T0 + timedelta(hours=3)
    build_index(env["data"], env["settings"].index_path, now=later)
    since = (T0 + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    got = client.get(f"/api/v1/latest?since={since}").json()["items"]
    assert [i["id"] for i in got] == ["lab_2026-12-04_meta_333"]
    assert got[0]["updated_at"] == later.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert got[0]["published_at"] == "2026-12-04T03:00:00Z"


def test_item_returns_full_text_claims_and_etag(client):
    r = client.get("/api/v1/items/report_2026-12-03_daily")
    assert r.status_code == 200
    item = r.json()
    assert item["raw_text"].startswith("> 原始 digest")
    assert item["original_url"] == "https://latent.space/p/ainews-a/"
    assert item["published_at"] == "2026-12-03T10:02:19Z"
    again = client.get("/api/v1/items/report_2026-12-03_daily", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304
    assert again.headers["cache-control"] == "private, max-age=300"


def test_report_claims_need_a_cited_source(client):
    claims = client.get("/api/v1/items/report_2026-12-03_daily").json()["claims"]
    assert claims == [
        {
            "text": "Amazon 開源 Ergo 模型：Amazon 釋出 1.1T 參數的開放權重模型 Ergo",
            "source_url": "https://example.com/ergo",
            "source_date": "2026-12-03",
        },
        {
            "text": "微軟發表 Freehand：只用單一 Bash 工具",
            "source_url": "https://latent.space/p/ainews-a/",
            "source_date": "2026-12-03",
        },
    ]


def test_labs_digest_claims_link_to_the_post_with_its_date(client):
    item = client.get("/api/v1/items/report_2026-12-03_labs_daily").json()
    assert item["claims"] == [
        {"text": "全球推出主動型 agent「Dots」", "source_url": "https://x.com/OpenAI/status/111", "source_date": "2026-12-01"}
    ]


def test_lab_post_claim_is_the_post_itself(client):
    claim = client.get("/api/v1/items/lab_2026-12-03_google_222").json()["claims"][0]
    assert claim == {
        "text": "Gemini 4 Live is here with live translation.",
        "source_url": "https://x.com/GoogleDeepMind/status/222",
        "source_date": "2026-12-03",
    }


def test_reading_claims_only_for_sections_with_a_url(client):
    item = client.get("/api/v1/items/reading_how-llms-work-abc").json()
    assert item["claims"] == [
        {"text": "Tokens are chunks of text. They are small.", "source_url": "https://example.com/tokens", "source_date": "2026-12-02"}
    ]
    assert item["translations"]["zh"]["title"] == "LLM 如何運作"


def test_podcast_has_transcript_and_trending_has_metrics(client):
    pod = client.get("/api/v1/items/podcast_2026-12-02_tenex").json()
    assert "Swyx: Welcome to the show." in pod["raw_text"]
    assert pod["transcript_url"].endswith("/podcasts/tenex")
    paper = client.get("/api/v1/items/trending_paper_2611.1").json()
    assert paper["metrics"]["hot_rank"] == 1 and paper["metrics"]["likes_rank"] == 3
    assert paper["metrics"]["captured_at"] == "2026-12-03T13:30:00Z"
    arena = client.get("/api/v1/items/trending_arena_text_gemini-4-argon").json()
    assert arena["metrics"]["score"] == 1525 and arena["metrics"]["rank"] == 1


def test_internal_classification_summaries_are_not_served(client):
    assert client.get("/api/v1/items/report_2026-12-03_labs_classify").status_code == 404


def test_item_not_found_is_a_json_error(client):
    r = client.get("/api/v1/items/nope")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_daily_bundle_groups_by_taipei_day(client):
    r = client.get("/api/v1/daily/2026-12-03")
    body = r.json()
    assert body["timezone"] == "Asia/Taipei"
    assert body["counts"]["reports"] == 1 and body["counts"]["labs_digest"] == 1
    assert [i["id"] for i in body["lab_posts"]] == ["lab_2026-12-03_google_222"]
    assert body["reports"][0]["raw_text"]
    assert body["trending"]
    # 2026-12-02T00:00 Taipei is 12-01T16:00Z; the reading item belongs to Taipei's 12-02.
    assert [i["id"] for i in client.get("/api/v1/daily/2026-12-02").json()["reading"]] == ["reading_how-llms-work-abc"]
    assert "raw_text" not in client.get("/api/v1/daily/2026-12-02").json()["podcasts"][0]


def test_daily_validates_date_and_allows_empty_days(client):
    assert client.get("/api/v1/daily/12-03-2026").status_code == 400
    assert client.get("/api/v1/daily/2026-02-30").status_code == 400
    empty = client.get("/api/v1/daily/2030-01-01")
    assert empty.status_code == 200 and sum(empty.json()["counts"].values()) == 0


def test_write_methods_are_forbidden(client):
    r = client.post("/api/v1/search", json={})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "forbidden"


def test_missing_index_is_503_without_leaking_the_path(env):
    env["settings"].index_path.unlink()
    c = TestClient(create_app(env["settings"]))
    c.headers["Authorization"] = f"Bearer {env['token']}"
    r = c.get("/api/v1/health")
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "upstream_unavailable"
    assert str(env["tmp"]) not in r.text


def test_audit_log_has_token_id_but_never_the_token_or_query(client, env, caplog):
    with caplog.at_level(logging.INFO, logger="warroom_api.audit"):
        audit = logging.getLogger("warroom_api.audit")
        audit.propagate = True
        try:
            client.get("/api/v1/search?q=secret-topic&source_type=lab_post")
        finally:
            audit.propagate = False
    lines = [json.loads(r.message) for r in caplog.records if r.name == "warroom_api.audit"]
    assert lines[-1]["token_id"] == "muse"
    assert lines[-1]["path"] == "/api/v1/search"
    assert lines[-1]["status"] == 200 and lines[-1]["result_count"] == 0
    assert env["token"] not in json.dumps(lines)
    assert "secret-topic" not in json.dumps(lines)


def test_audit_log_says_why_auth_failed_without_leaking_the_token(env, caplog):
    c = TestClient(create_app(env["settings"]))
    good, wrong = env["token"], "wr_" + "x" * 43
    cases = [
        ({}, "missing", None),
        ({"Authorization": f"Basic {good}"}, "malformed", None),
        ({"Authorization": "Bearer"}, "malformed", None),
        ({"Authorization": f"Bearer {wrong}"}, "unknown", len(wrong)),
        ({"Authorization": f"Bearer Bearer {good}"}, "unknown", len(f"Bearer {good}")),
        ({"Authorization": f"Bearer {good[:-1]}"}, "unknown", len(good) - 1),
    ]
    audit = logging.getLogger("warroom_api.audit")
    audit.propagate = True
    try:
        with caplog.at_level(logging.INFO, logger="warroom_api.audit"):
            for headers, _, _ in cases:
                assert c.get("/api/v1/health", headers=headers).status_code == 401
            assert c.get("/api/v1/health", headers={"Authorization": f"Bearer {good}"}).status_code == 200
    finally:
        audit.propagate = False
    # Other tests can leave a second capture handler behind, which repeats each record.
    unique = {id(r): r for r in caplog.records if r.name == "warroom_api.audit"}.values()
    lines = [json.loads(r.message) for r in unique]
    assert len(lines) == len(cases) + 1
    for line, (_, reason, length) in zip(lines, cases):
        assert line["auth_failure"] == reason and line.get("token_len") == length
        assert line["token_id"] is None
    assert "auth_failure" not in lines[-1] and lines[-1]["token_id"] == "muse"
    assert good not in json.dumps(lines) and wrong not in json.dumps(lines)


def test_x_api_key_is_accepted_when_authorization_is_absent(env):
    c = TestClient(create_app(env["settings"]))
    assert c.get("/api/v1/health", headers={"X-API-Key": env["token"]}).status_code == 200
    assert c.get("/api/v1/health", headers={"X-API-Key": "wr_" + "x" * 43}).status_code == 401
    # Authorization wins, so a bad placeholder there is not rescued by a good key.
    both = {"Authorization": "Bearer placeholder", "X-API-Key": env["token"]}
    assert c.get("/api/v1/health", headers=both).status_code == 401
    # Query placement is the last resort: header credentials win, and only ?api_key= counts.
    assert c.get(f"/api/v1/health?token={env['token']}").status_code == 401
    assert c.get(f"/api/v1/health?api_key={env['token']}").status_code == 200
    assert c.get(f"/api/v1/search?q=OpenAI&api_key={env['token']}").status_code == 200
    assert c.get("/api/v1/health?api_key=wr_" + "x" * 43).status_code == 401
    both = {"X-API-Key": "wr_" + "x" * 43}
    assert c.get(f"/api/v1/health?api_key={env['token']}", headers=both).status_code == 401


def test_query_token_is_never_written_to_the_audit_log(env, caplog):
    c = TestClient(create_app(env["settings"]))
    audit = logging.getLogger("warroom_api.audit")
    audit.propagate = True
    try:
        with caplog.at_level(logging.INFO, logger="warroom_api.audit"):
            c.get(f"/api/v1/health?api_key={env['token']}")
    finally:
        audit.propagate = False
    text = " ".join(r.message for r in caplog.records if r.name == "warroom_api.audit")
    assert "muse" in text and env["token"] not in text and "api_key" not in text


def test_index_never_contains_unpublished_files(env):
    (env["data"] / "costs.json").write_text(json.dumps({"secret": "x"}))
    (env["data"] / "legacy-content.json").write_text(json.dumps({"2026-01-01": "old body"}))
    build_index(env["data"], env["settings"].index_path, now=T0)
    import sqlite3

    conn = sqlite3.connect(env["settings"].index_path)
    assert conn.execute("SELECT COUNT(*) FROM items WHERE haystack LIKE '%old body%'").fetchone()[0] == 0


def test_claim_clip_cuts_at_a_sentence_end():
    from warroom_api.index import clip

    first = "A fairly long first sentence. " + "word " * 50 + "ends here."
    text = first + " " + "tail " * 120
    assert clip(text) == first
    assert clip("short") == "short"


def test_daily_trending_keeps_only_top_ranks(env, client):
    market = json.loads((env["data"] / "mcpmarket.json").read_text())
    market["servers"] = [
        {"rank": n, "name": f"Server {n}", "description": "d", "category": "", "stars": 1, "url": f"https://mcpmarket.com/server/s{n}"}
        for n in range(1, 9)
    ]
    (env["data"] / "mcpmarket.json").write_text(json.dumps(market))
    build_index(env["data"], env["settings"].index_path, now=T0)
    body = client.get("/api/v1/daily/2026-12-03").json()
    servers = [i for i in body["trending"] if i["source_name"] == "MCP Market"]
    assert sorted(i["metrics"]["rank"] for i in servers) == [1, 2, 3, 4, 5]
    assert body["counts"]["trending"] == len(body["trending"])
    assert client.get("/api/v1/items/trending_mcp-server_s8").status_code == 200


# ---- regressions from the cross-vendor review -------------------------------------------------


def test_concurrent_rebuilds_queue_and_leave_a_valid_index(env):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor

    path = env["settings"].index_path
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda i: build_index(env["data"], path, now=T0 + timedelta(minutes=i)), range(4)))
    assert all(sum(r.values()) > 10 for r in results)
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == sum(results[0].values())
    assert not list(path.parent.glob("*.tmp")) and not list(path.parent.glob("*.tmp-journal"))


def test_unreadable_previous_index_marks_everything_updated_not_old(env, client):
    path = env["settings"].index_path
    path.write_bytes(b"this is not a sqlite file" * 100)
    later = T0 + timedelta(hours=2)
    build_index(env["data"], path, now=later)
    stamp = later.strftime("%Y-%m-%dT%H:%M:%SZ")
    item = client.get("/api/v1/items/lab_2026-12-01_openai_111").json()
    assert item["updated_at"] == stamp  # its own time (12-01) would sit before any client's since


def test_unchanged_trending_snapshot_does_not_flood_latest(env, client):
    board = json.loads((env["data"] / "leaderboard.json").read_text())
    board["updatedAt"] = "2026-12-03T20:30:00Z"  # a scrape rewrites this every run, ranks unchanged
    (env["data"] / "leaderboard.json").write_text(json.dumps(board))
    build_index(env["data"], env["settings"].index_path, now=T0 + timedelta(hours=7))
    since = (T0 + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert ids(client.get(f"/api/v1/latest?since={since}")) == []
    arena = client.get("/api/v1/items/trending_arena_text_gemini-4-argon").json()
    assert arena["metrics"]["captured_at"] == "2026-12-03T20:30:00Z"  # the reader still sees the fresh capture
    board["categories"]["text"][0]["score"] = 1530
    (env["data"] / "leaderboard.json").write_text(json.dumps(board))
    build_index(env["data"], env["settings"].index_path, now=T0 + timedelta(hours=8))
    assert ids(client.get(f"/api/v1/latest?since={since}")) == ["trending_arena_text_gemini-4-argon"]


def test_health_reports_ignores_the_labs_digest(env, client):
    reports = json.loads((env["data"] / "reports.json").read_text())
    (env["data"] / "reports.json").write_text(json.dumps([r for r in reports if r["date"] != "2026-12-03"]))
    build_index(env["data"], env["settings"].index_path, now=T0)
    sources = client.get("/api/v1/health").json()["sources"]
    assert sources["reports"] == "2026-12-02T10:00:00Z"  # not the 12-03 labs digest
    assert sources["labs"] == "2026-12-03T09:12:10Z"


def test_hostile_queries_get_json_400_not_a_500(client):
    for qs in ("q=abc%00def", "from=0001-01-01", "to=9999-12-31T23:59:59-23:59"):
        r = client.get(f"/api/v1/search?{qs}")
        assert r.status_code == 400, qs
        assert r.json()["error"]["code"] == "invalid_query"
    from warroom_api.query import decode_cursor, encode_cursor

    build_id = decode_cursor(client.get("/api/v1/search?limit=1").json()["next_cursor"])["b"]
    for offset in (2**70, 10**9, -1):
        r = client.get(f"/api/v1/search?cursor={encode_cursor({'o': offset, 'b': build_id})}")
        assert r.status_code == 400 and "cursor" in r.json()["error"]["message"], offset


def test_unexpected_errors_are_json_and_audited(env, monkeypatch, caplog):
    import warroom_api.app as app_module

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(app_module.query, "freshness", boom)
    c = TestClient(create_app(env["settings"]), raise_server_exceptions=False)
    c.headers["Authorization"] = f"Bearer {env['token']}"
    audit = logging.getLogger("warroom_api.audit")
    audit.propagate = True
    try:
        with caplog.at_level(logging.INFO, logger="warroom_api.audit"):
            r = c.get("/api/v1/health")
    finally:
        audit.propagate = False
    assert r.status_code == 500 and r.json()["error"]["code"] == "internal_error"
    assert "boom" not in r.text
    assert json.loads(caplog.records[-1].message)["status"] == 500


def test_trailing_slash_is_not_redirected(client):
    r = client.get("/api/v1/health/", follow_redirects=False)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_report_is_filed_under_its_own_date_even_if_created_after_midnight(env, client):
    reports = json.loads((env["data"] / "reports.json").read_text())
    reports[0]["createdAt"] = "2026-12-04T00:30:00"  # a late rerun of the 12-03 report
    (env["data"] / "reports.json").write_text(json.dumps(reports))
    build_index(env["data"], env["settings"].index_path, now=T0)
    assert [i["id"] for i in client.get("/api/v1/daily/2026-12-03").json()["reports"]] == ["report_2026-12-03_daily"]
    assert client.get("/api/v1/daily/2026-12-04").json()["counts"]["reports"] == 0


def test_naive_timestamps_are_read_as_utc_and_chinese_sources_keep_their_language(env, client):
    labs = json.loads((env["data"] / "labs.json").read_text())
    labs["items"][0]["publishedAt"] = "2026-12-03T09:12:10"
    (env["data"] / "labs.json").write_text(json.dumps(labs))
    reading = json.loads((env["data"] / "reading.json").read_text())
    reading["sources"].append({"key": "gmail:explainthis", "name": "ExplainThis", "lang": "zh"})
    reading["items"].append(
        {"id": "zh-post", "source": "gmail:explainthis", "title": "中文文章", "url": "https://x.test/p",
         "date": "2026-12-02", "sections": [], "summary": "中文摘要", "headings": [], "en": {"title": "A post"}}
    )
    (env["data"] / "reading.json").write_text(json.dumps(reading))
    build_index(env["data"], env["settings"].index_path, now=T0)
    assert client.get("/api/v1/items/lab_2026-12-03_google_222").json()["published_at"] == "2026-12-03T09:12:10Z"
    zh = client.get("/api/v1/items/reading_zh-post").json()
    assert zh["language"] == "zh-Hant" and zh["translations"] == {"en": {"title": "A post"}}


def test_empty_or_missing_data_never_replaces_a_good_index(env, tmp_path):
    import pytest

    from warroom_api.index import IndexBuildError

    before = env["settings"].index_path.read_bytes()
    for bad in (tmp_path / "nowhere", tmp_path / "empty"):
        bad.mkdir(exist_ok=True) if bad.name == "empty" else None
        with pytest.raises(IndexBuildError):
            build_index(bad, env["settings"].index_path, now=T0)
    assert env["settings"].index_path.read_bytes() == before
