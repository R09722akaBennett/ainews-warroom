import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from warroom_api import auth
from warroom_api.app import create_app
from warroom_api.config import Settings
from warroom_api.index import build_index

REPORT = """> 原始 digest：[AINews](https://latent.space/p/ainews-a/) · [TLDR AI](https://tldr.tech/ai/2026-12-02)

## 今日頭條

- **Amazon 開源 Ergo 模型**：Amazon 釋出 1.1T 參數的開放權重模型 Ergo (ref-0, ref-1)。在工程意義上，這很重要。
- **沒有來源的一則**：這一則沒有引用任何 ref。

## 工程與研究動態

**Agent 架構**
- **微軟發表 Freehand**：只用單一 Bash 工具 (ref-0)。
"""

LABS_DAILY = """**OpenAI**
- 全球推出主動型 agent「Dots」（[貼文](https://x.com/OpenAI/status/111)）。
- 這一行沒有貼文連結。
"""


def write_data(data_dir: Path, extra_lab: bool = False) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "podcasts").mkdir(exist_ok=True)
    reports = [
        {
            "date": "2026-12-03",
            "title": "AI 昨日重點（美國 12/2）",
            "content": REPORT,
            "newsItems": [
                {"url": "https://latent.space/p/ainews-a/", "title": "digest", "source": "smol.ai"},
                {"url": "https://example.com/ergo", "title": "Ergo", "source": "x"},
            ],
            "createdAt": "2026-12-03T18:02:19",
            "origin": "wiki",
            "tags": {"companies": ["amazon"], "models": ["ergo"], "topics": ["open-weights"]},
            "en": {"title": "Yesterday's AI Highlights", "content": "..."},
        },
        {
            "date": "2026-12-02",
            "title": "AI 昨日重點（美國 12/1）",
            "content": "## 今日頭條\n\n- **舊的一則**：內容 (ref-0)。\n",
            "newsItems": [{"url": "https://latent.space/p/ainews-b/", "title": "d", "source": "smol.ai"}],
            "createdAt": "2026-12-02T18:00:00",
            "tags": {"companies": ["openai"], "models": [], "topics": []},
        },
    ]
    (data_dir / "reports.json").write_text(json.dumps(reports), encoding="utf-8")
    summaries = [
        {
            "period": "labs_daily", "startDate": "2026-12-03", "endDate": "2026-12-03",
            "title": "今日前沿實驗室 2026-12-03", "content": LABS_DAILY,
            "createdAt": "2026-12-03T17:40:00", "tags": {"companies": [], "models": [], "topics": []},
        },
        {
            "period": "labs_classify", "startDate": "2026-12-03", "endDate": "2026-12-03",
            "title": "internal", "content": "x", "createdAt": "2026-12-03T17:40:00",
        },
        {
            "period": "raw_weekly", "startDate": "2026-11-23", "endDate": "2026-11-29",
            "title": "第 48 週產業總覽", "content": "## 重大發布\n\n*   **Claude 新模型**：內容。\n",
            "createdAt": "2026-11-30T09:00:00", "tags": {"companies": ["anthropic"], "models": [], "topics": []},
        },
    ]
    (data_dir / "summaries.json").write_text(json.dumps(summaries), encoding="utf-8")
    posts = [
        {
            "date": "2026-12-03", "lab": "google", "title": "Gemini 4 Live",
            "url": "https://x.com/GoogleDeepMind/status/222",
            "source": "X @GoogleDeepMind", "publishedAt": "2026-12-03T09:12:10.000Z",
            "category": "product", "summary": "Gemini 4 Live 與即時翻譯上線。",
            "content": "Gemini 4 Live is here with live translation.", "aliases": [],
            "en": {"summary": "Gemini 4 Live launches."},
        },
        {
            "date": "2026-12-01", "lab": "openai", "title": "Dots rollout",
            "url": "https://x.com/OpenAI/status/111", "source": "X @OpenAI",
            "publishedAt": "2026-12-01T01:00:00.000Z", "category": "product",
            "summary": "OpenAI 推出 Dots。", "content": "Dots is rolling out.", "aliases": [],
        },
    ]
    if extra_lab:
        posts.append(
            {
                "date": "2026-12-04", "lab": "meta", "title": "Llama news",
                "url": "https://x.com/AIatMeta/status/333", "source": "X @AIatMeta",
                "publishedAt": "2026-12-04T03:00:00.000Z", "category": "model",
                "summary": "Meta 釋出新模型。", "content": "New Llama.", "aliases": [],
            }
        )
    labs = {
        "updatedAt": "2026-12-03T13:30:00Z",
        "labs": [
            {"key": "google", "name": "Google DeepMind"},
            {"key": "openai", "name": "OpenAI"},
            {"key": "meta", "name": "Meta AI"},
        ],
        "items": posts,
    }
    (data_dir / "labs.json").write_text(json.dumps(labs), encoding="utf-8")
    reading = {
        "sources": [{"key": "gmail:bytebytego", "name": "ByteByteGo", "lang": "en"}],
        "items": [
            {
                "id": "how-llms-work-abc", "source": "gmail:bytebytego", "title": "How LLMs Work",
                "url": "https://blog.bytebytego.com/p/how-llms-work", "date": "2026-12-02",
                "sections": [
                    {"title": "Tokens", "summary": "Tokens are chunks of text. They are small.", "url": "https://example.com/tokens"},
                    {"title": "No link", "summary": "Section without a url."},
                ],
                "summary": "A tour of how large language models work.",
                "headings": ["Tokens", "No link"],
                "zh": {"title": "LLM 如何運作", "summary": "大型語言模型導覽。"},
            }
        ],
    }
    (data_dir / "reading.json").write_text(json.dumps(reading), encoding="utf-8")
    pods = {
        "episodes": [
            {
                "slug": "tenex", "show": "Latent Space", "title": "How Tenex Builds",
                "date": "2026-12-02", "url": "https://www.latent.space/p/tenex",
                "one_liner": "Tenex 談 AI 原生開發。", "topics": ["agents"],
                "guests": [{"name": "Alex Lieberman"}], "image": "https://img.example.com/t.png",
            }
        ]
    }
    (data_dir / "podcasts.json").write_text(json.dumps(pods), encoding="utf-8")
    transcript = [{"title": "Intro", "turns": [{"speaker": "Swyx", "text": "Welcome to the show."}]}]
    (data_dir / "podcasts/tenex.json").write_text(json.dumps({"transcript": transcript}), encoding="utf-8")
    board = {
        "updatedAt": "2026-12-03T13:30:00Z",
        "categoryLabels": {"text": "Text"},
        "categories": {"text": [{"rank": 1, "model": "gemini-4-argon", "org": "Google", "score": 1525, "votes": 99}]},
    }
    (data_dir / "leaderboard.json").write_text(json.dumps(board), encoding="utf-8")
    papers = {
        "updatedAt": "2026-12-03T13:30:00Z",
        "hot": [{"rank": 1, "arxivId": "2611.1", "title": "Platonic Reasoning", "summary": "A paper.", "authors": ["A"], "votes": 5, "visits": 9, "ghStars": 0, "categories": ["cs.AI"], "url": "https://arxiv.org/abs/2611.1"}],
        "likes": [{"rank": 3, "arxivId": "2611.1", "title": "Platonic Reasoning", "summary": "A paper.", "authors": ["A"], "votes": 5, "visits": 9, "ghStars": 0, "categories": ["cs.AI"], "url": "https://arxiv.org/abs/2611.1"}],
    }
    (data_dir / "papers.json").write_text(json.dumps(papers), encoding="utf-8")
    market = {
        "updatedAt": "2026-12-03T13:30:00Z",
        "servers": [{"rank": 1, "name": "Reverse Engineer", "description": "Inspect apps.", "category": "", "stars": 10, "url": "https://mcpmarket.com/server/reverse-engineer"}],
        "skills": [],
    }
    (data_dir / "mcpmarket.json").write_text(json.dumps(market), encoding="utf-8")


T0 = datetime(2026, 12, 3, 14, 0, tzinfo=UTC)


@pytest.fixture
def env(tmp_path):
    data = tmp_path / "data"
    write_data(data)
    settings = Settings(index_path=tmp_path / "state/index.sqlite", tokens_path=tmp_path / "cfg/tokens.json", rate_limit=60)
    build_index(data, settings.index_path, now=T0)
    token = auth.create_token(settings.tokens_path, "muse")
    return {"data": data, "settings": settings, "token": token, "tmp": tmp_path}


@pytest.fixture
def client(env):
    c = TestClient(create_app(env["settings"]))
    c.headers["Authorization"] = f"Bearer {env['token']}"
    return c
