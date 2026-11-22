import html
import json
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

import collect
from ainews import config, feed, sources, store
from tests import helpers
from tests.helpers import make_item, write_day

SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://alphasignal.ai/news/a</loc><lastmod>2026-10-04T16:00:00Z</lastmod></url>
<url><loc>https://alphasignal.ai/news/b</loc><lastmod>2026-10-04T12:00:00Z</lastmod></url>
</urlset>"""
ARTICLE_A = (
    '<script type="application/ld+json">{"headline":"Story A headline","datePublished":"2026-10-04T15:30:00Z",'
    '"citation":["https://huggingface.co/lab/model","https://blog.example.com/post"]}</script>'
)
NOW = datetime(2026, 10, 4, 22, 0, tzinfo=timezone.utc)
RUN_DATE = date(2026, 10, 5)
PAGES = {
    feed.SITEMAP_URL: SITEMAP_XML,
    "https://alphasignal.ai/news/a": ARTICLE_A,
    "https://alphasignal.ai/news/b": "<html><body>No citation block</body></html>",
}


def fetch_page(url):
    return PAGES[url]


def read_source(url):
    if "blog.example.com" in url:
        raise sources.SourceError("HTTP 403 from blog.example.com")
    return "huggingface", "README text"


def test_collect_saves_source_text_and_records_failures(tmp_path):
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_page, read_source, settings=helpers.all_sources_settings())
    slugs = []
    for record in records:
        slugs.append(record["slug"])
    assert slugs == ["a"]
    assert "AlphaSignal story skipped, article lists no sources: B" in notes
    story_a = records[0]
    assert story_a["published"] == "2026-10-04"
    assert story_a["headline"] == "Story A headline"
    assert story_a["via"] == "AlphaSignal"
    assert story_a["sources"][0]["file"] == "work/2026-10-05/sources/a/1-huggingface.txt"
    saved_text = (tmp_path / story_a["sources"][0]["file"]).read_text(encoding="utf-8")
    assert saved_text == "URL: https://huggingface.co/lab/model\n\nREADME text\n"
    assert story_a["sources"][1] == {
        "url": "https://blog.example.com/post",
        "kind": "web",
        "file": None,
        "error": "HTTP 403 from blog.example.com",
    }
    saved_records = json.loads((tmp_path / "work" / "2026-10-05" / "stories.json").read_text(encoding="utf-8"))
    assert saved_records == records


def test_collect_skips_stories_already_seen(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "seen.json").write_text(json.dumps({"https://alphasignal.ai/news/b": "2026-10-04"}), encoding="utf-8")
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_page, read_source, settings=helpers.all_sources_settings())
    assert len(records) == 1
    assert records[0]["slug"] == "a"


def test_collect_records_an_unreadable_article_page(tmp_path):
    def failing_article(url):
        if url == feed.SITEMAP_URL:
            return SITEMAP_XML
        raise sources.SourceError("HTTP 500 from alphasignal.ai")

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, failing_article, read_source, settings=helpers.all_sources_settings())
    assert records == []
    assert "AlphaSignal story skipped, article page unreadable: HTTP 500 from alphasignal.ai: A" in notes


def test_collect_main_returns_2_when_every_enabled_source_is_unreachable(tmp_path, monkeypatch, capsys):
    def unreachable(url, headers=None, timeout=30):
        raise sources.SourceError("could not reach the site: timed out")

    monkeypatch.setattr(sources, "http_get", unreachable)
    monkeypatch.setattr("sys.argv", ["collect.py", "--root", str(tmp_path), "--date", "2026-10-05"])
    assert collect.main() == 2
    assert "every enabled source unreadable" in capsys.readouterr().err
    run_log = (tmp_path / "data" / "runs.log").read_text(encoding="utf-8")
    assert "collect failed: every enabled source unreadable: Hacker News: could not reach the site" in run_log


def test_collect_main_returns_3_when_the_config_is_bad(tmp_path, monkeypatch, capsys):
    (tmp_path / "config.toml").write_text("hacker_news_max = 5\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["collect.py", "--root", str(tmp_path), "--date", "2026-10-05"])
    assert collect.main() == 3
    assert "collect failed: config: config.toml: unknown key 'hacker_news_max' at the top level" in capsys.readouterr().err
    assert "collect failed: config:" in (tmp_path / "data" / "runs.log").read_text(encoding="utf-8")


def test_collect_main_returns_0_when_no_story_is_new(tmp_path, monkeypatch, capsys):
    def empty_sources(url, headers=None, timeout=30):
        if url.startswith("https://hn.algolia.com/"):
            return json.dumps({"hits": []})
        return json.dumps([])

    monkeypatch.setattr(sources, "http_get", empty_sources)
    monkeypatch.setattr("sys.argv", ["collect.py", "--root", str(tmp_path), "--date", "2026-10-05"])
    assert collect.main() == 0
    assert "collected: 0 new stories (none)" in capsys.readouterr().out


def test_collect_records_unexpected_source_errors_instead_of_crashing(tmp_path):
    def broken_reader(url):
        if "blog.example.com" in url:
            raise UnicodeEncodeError("ascii", "café", 3, 4, "ordinal not in range(128)")
        return "huggingface", "README text"

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_page, broken_reader, settings=helpers.all_sources_settings())
    story_a = records[0]
    assert story_a["sources"][0]["file"] is not None
    assert story_a["sources"][1]["file"] is None
    assert story_a["sources"][1]["error"].startswith("unexpected error: UnicodeEncodeError")
    assert (tmp_path / "work" / "2026-10-05" / "stories.json").exists()


def test_collect_records_unexpected_article_errors_instead_of_crashing(tmp_path):
    def broken_article(url):
        if url == feed.SITEMAP_URL:
            return SITEMAP_XML
        raise ValueError("Invalid IPv6 URL")

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, broken_article, read_source, settings=helpers.all_sources_settings())
    assert records == []
    assert "AlphaSignal story skipped, article page unreadable: unexpected error: ValueError: Invalid IPv6 URL: A" in notes


HN_PAYLOAD = {"hits": [
    {"objectID": "77", "title": "Kolibri-2 LLM released", "url": "https://github.com/lab/kolibri", "points": 240,
     "created_at_i": int(NOW.timestamp()) - 3600},
    {"objectID": "78", "title": "Lab model card discussion", "url": "https://huggingface.co/lab/model", "points": 180,
     "created_at_i": int(NOW.timestamp()) - 3600},
]}
PAPERS_PAYLOAD = [
    {"paper": {"id": "2610.08077", "title": "Self-Retrospection Distillation", "upvotes": 126,
               "publishedAt": "2026-10-03T17:00:00.000Z"}},
]


def telegram_page(channel, posts):
    """A preview page in t.me/s markup; posts are (id, published, text html)."""
    blocks = []
    for post_id, published, text_html in posts:
        blocks.append(
            f'<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message" '
            f'data-post="{channel}/{post_id}"><div class="tgme_widget_message_text js-message_text" dir="auto">'
            f'{text_html}</div><div class="tgme_widget_message_footer"><time datetime="{published.isoformat()}">'
            f'</time></div></div></div>'
        )
    return "<html><body>" + "".join(blocks) + "</body></html>"


TELEGRAM_PAGES = {
    "https://t.me/s/neuraldvig": telegram_page("neuraldvig", [
        (5, NOW, 'Вышла ИИ-модель Kolibri-2 — <a href="https://github.com/lab/kolibri?utm_source=tg">GitHub</a>'),
        (6, NOW, 'ИИ-агент для терминала: <a href="https://github.com/ru/termagent">репозиторий</a>'),
    ]),
    "https://t.me/s/whackdoor": "<html><body></body></html>",
}


def fetch_everything(url):
    if url.startswith("https://hn.algolia.com/"):
        return json.dumps(HN_PAYLOAD)
    if url == "https://huggingface.co/api/daily_papers?date=2026-10-04":
        return json.dumps(PAPERS_PAYLOAD)
    if url.startswith("https://t.me/s/"):
        return TELEGRAM_PAGES.get(url, "<html><body></body></html>")
    return PAGES[url]


def test_collect_adds_hacker_news_and_daily_papers_and_drops_duplicates(tmp_path):
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_everything, read_source, settings=helpers.all_sources_settings())
    found = []
    for record in records:
        found.append((record["via"], record["slug"]))
    assert found == [
        ("AlphaSignal", "a"),
        ("Hacker News", "hn-77-kolibri-2-llm-released"),
        ("Hugging Face Daily Papers", "paper-2610-08077-self-retrospection-distillation"),
        ("Telegram", "tg-neuraldvig-6"),
    ]
    hacker_news_record = records[1]
    assert hacker_news_record["story_url"] == "https://news.ycombinator.com/item?id=77"
    assert hacker_news_record["note"] == "240 points"
    assert hacker_news_record["sources"][0]["url"] == "https://github.com/lab/kolibri"
    assert records[2]["sources"][0]["url"] == "https://arxiv.org/abs/2610.08077"
    assert records[3]["sources"][0]["url"] == "https://github.com/ru/termagent"
    assert records[3]["note"] == "@neuraldvig"
    assert notes == [
        "AlphaSignal story skipped, article lists no sources: B",
        "Hacker News story already covered: Lab model card discussion",
        "Telegram story already covered: Вышла ИИ-модель Kolibri-2 — GitHub",
    ]


def test_collect_drops_extra_stories_already_in_an_earlier_digest(tmp_path):
    write_day(tmp_path / "data" / "days", "2026-10-04", [make_item(
        sources=[{"label": "GitHub", "url": "https://github.com/lab/kolibri/"}],
    )])
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_everything, read_source, settings=helpers.all_sources_settings())
    vias = []
    for record in records:
        vias.append(record["via"])
    assert "Hacker News" not in vias
    assert "Hacker News story already covered: Kolibri-2 LLM released" in notes


def test_collect_notes_unreadable_extra_sources_and_keeps_going(tmp_path):
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_page, read_source, settings=helpers.all_sources_settings())
    assert len(records) == 1
    assert notes[0].startswith("AlphaSignal story skipped")
    assert notes[1].startswith("Hacker News unreadable:")
    assert notes[2].startswith("Hugging Face Daily Papers unreadable:")
    assert notes[3].startswith("Telegram @neuraldvig unreadable:")
    assert notes[4].startswith("Telegram @whackdoor unreadable:")


def test_telegram_channel_posts_follows_older_pages_until_the_window_ends():
    old = NOW - timedelta(hours=60)
    pages = {
        "https://t.me/s/neuraldvig": telegram_page("neuraldvig", [(20, NOW, "a"), (21, NOW, "b")]),
        "https://t.me/s/neuraldvig?before=20": telegram_page("neuraldvig", [(18, old, "c"), (19, NOW, "d")]),
    }
    requested = []

    def fetch_pages(url):
        requested.append(url)
        return pages[url]

    posts = collect.telegram_channel_posts(fetch_pages, "neuraldvig", NOW, 48)
    assert requested == ["https://t.me/s/neuraldvig", "https://t.me/s/neuraldvig?before=20"]
    assert len(posts) == 4


def test_telegram_channel_posts_keeps_what_it_read_when_an_older_page_fails():
    def fetch_pages(url):
        if url == "https://t.me/s/neuraldvig":
            return telegram_page("neuraldvig", [(20, NOW, "a")])
        raise sources.SourceError("HTTP 429 from t.me")

    assert len(collect.telegram_channel_posts(fetch_pages, "neuraldvig", NOW, 48)) == 1


def article_citing(*cited_urls):
    return '<script type="application/ld+json">{"citation":' + json.dumps(list(cited_urls)) + "}</script>"


def hacker_news_front_page_payload():
    return {"hits": [
        {"objectID": "79", "title": "Kolibri-3 LLM released", "url": "https://github.com", "points": 200,
         "created_at_i": int(NOW.timestamp()) - 3600},
    ]}


def test_collect_does_not_treat_a_cited_front_page_as_a_duplicate_source(tmp_path):
    pages = dict(PAGES)
    pages["https://alphasignal.ai/news/a"] = article_citing("https://github.com", "https://blog.example.com/post")

    def fetch_front_page_case(url):
        if url.startswith("https://hn.algolia.com/"):
            return json.dumps(hacker_news_front_page_payload())
        if url in pages:
            return pages[url]
        return fetch_everything(url)

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_front_page_case, read_source, settings=helpers.all_sources_settings())
    slugs = []
    for record in records:
        slugs.append(record["slug"])
    assert "hn-79-kolibri-3-llm-released" in slugs
    assert "Hacker News story already covered: Kolibri-3 LLM released" not in notes


def test_collect_does_not_treat_a_front_page_in_an_earlier_digest_as_a_duplicate_source(tmp_path):
    write_day(tmp_path / "data" / "days", "2026-10-04", [make_item(
        sources=[{"label": "GitHub", "url": "https://github.com/lab/kolibri"}, {"label": "Site", "url": "https://github.com/"}],
    )])

    def fetch_front_page_case(url):
        if url.startswith("https://hn.algolia.com/"):
            return json.dumps(hacker_news_front_page_payload())
        return fetch_everything(url)

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_front_page_case, read_source, settings=helpers.all_sources_settings())
    vias = []
    for record in records:
        vias.append(record["via"])
    assert "Hacker News" in vias
    assert "Hacker News story already covered: Kolibri-3 LLM released" not in notes


def test_collect_gives_every_story_a_unique_slug_within_80_characters(tmp_path):
    long_name = "x" * 80
    sitemap_xml = (
        '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>https://alphasignal.ai/news/{long_name}-one</loc><lastmod>2026-10-04T12:00:00Z</lastmod></url>"
        f"<url><loc>https://alphasignal.ai/news/{long_name}-two</loc><lastmod>2026-10-04T13:00:00Z</lastmod></url>"
        f"<url><loc>https://alphasignal.ai/news/{long_name}-three</loc><lastmod>2026-10-04T14:00:00Z</lastmod></url>"
        "</urlset>"
    )

    def fetch_long_slugs(url):
        if url == feed.SITEMAP_URL:
            return sitemap_xml
        return article_citing("https://huggingface.co/lab/model-" + url[-3:])

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_long_slugs, read_source, settings=helpers.all_sources_settings())
    slugs = []
    for record in records:
        slugs.append(record["slug"])
    assert slugs == [long_name, long_name[:78] + "-2", long_name[:78] + "-3"]
    for record in records:
        assert (tmp_path / record["sources"][0]["file"]).exists()


def test_collect_leaves_no_temporary_files_beside_the_saved_sources(tmp_path):
    collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_page, read_source, settings=helpers.all_sources_settings())
    leftovers = list((tmp_path / "work").rglob("*.tmp"))
    assert leftovers == []


def test_has_readable_source_needs_one_saved_file():
    assert collect.has_readable_source({"sources": [{"file": None}, {"file": "work/x/1-web.txt"}]}) is True
    assert collect.has_readable_source({"sources": [{"file": None}]}) is False
    assert collect.has_readable_source({"sources": []}) is False


def test_unexpected_error_text_names_the_error_type():
    assert collect.unexpected_error_text(KeyError("k")) == "unexpected error: KeyError: 'k'"


def test_unique_slug_stays_within_the_limit_and_counts_up():
    used_slugs = set()
    assert collect.unique_slug("a" * 100, used_slugs) == "a" * 80
    assert collect.unique_slug("a" * 100, used_slugs) == "a" * 78 + "-2"
    assert collect.unique_slug("short", used_slugs) == "short"
    assert collect.unique_slug("short", used_slugs) == "short-2"


def test_unique_slug_keeps_only_letters_digits_and_hyphens():
    used_slugs = set()
    assert collect.unique_slug("..", used_slugs) == "story"
    assert collect.unique_slug("..", used_slugs) == "story-2"
    assert collect.unique_slug("Kimi_K3.1 Pro", used_slugs) == "kimi-k3-1-pro"


def test_save_sources_refuses_a_folder_outside_the_sources_folder(tmp_path):
    work_dir = tmp_path / "work" / "2026-10-05"
    keep_file = work_dir / "stories.json"
    keep_file.parent.mkdir(parents=True)
    keep_file.write_text("[]", encoding="utf-8")
    record = {"slug": "..", "sources": []}
    with pytest.raises(ValueError):
        collect.save_sources(tmp_path, work_dir, record, ["https://example.com/page"], read_source)
    assert keep_file.exists()


def test_collect_clears_a_stories_old_source_files_before_saving(tmp_path):
    stale_file = tmp_path / "work" / "2026-10-05" / "sources" / "a" / "3-web.txt"
    stale_file.parent.mkdir(parents=True)
    stale_file.write_text(sources.format_source_file("https://old.example.com/page", "old text"), encoding="utf-8")
    collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_page, read_source, settings=helpers.all_sources_settings())
    assert not stale_file.exists()
    listed_names = []
    for source_path in sources.story_source_files(stale_file.parent):
        listed_names.append(source_path.name)
    assert listed_names == ["1-huggingface.txt"]


def test_collect_with_the_defaults_reads_no_alphasignal_or_telegram(tmp_path):
    requested = []

    def recording_fetch(url):
        requested.append(url)
        return fetch_everything(url)

    collect.collect(tmp_path, RUN_DATE, NOW, 48, recording_fetch, read_source, settings=config.DEFAULTS)
    assert len(requested) == 2
    for url in requested:
        assert "alphasignal.ai" not in url
        assert "t.me/s/" not in url


def test_collect_without_alphasignal_still_collects_hacker_news_and_papers(tmp_path):
    settings = helpers.all_sources_settings()
    settings["alphasignal"] = False
    settings["telegram"] = False
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_everything, read_source, settings=settings)
    vias = []
    for record in records:
        vias.append(record["via"])
    assert vias == ["Hacker News", "Hacker News", "Hugging Face Daily Papers"]


def test_collect_raises_when_every_enabled_source_is_unreadable(tmp_path):
    def unreachable(url):
        raise sources.SourceError("HTTP 503")

    with pytest.raises(collect.EverySourceUnreadable) as raised:
        collect.collect(tmp_path, RUN_DATE, NOW, 48, unreachable, read_source, settings=helpers.all_sources_settings())
    message = str(raised.value)
    assert "AlphaSignal" in message
    assert "Hacker News" in message
    assert "Hugging Face Daily Papers" in message
    assert "Telegram" in message
    assert "@neuraldvig" in message
    assert "@whackdoor" in message


def test_collect_raises_a_config_error_when_no_source_is_turned_on(tmp_path):
    settings = helpers.all_sources_settings()
    settings["alphasignal"] = False
    settings["hacker_news"] = False
    settings["daily_papers"] = False
    settings["telegram"] = False
    with pytest.raises(config.ConfigError, match=r"no source is turned on in \[sources\] and feeds.toml has no feeds"):
        collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_everything, read_source, settings=settings)


def test_collect_with_one_unreadable_source_only_notes_it(tmp_path):
    def hacker_news_down(url):
        if url.startswith("https://hn.algolia.com/"):
            raise sources.SourceError("HTTP 503")
        return fetch_everything(url)

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, hacker_news_down, read_source, settings=helpers.all_sources_settings())
    assert "Hacker News unreadable: HTTP 503" in notes
    vias = []
    for record in records:
        vias.append(record["via"])
    assert "Hugging Face Daily Papers" in vias


def test_collect_with_an_unreadable_sitemap_notes_it_when_another_source_works(tmp_path):
    def sitemap_down(url):
        if url == feed.SITEMAP_URL:
            raise sources.SourceError("HTTP 502")
        return fetch_everything(url)

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, sitemap_down, read_source, settings=helpers.all_sources_settings())
    assert "AlphaSignal sitemap unreadable: HTTP 502" in notes
    assert len(records) > 0


def test_collect_notes_a_sitemap_with_a_doctype_as_unreadable(tmp_path):
    def doctype_sitemap(url):
        if url == feed.SITEMAP_URL:
            return '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><urlset/>'
        return fetch_everything(url)

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, doctype_sitemap, read_source, settings=helpers.all_sources_settings())
    assert "AlphaSignal sitemap unreadable: sitemap has a DOCTYPE" in notes


def test_collect_fails_when_the_only_source_is_a_sitemap_with_a_doctype(tmp_path):
    settings = dict(config.DEFAULTS)
    settings["hacker_news"] = False
    settings["daily_papers"] = False
    settings["alphasignal"] = True

    def doctype_sitemap(url):
        return '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><urlset/>'

    with pytest.raises(collect.EverySourceUnreadable, match="AlphaSignal: sitemap has a DOCTYPE"):
        collect.collect(tmp_path, RUN_DATE, NOW, 48, doctype_sitemap, read_source, settings=settings)


def test_collect_with_one_telegram_channel_down_notes_it_without_failing_telegram(tmp_path):
    def whackdoor_down(url):
        if url == "https://t.me/s/whackdoor":
            raise sources.SourceError("HTTP 429")
        return fetch_everything(url)

    settings = helpers.all_sources_settings()
    settings["hacker_news"] = False
    settings["daily_papers"] = False
    settings["alphasignal"] = False
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, whackdoor_down, read_source, settings=settings)
    assert "Telegram @whackdoor unreadable: HTTP 429" in notes
    assert len(records) == 2


def test_collect_returns_no_records_and_no_error_when_sources_have_nothing(tmp_path):
    def empty_sources(url):
        if url.startswith("https://hn.algolia.com/"):
            return json.dumps({"hits": []})
        return json.dumps([])

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, empty_sources, read_source, settings=config.DEFAULTS)
    assert (records, notes) == ([], [])
    assert json.loads((tmp_path / "work" / "2026-10-05" / "stories.json").read_text(encoding="utf-8")) == []


def test_collect_caps_the_day_with_a_round_robin_across_sources(tmp_path):
    hits = []
    papers = []
    for number in range(10):
        hits.append({"objectID": str(100 + number), "title": f"LLM story {number}", "url": f"https://github.com/lab/hn{number}",
                     "points": 500 - number, "created_at_i": int(NOW.timestamp()) - 3600})
        papers.append({"paper": {"id": f"2610.0{number}000", "title": f"Paper {number}", "upvotes": 500 - number,
                                 "publishedAt": "2026-10-03T17:00:00.000Z"}})

    def many_stories(url):
        if url.startswith("https://hn.algolia.com/"):
            return json.dumps({"hits": hits})
        return json.dumps(papers)

    seen_path = tmp_path / "data" / "seen.json"
    store.write_json_atomic(seen_path, {"https://example.com/old": "2026-10-01"})
    seen_before = seen_path.read_text(encoding="utf-8")
    settings = dict(config.DEFAULTS)
    settings["hacker_news_max"] = 10
    settings["daily_papers_max"] = 10
    settings["max_stories_per_day"] = 6
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, many_stories, read_source, settings=settings)
    found = []
    for record in records:
        found.append((record["via"], record["story_url"]))
    assert found == [
        ("Hacker News", "https://news.ycombinator.com/item?id=100"),
        ("Hacker News", "https://news.ycombinator.com/item?id=101"),
        ("Hacker News", "https://news.ycombinator.com/item?id=102"),
        ("Hugging Face Daily Papers", "https://huggingface.co/papers/2610.00000"),
        ("Hugging Face Daily Papers", "https://huggingface.co/papers/2610.01000"),
        ("Hugging Face Daily Papers", "https://huggingface.co/papers/2610.02000"),
    ]
    saved_records = json.loads((tmp_path / "work" / "2026-10-05" / "stories.json").read_text(encoding="utf-8"))
    assert saved_records == records
    assert seen_path.read_text(encoding="utf-8") == seen_before
    saved_folders = []
    for folder in (tmp_path / "work" / "2026-10-05" / "sources").iterdir():
        saved_folders.append(folder.name)
    assert len(saved_folders) == 6


def test_collect_uses_the_configured_caps_and_channels(tmp_path):
    requested = []

    def recording_fetch(url):
        requested.append(url)
        return fetch_everything(url)

    settings = helpers.all_sources_settings()
    settings["alphasignal"] = False
    settings["hacker_news_max"] = 1
    settings["telegram_channels"] = ["somechannel"]
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, recording_fetch, read_source, settings=settings)
    hacker_news_count = 0
    for record in records:
        if record["via"] == "Hacker News":
            hacker_news_count += 1
    assert hacker_news_count == 1
    telegram_urls = []
    for url in requested:
        if url.startswith("https://t.me/s/"):
            telegram_urls.append(url)
    assert telegram_urls == ["https://t.me/s/somechannel"]


def test_collect_dedup_only_counts_stories_that_survive_the_daily_cap(tmp_path):
    shared_link = "https://github.com/lab/shared"
    hits = [
        {"objectID": "1", "title": "First LLM story", "url": "https://github.com/lab/first", "points": 500,
         "created_at_i": int(NOW.timestamp()) - 3600},
        {"objectID": "2", "title": "Second LLM story", "url": shared_link, "points": 400,
         "created_at_i": int(NOW.timestamp()) - 3600},
    ]
    telegram_pages = {
        "https://t.me/s/somechannel": telegram_page("somechannel", [
            (9, NOW, f'Вышла ИИ-модель Shared-1 — <a href="{shared_link}">GitHub</a>'),
        ]),
    }

    def fetch_cut_story_case(url):
        if url.startswith("https://hn.algolia.com/"):
            return json.dumps({"hits": hits})
        return telegram_pages.get(url, "<html><body></body></html>")

    settings = helpers.all_sources_settings()
    settings["alphasignal"] = False
    settings["daily_papers"] = False
    settings["telegram_channels"] = ["somechannel"]
    settings["max_stories_per_day"] = 2
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_cut_story_case, read_source, settings=settings)
    slugs = []
    for record in records:
        slugs.append(record["slug"])
    assert slugs == ["hn-1-first-llm-story", "tg-somechannel-9"]
    for note in notes:
        assert "already covered" not in note


def test_collect_still_drops_a_real_duplicate_among_the_picked_stories(tmp_path):
    shared_link = "https://github.com/lab/shared"
    hits = [
        {"objectID": "2", "title": "Second LLM story", "url": shared_link, "points": 400,
         "created_at_i": int(NOW.timestamp()) - 3600},
    ]
    telegram_pages = {
        "https://t.me/s/somechannel": telegram_page("somechannel", [
            (9, NOW, f'Вышла ИИ-модель Shared-1 — <a href="{shared_link}">GitHub</a>'),
        ]),
    }

    def fetch_duplicate_case(url):
        if url.startswith("https://hn.algolia.com/"):
            return json.dumps({"hits": hits})
        return telegram_pages.get(url, "<html><body></body></html>")

    settings = helpers.all_sources_settings()
    settings["alphasignal"] = False
    settings["daily_papers"] = False
    settings["telegram_channels"] = ["somechannel"]
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_duplicate_case, read_source, settings=settings)
    assert len(records) == 1
    assert records[0]["via"] == "Hacker News"
    assert "Telegram story already covered: Вышла ИИ-модель Shared-1 — GitHub" in notes


def test_collect_leaves_unreadable_and_sourceless_alphasignal_stories_out_of_the_daily_cap(tmp_path):
    settings = helpers.all_sources_settings()
    settings["max_stories_per_day"] = 1
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_page, read_source, settings=settings)
    slugs = []
    for record in records:
        slugs.append(record["slug"])
    assert slugs == ["a"]


def test_pick_round_robin_drops_an_alphasignal_story_whose_page_an_earlier_pick_claimed():
    first_alphasignal = ({"via": "AlphaSignal", "headline": "First"}, [], {"example.com/other"})
    second_alphasignal = ({"via": "AlphaSignal", "headline": "Second"}, [], {"example.com/shared"})
    hacker_news = ({"via": "Hacker News", "headline": "Shared on HN"}, [], {"example.com/shared"})
    picked, duplicates = collect.pick_round_robin(
        [first_alphasignal, second_alphasignal, hacker_news], 5, set(), source_names=["AlphaSignal", "Hacker News"],
    )
    assert picked == [first_alphasignal, hacker_news]
    assert duplicates == [second_alphasignal]


def test_collect_reads_only_the_alphasignal_article_pages_the_daily_cap_reaches(tmp_path):
    sitemap_entries = ""
    pages = {}
    for number in range(5):
        story_url = f"https://alphasignal.ai/news/story-{number}"
        sitemap_entries += f"<url><loc>{story_url}</loc><lastmod>2026-10-04T1{number}:00:00Z</lastmod></url>"
        pages[story_url] = article_citing(f"https://blog.example.com/post-{number}")
    pages[feed.SITEMAP_URL] = f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{sitemap_entries}</urlset>'
    article_requests = []

    def fetch_counted(url):
        if url.startswith("https://alphasignal.ai/news/"):
            article_requests.append(url)
        return pages[url]

    settings = dict(config.DEFAULTS)
    settings["hacker_news"] = False
    settings["daily_papers"] = False
    settings["alphasignal"] = True
    settings["max_stories_per_day"] = 2
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_counted, read_source, settings=settings)
    assert len(records) == 2
    assert len(article_requests) == 2


def alphasignal_settings():
    settings = dict(config.DEFAULTS)
    settings["hacker_news"] = False
    settings["daily_papers"] = False
    settings["alphasignal"] = True
    return settings


def sitemap_with(*entries):
    """A news sitemap; entries are (slug, lastmod)."""
    blocks = ""
    for slug, lastmod in entries:
        blocks += f"<url><loc>https://alphasignal.ai/news/{slug}</loc><lastmod>{lastmod}</lastmod></url>"
    return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{blocks}</urlset>'


def article_with(fields, *cited_urls):
    return '<script type="application/ld+json">' + json.dumps({**fields, "citation": list(cited_urls)}) + "</script>"


def test_collect_takes_an_alphasignal_headline_and_date_from_the_article_page(tmp_path):
    pages = {
        feed.SITEMAP_URL: sitemap_with(("runway-bets-200m", "2026-10-04T20:00:00Z")),
        "https://alphasignal.ai/news/runway-bets-200m": article_with(
            {"@graph": [{"headline": "Runway bets $200M on London", "datePublished": "2026-10-03T09:00:00Z"}]},
            "https://huggingface.co/lab/model",
        ),
    }
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, pages.__getitem__, read_source, settings=alphasignal_settings())
    assert records[0]["headline"] == "Runway bets $200M on London"
    assert records[0]["published"] == "2026-10-03"


def test_collect_keeps_the_slug_title_and_lastmod_date_when_the_article_has_neither(tmp_path):
    pages = {
        feed.SITEMAP_URL: sitemap_with(("runway-bets-200m", "2026-10-04T20:00:00Z")),
        "https://alphasignal.ai/news/runway-bets-200m": article_citing("https://huggingface.co/lab/model"),
    }
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, pages.__getitem__, read_source, settings=alphasignal_settings())
    assert records[0]["headline"] == "Runway bets 200m"
    assert records[0]["published"] == "2026-10-04"


def test_collect_leaves_an_alphasignal_story_published_before_the_window_out_of_the_daily_cap(tmp_path):
    pages = {
        feed.SITEMAP_URL: sitemap_with(("edited-old-story", "2026-10-04T10:00:00Z"), ("fresh-story", "2026-10-04T12:00:00Z")),
        "https://alphasignal.ai/news/edited-old-story": article_with(
            {"headline": "An old story", "datePublished": "2026-09-30T09:00:00Z"}, "https://huggingface.co/lab/old",
        ),
        "https://alphasignal.ai/news/fresh-story": article_with(
            {"headline": "A fresh story", "datePublished": "2026-10-04T11:00:00Z"}, "https://huggingface.co/lab/fresh",
        ),
    }
    settings = alphasignal_settings()
    settings["max_stories_per_day"] = 1
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, pages.__getitem__, read_source, settings=settings)
    slugs = []
    for record in records:
        slugs.append(record["slug"])
    assert slugs == ["fresh-story"]
    assert "AlphaSignal story skipped, published before the window: Edited old story" in notes


def test_collect_does_not_fetch_an_alphasignal_sitemap_entry_that_is_already_seen(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "seen.json").write_text(json.dumps({"https://alphasignal.ai/news/old-news": "2026-10-04"}), encoding="utf-8")
    pages = {
        feed.SITEMAP_URL: sitemap_with(("old-news", "2026-10-04T20:00:00Z"), ("new-news", "2026-10-04T21:00:00Z")),
        "https://alphasignal.ai/news/new-news": article_citing("https://huggingface.co/lab/model"),
    }
    requested = []

    def fetch_counted(url):
        requested.append(url)
        return pages[url]

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_counted, read_source, settings=alphasignal_settings())
    assert "https://alphasignal.ai/news/old-news" not in requested
    assert len(records) == 1


FEED_PUBLISHED = NOW - timedelta(hours=1)
LONG_LLM_TEXT = "We trained a new LLM on our own cluster and wrote down everything we learned along the way. " * 4


def rss_feed(items):
    """An RSS 2.0 feed; items are (title, link, published, description html)."""
    blocks = []
    for title, link, published, description_html in items:
        blocks.append(
            f"<item><title>{html.escape(title)}</title><link>{html.escape(link)}</link>"
            f"<pubDate>{format_datetime(published, usegmt=True)}</pubDate>"
            f"<description>{html.escape(description_html)}</description></item>"
        )
    return '<?xml version="1.0"?><rss version="2.0"><channel><title>A feed</title>' + "".join(blocks) + "</channel></rss>"


def reddit_feed(entries):
    """A Reddit-style Atom feed; entries are (title, link, published, content html)."""
    blocks = []
    for title, link, published, content_html in entries:
        blocks.append(
            f'<entry><title>{html.escape(title)}</title><link href="{html.escape(link)}"/>'
            f"<published>{published.isoformat()}</published>"
            f'<content type="html">{html.escape(content_html)}</content></entry>'
        )
    return '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>A subreddit</title>' + "".join(blocks) + "</feed>"


def user_feed(name, url):
    return {"name": name, "url": url, "ai_only": True, "max": 5}


def feeds_only_settings():
    settings = dict(config.DEFAULTS)
    settings["hacker_news"] = False
    settings["daily_papers"] = False
    return settings


def reddit_text_post_content(post_link):
    return f'<div><p>{LONG_LLM_TEXT}</p></div> submitted by <a href="https://www.reddit.com/user/someone">/u/someone</a> <a href="{post_link}">[link]</a>'


class RecordingSleep:
    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)


def test_collect_without_feeds_is_unchanged(tmp_path):
    requested = []

    def recording_fetch(url):
        requested.append(url)
        return fetch_everything(url)

    sleep = RecordingSleep()
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, recording_fetch, read_source, settings=config.DEFAULTS, sleep=sleep)
    assert records == [
        {"slug": "hn-77-kolibri-2-llm-released", "story_url": "https://news.ycombinator.com/item?id=77", "via": "Hacker News",
         "headline": "Kolibri-2 LLM released", "published": "2026-10-04",
         "sources": [{"url": "https://github.com/lab/kolibri", "kind": "github",
                      "file": "work/2026-10-05/sources/hn-77-kolibri-2-llm-released/1-huggingface.txt", "error": None}],
         "note": "240 points"},
        {"slug": "hn-78-lab-model-card-discussion", "story_url": "https://news.ycombinator.com/item?id=78", "via": "Hacker News",
         "headline": "Lab model card discussion", "published": "2026-10-04",
         "sources": [{"url": "https://huggingface.co/lab/model", "kind": "huggingface",
                      "file": "work/2026-10-05/sources/hn-78-lab-model-card-discussion/1-huggingface.txt", "error": None}],
         "note": "180 points"},
        {"slug": "paper-2610-08077-self-retrospection-distillation", "story_url": "https://huggingface.co/papers/2610.08077",
         "via": "Hugging Face Daily Papers", "headline": "Self-Retrospection Distillation", "published": "2026-10-03",
         "sources": [{"url": "https://arxiv.org/abs/2610.08077", "kind": "arxiv",
                      "file": "work/2026-10-05/sources/paper-2610-08077-self-retrospection-distillation/1-huggingface.txt", "error": None}],
         "note": "126 upvotes"},
    ]
    assert notes == []
    assert len(requested) == 2
    assert requested[0].startswith("https://hn.algolia.com/")
    assert requested[1] == "https://huggingface.co/api/daily_papers?date=2026-10-04"
    assert sleep.calls == []
    assert json.loads((tmp_path / "work" / "2026-10-05" / "stories.json").read_text(encoding="utf-8")) == records


def test_collect_adds_a_feed_story_and_reads_its_link(tmp_path):
    lab_feed = user_feed("Lab Blog", "https://lab.example.com/feed.xml")
    pages = {lab_feed["url"]: rss_feed([("New LLM released", "https://lab.example.com/posts/new-llm", FEED_PUBLISHED, "Short teaser.")])}

    def fetch_with_feed(url):
        return pages.get(url) or fetch_everything(url)

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_with_feed, read_source, settings=config.DEFAULTS,
                                     feeds=[lab_feed], sleep=RecordingSleep())
    vias = []
    for record in records:
        vias.append(record["via"])
    assert vias == ["Hacker News", "Hacker News", "Hugging Face Daily Papers", "Lab Blog"]
    feed_record = records[3]
    assert feed_record["slug"] == "lab-blog-new-llm-released"
    assert feed_record["story_url"] == "https://lab.example.com/posts/new-llm"
    assert feed_record["headline"] == "New LLM released"
    assert feed_record["sources"] == [{
        "url": "https://lab.example.com/posts/new-llm",
        "kind": "web",
        "file": "work/2026-10-05/sources/lab-blog-new-llm-released/1-huggingface.txt",
        "error": None,
    }]
    assert notes == []


def test_collect_saves_a_text_post_as_a_post_source(tmp_path):
    post_link = "https://www.reddit.com/r/x/comments/abc/our_llm_training_notes/"
    subreddit = user_feed("r/x", "https://www.reddit.com/r/x/.rss")
    pages = {subreddit["url"]: reddit_feed([("Our LLM training notes", post_link, FEED_PUBLISHED, reddit_text_post_content(post_link))])}
    read_urls = []

    def recording_reader(url):
        read_urls.append(url)
        return read_source(url)

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, pages.__getitem__, recording_reader, settings=feeds_only_settings(),
                                     feeds=[subreddit], sleep=RecordingSleep())
    assert len(records) == 1
    record = records[0]
    assert record["via"] == "r/x"
    assert record["story_url"] == post_link
    assert record["sources"][0]["kind"] == "post"
    assert record["sources"] == [{
        "url": post_link,
        "kind": "post",
        "file": f"work/2026-10-05/sources/{record['slug']}/1-post.txt",
        "error": None,
    }]
    saved_text = (tmp_path / "work" / "2026-10-05" / "sources" / record["slug"] / "1-post.txt").read_text(encoding="utf-8")
    assert saved_text.startswith("URL: https://www.reddit.com/r/x/comments/abc/")
    assert "We trained a new LLM on our own cluster" in saved_text
    assert read_urls == []
    stories_text = (tmp_path / "work" / "2026-10-05" / "stories.json").read_text(encoding="utf-8")
    assert "We trained a new LLM" not in stories_text
    assert "post_text" not in stories_text


def test_save_sources_numbers_the_post_after_the_links(tmp_path):
    work_dir = tmp_path / "work" / "2026-10-05"
    record = {"slug": "story", "story_url": "https://blog.example.com/entry", "sources": []}
    collect.save_sources(tmp_path, work_dir, record, ["https://huggingface.co/lab/model", "https://blog.example.com/post"], read_source,
                         post_text="The post's own text.")
    assert record["sources"][2] == {
        "url": "https://blog.example.com/entry",
        "kind": "post",
        "file": "work/2026-10-05/sources/story/3-post.txt",
        "error": None,
    }
    saved_text = (work_dir / "sources" / "story" / "3-post.txt").read_text(encoding="utf-8")
    assert saved_text == "URL: https://blog.example.com/entry\n\nThe post's own text.\n"


def two_blog_pages(first_feed, second_feed):
    pages = {}
    for blog_feed in (first_feed, second_feed):
        host = blog_feed["url"].split("/")[2]
        items = []
        for number in range(3):
            items.append((f"LLM post {number}", f"https://{host}/posts/{number}", FEED_PUBLISHED - timedelta(minutes=number), "Teaser."))
        pages[blog_feed["url"]] = rss_feed(items)
    return pages


def test_collect_round_robin_takes_one_story_per_feed_in_turn(tmp_path):
    first_feed = user_feed("First Blog", "https://first.example.com/feed.xml")
    second_feed = user_feed("Second Blog", "https://second.example.com/feed.xml")
    settings = feeds_only_settings()
    settings["max_stories_per_day"] = 3
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, two_blog_pages(first_feed, second_feed).__getitem__, read_source,
                                     settings=settings, feeds=[first_feed, second_feed], sleep=RecordingSleep())
    found = []
    for record in records:
        found.append(record["story_url"])
    assert found == [
        "https://first.example.com/posts/0",
        "https://first.example.com/posts/1",
        "https://second.example.com/posts/0",
    ]


def test_pick_round_robin_takes_the_sources_in_the_given_order():
    built_in = ({"via": "Hacker News", "headline": "HN"}, [], {"example.com/hn"})
    first_feed_story = ({"via": "Feed A", "headline": "A"}, [], {"example.com/a"})
    second_feed_story = ({"via": "Feed B", "headline": "B"}, [], {"example.com/b"})
    picked, duplicates = collect.pick_round_robin(
        [built_in, first_feed_story, second_feed_story], 2, set(), source_names=["Hacker News", "Feed B", "Feed A"],
    )
    assert picked == [built_in, second_feed_story]
    assert duplicates == []


def test_collect_drops_a_link_two_feeds_share(tmp_path):
    first_feed = user_feed("First Blog", "https://first.example.com/feed.xml")
    second_feed = user_feed("Second Blog", "https://second.example.com/feed.xml")
    shared_link = "https://lab.example.com/posts/shared-llm"
    pages = {
        first_feed["url"]: rss_feed([("Shared LLM news", shared_link, FEED_PUBLISHED, "Teaser.")]),
        second_feed["url"]: rss_feed([("Shared LLM news again", shared_link, FEED_PUBLISHED, "Teaser.")]),
    }
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, pages.__getitem__, read_source, settings=feeds_only_settings(),
                                     feeds=[first_feed, second_feed], sleep=RecordingSleep())
    assert len(records) == 1
    assert records[0]["via"] == "First Blog"
    assert notes == ["Second Blog story already covered: https://lab.example.com/posts/shared-llm"]


def test_collect_skips_a_feed_story_already_seen(tmp_path):
    lab_feed = user_feed("Lab Blog", "https://lab.example.com/feed.xml")
    pages = {lab_feed["url"]: rss_feed([("New LLM released", "https://lab.example.com/posts/new-llm", FEED_PUBLISHED, "Teaser.")])}
    store.write_json_atomic(tmp_path / "data" / "seen.json", {"https://lab.example.com/posts/new-llm": "2026-10-04"})
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, pages.__getitem__, read_source, settings=feeds_only_settings(),
                                     feeds=[lab_feed], sleep=RecordingSleep())
    assert records == []


def test_collect_skips_a_subreddit_reddit_keeps_refusing(tmp_path):
    first_subreddit = user_feed("r/a", "https://www.reddit.com/r/a/.rss")
    second_subreddit = user_feed("r/b", "https://www.reddit.com/r/b/.rss")
    post_link = "https://www.reddit.com/r/b/comments/def/llm_notes/"
    pages = {second_subreddit["url"]: reddit_feed([("LLM notes", post_link, FEED_PUBLISHED, reddit_text_post_content(post_link))])}
    requested = []

    def refusing_first_subreddit(url):
        requested.append(url)
        if url == first_subreddit["url"]:
            raise sources.SourceError("HTTP 429 from www.reddit.com", status=429)
        return pages[url]

    sleep = RecordingSleep()
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, refusing_first_subreddit, read_source, settings=feeds_only_settings(),
                                     feeds=[first_subreddit, second_subreddit], sleep=sleep)
    assert notes == ["r/a feed unreadable: HTTP 429 from www.reddit.com"]
    assert len(records) == 1
    assert records[0]["via"] == "r/b"
    assert sleep.calls == [30, 5]
    assert requested == [first_subreddit["url"], first_subreddit["url"], second_subreddit["url"]]


def unreachable_page(url):
    raise sources.SourceError("HTTP 503")


def test_collect_with_only_feeds_and_every_feed_unreadable_raises(tmp_path):
    feeds = [user_feed("First Blog", "https://first.example.com/feed.xml"), user_feed("Second Blog", "https://second.example.com/feed.xml")]
    with pytest.raises(collect.EverySourceUnreadable) as raised:
        collect.collect(tmp_path, RUN_DATE, NOW, 48, unreachable_page, read_source, settings=feeds_only_settings(), feeds=feeds,
                        sleep=RecordingSleep())
    assert str(raised.value) == "First Blog: HTTP 503; Second Blog: HTTP 503"


def test_collect_with_every_built_in_and_feed_unreadable_raises(tmp_path):
    feeds = [user_feed("Lab Blog", "https://lab.example.com/feed.xml")]
    with pytest.raises(collect.EverySourceUnreadable) as raised:
        collect.collect(tmp_path, RUN_DATE, NOW, 48, unreachable_page, read_source, settings=config.DEFAULTS, feeds=feeds,
                        sleep=RecordingSleep())
    assert str(raised.value) == "Hacker News: HTTP 503; Hugging Face Daily Papers: HTTP 503; Lab Blog: HTTP 503"


def test_collect_with_a_working_feed_does_not_raise_when_the_built_ins_are_down(tmp_path):
    lab_feed = user_feed("Lab Blog", "https://lab.example.com/feed.xml")
    pages = {lab_feed["url"]: rss_feed([("New LLM released", "https://lab.example.com/posts/new-llm", FEED_PUBLISHED, "Teaser.")])}

    def only_the_feed(url):
        if url not in pages:
            raise sources.SourceError("HTTP 503")
        return pages[url]

    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, only_the_feed, read_source, settings=config.DEFAULTS,
                                     feeds=[lab_feed], sleep=RecordingSleep())
    assert len(records) == 1
    assert "Hacker News unreadable: HTTP 503" in notes


def test_collect_with_only_feeds_is_a_valid_setup(tmp_path):
    lab_feed = user_feed("Lab Blog", "https://lab.example.com/feed.xml")
    pages = {lab_feed["url"]: rss_feed([("New LLM released", "https://lab.example.com/posts/new-llm", FEED_PUBLISHED, "Teaser.")])}
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, pages.__getitem__, read_source, settings=feeds_only_settings(),
                                     feeds=[lab_feed], sleep=RecordingSleep())
    assert len(records) == 1
    assert records[0]["via"] == "Lab Blog"


def test_collect_reads_feeds_toml_when_no_feeds_are_passed(tmp_path):
    (tmp_path / "feeds.toml").write_text('[[feed]]\nname = "Lab Blog"\nurl = "https://lab.example.com/feed.xml"\n', encoding="utf-8")
    pages = {"https://lab.example.com/feed.xml": rss_feed([("New LLM released", "https://lab.example.com/posts/new-llm", FEED_PUBLISHED, "Teaser.")])}
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, pages.__getitem__, read_source, settings=feeds_only_settings(),
                                     sleep=RecordingSleep())
    assert len(records) == 1
    assert records[0]["via"] == "Lab Blog"


def test_collect_main_returns_3_when_feeds_toml_is_bad(tmp_path, monkeypatch, capsys):
    def unreachable(url, headers=None, timeout=30):
        raise sources.SourceError("could not reach the site: timed out")

    (tmp_path / "feeds.toml").write_text('[[feed]]\nname = "Hacker News"\nurl = "https://lab.example.com/feed.xml"\n', encoding="utf-8")
    monkeypatch.setattr(sources, "http_get", unreachable)
    monkeypatch.setattr("sys.argv", ["collect.py", "--root", str(tmp_path), "--date", "2026-10-05"])
    assert collect.main() == 3
    assert "collect failed: config: feeds.toml: feed 1: 'Hacker News' is a built-in source name" in capsys.readouterr().err
    assert "collect failed: config: feeds.toml" in (tmp_path / "data" / "runs.log").read_text(encoding="utf-8")


def test_feed_source_stories_notes_a_feed_without_dated_entries():
    lab_feed = user_feed("Lab Blog", "https://lab.example.com/feed.xml")
    undated_feed = '<?xml version="1.0"?><rss version="2.0"><channel><item><title>LLM post</title><link>https://lab.example.com/p</link></item></channel></rss>'
    notes = []
    failures = {}
    stories = collect.feed_source_stories({lab_feed["url"]: undated_feed}.__getitem__, [lab_feed], NOW, 48, RecordingSleep(), notes, failures, SteppingClock(0))
    assert stories == []
    assert notes == ["Lab Blog feed has no dated entries"]
    assert failures == {}


def test_feed_source_stories_does_not_note_a_feed_whose_entries_are_all_old():
    lab_feed = user_feed("Lab Blog", "https://lab.example.com/feed.xml")
    old_feed = rss_feed([("LLM post", "https://lab.example.com/p", NOW - timedelta(hours=100), "Teaser.")])
    notes = []
    failures = {}
    stories = collect.feed_source_stories({lab_feed["url"]: old_feed}.__getitem__, [lab_feed], NOW, 48, RecordingSleep(), notes, failures, SteppingClock(0))
    assert stories == []
    assert notes == []
    assert failures == {}


def test_feed_source_stories_notes_a_feed_that_is_not_xml():
    lab_feed = user_feed("Lab Blog", "https://lab.example.com/feed.xml")
    notes = []
    failures = {}
    stories = collect.feed_source_stories({lab_feed["url"]: "<html><body>Not a feed"}.__getitem__, [lab_feed], NOW, 48, RecordingSleep(),
                                          notes, failures, SteppingClock(0))
    assert stories == []
    assert len(notes) == 1
    assert notes[0].startswith("Lab Blog feed unreadable: ")
    assert list(failures) == ["Lab Blog"]


def test_collect_notes_a_feed_that_fails_unexpectedly_and_keeps_collecting(tmp_path, monkeypatch):
    broken_feed = user_feed("Broken Blog", "https://broken.example.com/feed.xml")
    lab_feed = user_feed("Lab Blog", "https://lab.example.com/feed.xml")
    pages = {
        broken_feed["url"]: rss_feed([("Broken LLM post", "https://broken.example.com/posts/1", FEED_PUBLISHED, "Teaser.")]),
        lab_feed["url"]: rss_feed([("New LLM released", "https://lab.example.com/posts/new-llm", FEED_PUBLISHED, "Teaser.")]),
    }
    real_feed_stories = collect.discovery.feed_stories

    def feed_stories_failing_for_the_broken_blog(entries, feed_settings, now, since_hours):
        if feed_settings["name"] == "Broken Blog":
            raise RuntimeError("odd feed content")
        return real_feed_stories(entries, feed_settings, now, since_hours)

    def fetch_with_feeds(url):
        return pages.get(url) or fetch_everything(url)

    monkeypatch.setattr(collect.discovery, "feed_stories", feed_stories_failing_for_the_broken_blog)
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, fetch_with_feeds, read_source, settings=config.DEFAULTS,
                                     feeds=[broken_feed, lab_feed], sleep=RecordingSleep())
    assert notes == ["Broken Blog feed unreadable: unexpected error: RuntimeError: odd feed content"]
    vias = []
    for record in records:
        vias.append(record["via"])
    assert vias == ["Hacker News", "Hacker News", "Hugging Face Daily Papers", "Lab Blog"]


def test_feed_source_stories_records_an_unexpected_error_as_a_failure(monkeypatch):
    def raising_feed_stories(entries, feed_settings, now, since_hours):
        raise RuntimeError("odd feed content")

    monkeypatch.setattr(collect.discovery, "feed_stories", raising_feed_stories)
    lab_feed = user_feed("Lab Blog", "https://lab.example.com/feed.xml")
    story_xml = rss_feed([("LLM post", "https://lab.example.com/p", FEED_PUBLISHED, "Teaser.")])
    notes = []
    failures = {}
    stories = collect.feed_source_stories({lab_feed["url"]: story_xml}.__getitem__, [lab_feed], NOW, 48, RecordingSleep(), notes, failures, SteppingClock(0))
    assert stories == []
    assert notes == ["Lab Blog feed unreadable: unexpected error: RuntimeError: odd feed content"]
    assert failures == {"Lab Blog": "unexpected error: RuntimeError: odd feed content"}


def test_collect_survives_a_feed_entry_whose_link_does_not_parse(tmp_path):
    everything_feed = {"name": "Lab Blog", "url": "https://lab.example.com/feed.xml", "ai_only": False, "max": 5}
    pages = {everything_feed["url"]: rss_feed([
        ("Broken link", "http://[bad/post", FEED_PUBLISHED, "Teaser."),
        ("Good post", "https://lab.example.com/posts/good", FEED_PUBLISHED - timedelta(minutes=1), "Teaser."),
    ])}
    records, notes = collect.collect(tmp_path, RUN_DATE, NOW, 48, pages.__getitem__, read_source, settings=feeds_only_settings(),
                                     feeds=[everything_feed], sleep=RecordingSleep())
    story_urls = []
    for record in records:
        story_urls.append(record["story_url"])
    assert story_urls == ["https://lab.example.com/posts/good"]
    assert notes == []


class SteppingClock:
    """A clock that returns the current time and then moves it on by step_seconds."""

    def __init__(self, step_seconds):
        self.seconds = 0
        self.step_seconds = step_seconds

    def __call__(self):
        current_seconds = self.seconds
        self.seconds += self.step_seconds
        return current_seconds


SKIPPED_FOR_TIME = "skipped: time limit for feeds reached"


def test_feed_source_stories_skips_the_feeds_left_once_the_time_budget_is_spent():
    old_post = rss_feed([("Old post", "https://lab.example.com/posts/old", NOW - timedelta(hours=100), "Teaser.")])
    feeds = []
    pages = {}
    for number in range(1, 5):
        lab_feed = user_feed(f"Blog {number}", f"https://blog{number}.example.com/feed.xml")
        feeds.append(lab_feed)
        pages[lab_feed["url"]] = old_post
    fetched_urls = []

    def recording_fetch(url):
        fetched_urls.append(url)
        return pages[url]

    notes = []
    failures = {}
    collect.feed_source_stories(recording_fetch, feeds, NOW, 48, RecordingSleep(), notes, failures, SteppingClock(40))
    assert fetched_urls == [feeds[0]["url"], feeds[1]["url"]]
    assert notes == ["Blog 3 feed skipped: time limit for feeds reached", "Blog 4 feed skipped: time limit for feeds reached"]
    assert failures == {"Blog 3": SKIPPED_FOR_TIME, "Blog 4": SKIPPED_FOR_TIME}


def test_feed_source_stories_does_not_sleep_a_pause_that_would_cross_the_time_budget():
    old_post = reddit_feed([("Old LLM post", "https://www.reddit.com/r/x/comments/old/", NOW - timedelta(hours=100), "<p>old</p>")])
    first_subreddit = user_feed("r/a", "https://www.reddit.com/r/a/.rss")
    second_subreddit = user_feed("r/b", "https://www.reddit.com/r/b/.rss")
    pages = {first_subreddit["url"]: old_post, second_subreddit["url"]: old_post}
    sleep = RecordingSleep()
    notes = []
    failures = {}
    clock_readings = [collect.FEED_STEP_MAX_SECONDS - 4, 20, 10, 0]  # read from the end: start, before each feed, then the pause check
    collect.feed_source_stories(pages.__getitem__, [first_subreddit, second_subreddit], NOW, 48, sleep, notes, failures, clock_readings.pop)
    assert sleep.calls == []
    assert notes == ["r/b feed skipped: time limit for feeds reached"]
    assert failures == {"r/b": SKIPPED_FOR_TIME}


def test_feed_source_stories_sleeps_pauses_that_fit_the_time_budget():
    old_post = reddit_feed([("Old LLM post", "https://www.reddit.com/r/x/comments/old/", NOW - timedelta(hours=100), "<p>old</p>")])
    subreddits = []
    pages = {}
    for number in range(1, 4):
        subreddit = user_feed(f"r/s{number}", f"https://www.reddit.com/r/s{number}/.rss")
        subreddits.append(subreddit)
        pages[subreddit["url"]] = old_post
    sleep = RecordingSleep()
    notes = []
    failures = {}
    collect.feed_source_stories(pages.__getitem__, subreddits, NOW, 48, sleep, notes, failures, SteppingClock(0))
    assert sleep.calls == [5, 5]
    assert notes == []
    assert failures == {}


def test_collect_raises_when_every_feed_is_skipped_for_time(tmp_path):
    feeds = [user_feed("First Blog", "https://first.example.com/feed.xml"), user_feed("Second Blog", "https://second.example.com/feed.xml")]
    with pytest.raises(collect.EverySourceUnreadable) as raised:
        collect.collect(tmp_path, RUN_DATE, NOW, 48, unreachable_page, read_source, settings=feeds_only_settings(), feeds=feeds,
                        sleep=RecordingSleep(), clock=SteppingClock(100))
    assert str(raised.value) == f"First Blog: {SKIPPED_FOR_TIME}; Second Blog: {SKIPPED_FOR_TIME}"


def test_collect_raises_when_one_feed_fails_and_the_other_is_skipped_for_time(tmp_path):
    feeds = [user_feed("First Blog", "https://first.example.com/feed.xml"), user_feed("Second Blog", "https://second.example.com/feed.xml")]
    with pytest.raises(collect.EverySourceUnreadable) as raised:
        collect.collect(tmp_path, RUN_DATE, NOW, 48, unreachable_page, read_source, settings=feeds_only_settings(), feeds=feeds,
                        sleep=RecordingSleep(), clock=SteppingClock(50))
    assert str(raised.value) == f"First Blog: HTTP 503; Second Blog: {SKIPPED_FOR_TIME}"


def test_collect_reads_feeds_with_the_short_feed_timeout_in_the_real_run(tmp_path, monkeypatch):
    lab_feed = user_feed("Lab Blog", "https://lab.example.com/feed.xml")
    requested = []

    def recording_http_get(url, headers=None, timeout=30):
        requested.append((url, timeout))
        return rss_feed([])

    monkeypatch.setattr(sources, "http_get", recording_http_get)
    collect.collect(tmp_path, RUN_DATE, NOW, 48, None, read_source, settings=feeds_only_settings(), feeds=[lab_feed], sleep=RecordingSleep())
    assert requested == [("https://lab.example.com/feed.xml", collect.FEED_FETCH_TIMEOUT_SECONDS)]
