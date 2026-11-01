from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from ainews import discovery


def hit(object_id, title, url, points, created=1791500000):
    return {"objectID": object_id, "title": title, "url": url, "points": points, "created_at_i": created}


@pytest.mark.parametrize(
    "title, url, expected",
    [
        ("Show HN: A local LLM runner in Rust", "https://github.com/a/b", True),
        ("OpenAI fires three safety researchers", "https://techcrunch.com/x", True),
        ("Let your AI agents paint arrows on your screen", "https://github.com/a/b", True),
        ("Self-Retrospection Distillation", "https://arxiv.org/abs/2610.08077", True),
        ("Germany turns coal mines into an artificial wetland", "https://timesofindia.com/x", False),
        ("A faster SQLite backup tool", "https://github.com/a/b", False),
        ("The maintainer of curl on burnout", "https://daniel.haxx.se/blog", False),
        ("A philosophy of phishing defense", "https://blog.example.com/x", False),
        ("Phi-5 mini beats larger models", "https://example.com/phi5", True),
        ("A faster SQLite backup tool", "https://WWW.HuggingFace.co/a", True),
        ("A faster SQLite backup tool", "https://blog.anthropic.com/a", True),
        ("A faster SQLite backup tool", "https://notanthropic.com/a", False),
    ],
)
def test_is_ai_story(title, url, expected):
    assert discovery.is_ai_story(title, url) is expected


def test_hacker_news_stories_keeps_linked_ai_stories_by_points():
    payload = {"hits": [
        hit("1", "A faster SQLite backup tool", "https://github.com/a/sqlite", 500),
        hit("2", "Qwen4 runs on a phone", "https://github.com/q/qwen4", 150),
        hit("3", "Ask HN: what LLM do you use?", None, 900),
        hit("4", "Claude Code tips from the team", "https://claude.com/blog/tips", 300),
    ]}
    stories = discovery.hacker_news_stories(payload, 8)
    titles = []
    for story in stories:
        titles.append(story["title"])
    assert titles == ["Claude Code tips from the team", "Qwen4 runs on a phone"]
    assert stories[0]["url"] == "https://news.ycombinator.com/item?id=4"
    assert stories[0]["source_urls"] == ["https://claude.com/blog/tips"]
    assert stories[0]["note"] == "300 points"
    assert stories[0]["slug"] == "hn-4-claude-code-tips-from-the-team"
    assert stories[0]["published"] == datetime.fromtimestamp(1791500000, tz=timezone.utc)


def test_hacker_news_stories_skips_hits_without_a_title_or_that_are_not_objects():
    payload = {"hits": [
        hit("1", None, "https://github.com/a/llm", 500),
        hit("2", "", "https://github.com/a/llm2", 400),
        "not an object",
        None,
        hit("3", "Qwen4 runs on a phone", "https://github.com/q/qwen4", 150),
    ]}
    stories = discovery.hacker_news_stories(payload, 8)
    assert len(stories) == 1
    assert stories[0]["title"] == "Qwen4 runs on a phone"


def test_hacker_news_stories_caps_the_count():
    payload = {"hits": []}
    for number in range(12):
        payload["hits"].append(hit(str(number), f"LLM story {number}", f"https://e.com/{number}", 100 + number))
    assert len(discovery.hacker_news_stories(payload, 8)) == 8


def test_hacker_news_search_url_covers_the_window():
    now = datetime(2026, 10, 9, 4, 17, tzinfo=timezone.utc)
    url = discovery.hacker_news_search_url(now, 48)
    assert f"created_at_i>{int(now.timestamp()) - 48 * 3600}" in url
    assert "points>=100" in url


def test_daily_paper_stories_takes_the_most_upvoted_above_the_floor():
    payload = [
        {"paper": {"id": "2610.00001", "title": "Low\n  votes", "upvotes": 3, "publishedAt": "2026-10-06T10:00:00.000Z"}},
        {"paper": {"id": "2610.08077", "title": "Self-Retrospection\n Distillation", "upvotes": 126, "publishedAt": "2026-10-05T17:00:00.000Z"}},
        {"paper": {"id": "2610.09823", "title": "UltraText Bench", "upvotes": 110, "publishedAt": "2026-10-06T08:00:00.000Z"}},
    ]
    stories = discovery.daily_paper_stories(payload, 5)
    assert len(stories) == 2
    assert stories[0]["title"] == "Self-Retrospection Distillation"
    assert stories[0]["url"] == "https://huggingface.co/papers/2610.08077"
    assert stories[0]["source_urls"] == ["https://arxiv.org/abs/2610.08077"]
    assert stories[0]["published"].date() == date(2026, 10, 5)
    assert stories[0]["slug"] == "paper-2610-08077-self-retrospection-distillation"


def test_daily_paper_stories_skips_entries_that_are_not_objects():
    payload = [
        "not an object",
        None,
        {"paper": "not an object"},
        {"paper": {"id": "2610.08077", "title": "Self-Retrospection Distillation", "upvotes": 126, "publishedAt": "2026-10-05T17:00:00.000Z"}},
    ]
    stories = discovery.daily_paper_stories(payload, 5)
    assert len(stories) == 1
    assert stories[0]["url"] == "https://huggingface.co/papers/2610.08077"


def test_daily_paper_stories_of_an_unexpected_payload_is_empty():
    assert discovery.daily_paper_stories({"error": "rate limited"}, 5) == []


TELEGRAM_PAGE = (Path(__file__).parent / "fixtures" / "telegram_preview.html").read_text(encoding="utf-8")
TELEGRAM_NOW = datetime(2026, 10, 14, 0, 0, tzinfo=timezone.utc)


def test_telegram_posts_reads_preview_markup():
    posts = discovery.telegram_posts(TELEGRAM_PAGE)
    ids = []
    for post in posts:
        ids.append(post["id"])
    assert ids == [1201, 1202, 1204, 1207, 1209]
    sketchbook = posts[2]
    assert sketchbook["channel"] == "pixelwire_demo"
    assert sketchbook["published"] == datetime(2026, 10, 12, 12, 43, 50, tzinfo=timezone.utc)
    assert sketchbook["links"] == ["https://example.com/sketchbook/code"]
    assert sketchbook["text"].startswith("Sketchbook, an open-source tool")


def test_telegram_posts_marks_erid_ads_and_strips_double_escaped_tracking():
    sponsored = discovery.telegram_posts(TELEGRAM_PAGE)[0]
    assert sponsored["is_ad"] is True
    assert sponsored["links"][1] == "https://example.org/events/launch-day"


def test_telegram_skip_reasons_on_preview_posts():
    reasons = []
    for post in discovery.telegram_posts(TELEGRAM_PAGE):
        reasons.append(discovery.telegram_skip_reason(post, TELEGRAM_NOW, 48))
    assert reasons == ["ad", "no outside link", None, "not about AI", None]


def test_telegram_stories_take_the_newest_ai_posts_with_links():
    stories = discovery.telegram_stories(discovery.telegram_posts(TELEGRAM_PAGE), TELEGRAM_NOW, 48)
    assert len(stories) == 2
    aurora = stories[0]
    assert aurora["url"] == "https://t.me/pixelwire_demo/1209"
    assert aurora["slug"] == "tg-pixelwire_demo-1209"
    assert aurora["source_urls"] == ["https://example.com/northwind/aurora-3"]
    assert aurora["via"] == "Telegram"
    assert aurora["note"] == "@pixelwire_demo"
    assert aurora["title"] == "Northwind Labs ships Aurora-3, a new language model"
    assert stories[1]["slug"] == "tg-pixelwire_demo-1204"


def test_telegram_posts_split_br_separated_lines():
    aurora = discovery.telegram_posts(TELEGRAM_PAGE)[4]
    assert aurora["text"].split("\n") == [
        "Northwind Labs ships Aurora-3, a new language model",
        "Longer context and cheaper inference.",
        "Announcement: example.com/northwind/aurora-3",
    ]


def test_telegram_stories_skip_posts_outside_the_window_and_respect_the_cap():
    later = datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc)
    stories = discovery.telegram_stories(discovery.telegram_posts(TELEGRAM_PAGE), later, 48)
    assert len(stories) == 1
    assert stories[0]["slug"] == "tg-pixelwire_demo-1209"
    capped = discovery.telegram_stories(discovery.telegram_posts(TELEGRAM_PAGE), TELEGRAM_NOW, 48, max_stories=1)
    assert len(capped) == 1


def test_russian_ai_terms_count_as_ai():
    assert discovery.is_ai_story("ИИ научили вести соцсети", "https://github.com/a/b") is True
    assert discovery.is_ai_story("Новая нейросеть рисует комиксы", "https://e.com/x") is True
    assert discovery.is_ai_story("GTA 6 выходит на ПК в 2027 году", "https://gamesbeat.com/x") is False


def test_post_headline_keeps_the_first_line_and_shortens_long_ones():
    assert discovery.post_headline("\nПервая строка\nвторая") == "Первая строка"
    long_line = "слово " * 40
    headline = discovery.post_headline(long_line)
    assert len(headline) <= 141
    assert headline.endswith("…")


FEED_NOW = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)
LONG_TEXT = "This post explains in detail how the new open model was trained and evaluated. " * 4
REDDIT_FEED_URL = "https://www.reddit.com/r/LocalLLaMA/.rss"


def feed_entry(title, url, hours_ago, text_html="<p>short</p>"):
    published = None
    if hours_ago is not None:
        published = FEED_NOW - timedelta(hours=hours_ago)
    return {"url": url, "title": title, "published": published, "text_html": text_html}


def feed_config(url="https://example.com/feed.xml", ai_only=False, max_stories=5):
    return {"name": "My Feed", "url": url, "ai_only": ai_only, "max": max_stories}


def test_is_ai_story_matches_the_term_list_on_any_site():
    assert discovery.is_ai_story("A new LLM runner", "https://example.com/post") is True
    assert discovery.is_ai_story("A faster SQLite backup tool", "https://example.com/post") is False


def test_feed_stories_reddit_link_post_uses_the_outside_link():
    entry = feed_entry(
        "New model", "https://www.reddit.com/r/LocalLLaMA/comments/1/x/", 2,
        '<a href="https://example.org/model">[link]</a> <a href="https://www.reddit.com/r/LocalLLaMA/comments/1/x/">[comments]</a>',
    )
    stories = discovery.feed_stories([entry], feed_config(REDDIT_FEED_URL), FEED_NOW, 48)
    assert len(stories) == 1
    assert stories[0]["url"] == "https://www.reddit.com/r/LocalLLaMA/comments/1/x/"
    assert stories[0]["slug"] == "My Feed New model"
    assert stories[0]["title"] == "New model"
    assert stories[0]["via"] == "My Feed"
    assert stories[0]["source_urls"] == ["https://example.org/model"]
    assert stories[0]["post_text"] is None
    assert stories[0]["published"] == entry["published"]


def test_feed_stories_reddit_text_post_uses_its_own_text():
    entry = feed_entry("Long write-up", "https://www.reddit.com/r/LocalLLaMA/comments/2/y/", 2, f"<p>{LONG_TEXT}</p>")
    stories = discovery.feed_stories([entry], feed_config(REDDIT_FEED_URL), FEED_NOW, 48)
    assert len(stories) == 1
    assert stories[0]["source_urls"] == []
    assert stories[0]["post_text"] == LONG_TEXT.strip()


def test_feed_stories_skips_a_short_reddit_text_post():
    entry = feed_entry("Short question", "https://www.reddit.com/r/LocalLLaMA/comments/3/z/", 2, "<p>Which GPU?</p>")
    assert discovery.feed_stories([entry], feed_config(REDDIT_FEED_URL), FEED_NOW, 48) == []


def test_feed_stories_other_feed_reads_the_entry_link_and_keeps_long_text():
    short_entry = feed_entry("Short", "https://example.com/a", 2, "<p>teaser</p>")
    long_entry = feed_entry("Long", "https://example.com/b", 1, f"<p>{LONG_TEXT}</p>")
    stories = discovery.feed_stories([short_entry, long_entry], feed_config(), FEED_NOW, 48)
    assert stories[0]["title"] == "Long"
    assert stories[0]["source_urls"] == ["https://example.com/b"]
    assert stories[0]["post_text"] == LONG_TEXT.strip()
    assert stories[1]["title"] == "Short"
    assert stories[1]["source_urls"] == ["https://example.com/a"]
    assert stories[1]["post_text"] is None


@pytest.mark.parametrize("ai_only, expected_count", [(True, 0), (False, 1)])
def test_feed_stories_ai_only_drops_off_topic_entries(ai_only, expected_count):
    entry = feed_entry("A faster SQLite backup tool", "https://example.com/sqlite", 2, "<p>Backups got faster.</p>")
    stories = discovery.feed_stories([entry], feed_config(ai_only=ai_only), FEED_NOW, 48)
    assert len(stories) == expected_count


def test_feed_stories_counts_an_arxiv_link_as_ai():
    entry = feed_entry(
        "A faster SQLite backup tool", "https://www.reddit.com/r/x/comments/4/w/", 2,
        '<a href="https://arxiv.org/abs/2610.08077">[link]</a>',
    )
    stories = discovery.feed_stories([entry], feed_config(REDDIT_FEED_URL, ai_only=True), FEED_NOW, 48)
    assert len(stories) == 1


def test_feed_stories_skips_undated_entries():
    entry = feed_entry("Undated", "https://example.com/u", None)
    assert discovery.feed_stories([entry], feed_config(), FEED_NOW, 48) == []


def test_feed_stories_skips_entries_outside_the_window():
    old_entry = feed_entry("Old", "https://example.com/old", 49)
    fresh_entry = feed_entry("Fresh", "https://example.com/fresh", 47)
    stories = discovery.feed_stories([old_entry, fresh_entry], feed_config(), FEED_NOW, 48)
    assert len(stories) == 1
    assert stories[0]["title"] == "Fresh"


def test_feed_stories_keeps_the_newest_up_to_max():
    entries = [
        feed_entry("Third", "https://example.com/3", 30),
        feed_entry("First", "https://example.com/1", 1),
        feed_entry("Second", "https://example.com/2", 10),
    ]
    stories = discovery.feed_stories(entries, feed_config(max_stories=2), FEED_NOW, 48)
    titles = []
    for story in stories:
        titles.append(story["title"])
    assert titles == ["First", "Second"]


@pytest.mark.parametrize("bad_link", ["file:README.md", "file:////host/share/x", "http://[bad/post", "ftp://example.com/x"])
def test_feed_stories_drops_an_entry_whose_link_is_not_http(bad_link):
    entries = [feed_entry("Bad link", bad_link, 1), feed_entry("Good link", "https://example.com/good", 2)]
    stories = discovery.feed_stories(entries, feed_config(), FEED_NOW, 48)
    titles = []
    for story in stories:
        titles.append(story["title"])
    assert titles == ["Good link"]


@pytest.mark.parametrize("bad_href", ["file:README.md", "file:////host/share/x", "http://[bad/post"])
def test_feed_stories_does_not_use_a_reddit_link_that_is_not_http(bad_href):
    entry = feed_entry(
        "Long write-up", "https://www.reddit.com/r/LocalLLaMA/comments/5/v/", 2,
        f'<p>{LONG_TEXT}</p> <a href="{bad_href}">[link]</a>',
    )
    stories = discovery.feed_stories([entry], feed_config(REDDIT_FEED_URL), FEED_NOW, 48)
    assert len(stories) == 1
    assert stories[0]["source_urls"] == []
    assert stories[0]["post_text"] is not None


def test_feed_stories_treats_a_reddit_media_link_as_a_text_post():
    entry = feed_entry(
        "Look at this chart", "https://www.reddit.com/r/LocalLLaMA/comments/6/u/", 2,
        f'<p>{LONG_TEXT}</p> <a href="https://i.redd.it/abc123.png">[link]</a>',
    )
    stories = discovery.feed_stories([entry], feed_config(REDDIT_FEED_URL), FEED_NOW, 48)
    assert len(stories) == 1
    assert stories[0]["source_urls"] == []
    assert stories[0]["post_text"] == LONG_TEXT.strip() + "\n[link]"


@pytest.mark.parametrize("entry_link, keeps_text", [
    ("https://example.com/posts/1", True),
    ("https://blog.example.com/posts/1", True),
    ("https://other-site.org/posts/1", False),
    ("https://notexample.com/posts/1", False),
])
def test_feed_stories_keeps_entry_text_only_from_the_feeds_own_site(entry_link, keeps_text):
    entry = feed_entry("Long", entry_link, 1, f"<p>{LONG_TEXT}</p>")
    stories = discovery.feed_stories([entry], feed_config("https://www.example.com/feed.xml"), FEED_NOW, 48)
    assert stories[0]["source_urls"] == [entry_link]
    assert (stories[0]["post_text"] is not None) is keeps_text
