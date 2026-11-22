import xml.etree.ElementTree as ElementTree
from datetime import datetime, timezone

import pytest

from ainews import feed, sources

SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://alphasignal.ai/news/newest-story</loc><lastmod>2026-10-04T16:01:43Z</lastmod></url>
<url><loc>https://alphasignal.ai/news/older_story</loc><lastmod>2026-10-03T09:00:00Z</lastmod></url>
<url><loc>https://alphasignal.ai/news/undated</loc></url>
<url><loc>https://alphasignal.ai/news/offset</loc><lastmod>2026-10-04T12:00:00+02:00</lastmod></url>
<url><loc>https://alphasignal.ai/news/stale</loc><lastmod>2026-09-30T08:02:42Z</lastmod></url>
<url><lastmod>2026-10-04T11:00:00Z</lastmod></url>
</urlset>"""
NOW = datetime(2026, 10, 4, 22, 0, tzinfo=timezone.utc)

ARTICLE_HTML = """<html><head>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"NewsArticle","citation":["https://huggingface.co/a/b?utm_source=alphasignal","https://arxiv.org/abs/2512.24157","https://huggingface.co/a/b"]}</script>
<script type="application/ld+json">{"@type":"BreadcrumbList","itemListElement":[]}</script>
<script type="application/ld+json">{broken json</script>
</head><body></body></html>"""


def story_urls(stories):
    urls = []
    for story in stories:
        urls.append(story["url"])
    return urls


def test_parse_sitemap_reads_every_news_entry_in_order():
    stories = feed.parse_sitemap(SITEMAP_XML)
    assert story_urls(stories) == [
        "https://alphasignal.ai/news/newest-story",
        "https://alphasignal.ai/news/older_story",
        "https://alphasignal.ai/news/undated",
        "https://alphasignal.ai/news/offset",
        "https://alphasignal.ai/news/stale",
    ]
    assert stories[0]["title"] == "Newest story"
    assert stories[1]["title"] == "Older story"
    assert stories[0]["published"] == datetime(2026, 10, 4, 16, 1, 43, tzinfo=timezone.utc)
    assert stories[2]["published"] is None
    assert stories[3]["published"] == datetime(2026, 10, 4, 10, 0, tzinfo=timezone.utc)


def sitemap_of(*locs):
    entries = ""
    for loc in locs:
        entries += f"<url><loc>{loc}</loc><lastmod>2026-10-04T12:00:00Z</lastmod></url>"
    return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>'


def test_parse_sitemap_keeps_only_alphasignal_news_articles():
    stories = feed.parse_sitemap(sitemap_of(
        "https://alphasignal.ai/news/keep-me",
        "https://alphasignal.ai/paper/x",
        "https://alphasignal.ai/repo/x",
        "https://alphasignal.ai/model/x",
        "https://alphasignal.ai/deep_dive/x",
        "https://alphasignal.ai/news/",
        "https://alphasignal.ai/news",
        "https://alphasignal.ai/news/a/b",
        "https://alphasignal.ai/?p=123",
        "https://example.com/news/other-host",
        "https://alphasignal.ai.example.com/news/lookalike",
        "https://alphasignal.ai/news/keep-me-too",
    ))
    assert story_urls(stories) == ["https://alphasignal.ai/news/keep-me", "https://alphasignal.ai/news/keep-me-too"]


def test_parse_sitemap_writes_every_news_link_in_one_form():
    stories = feed.parse_sitemap(sitemap_of(
        "http://alphasignal.ai/news/plain-http",
        "https://www.alphasignal.ai/news/with-www",
        "https://alphasignal.ai/news/trailing-slash/",
        "https://alphasignal.ai/news/with-query?utm_source=x",
    ))
    assert story_urls(stories) == [
        "https://alphasignal.ai/news/plain-http",
        "https://alphasignal.ai/news/with-www",
        "https://alphasignal.ai/news/trailing-slash",
        "https://alphasignal.ai/news/with-query",
    ]


def test_parse_sitemap_reads_lastmod_in_every_form_and_gives_none_for_a_bad_one():
    sitemap_xml = (
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>https://alphasignal.ai/news/z</loc><lastmod>2026-10-04T12:00:00Z</lastmod></url>"
        "<url><loc>https://alphasignal.ai/news/offset</loc><lastmod>2026-10-04T12:00:00+03:00</lastmod></url>"
        "<url><loc>https://alphasignal.ai/news/date-only</loc><lastmod>2026-10-04</lastmod></url>"
        "<url><loc>https://alphasignal.ai/news/bad</loc><lastmod>last tuesday</lastmod></url>"
        "</urlset>"
    )
    published = []
    for story in feed.parse_sitemap(sitemap_xml):
        published.append(story["published"])
    assert published == [
        datetime(2026, 10, 4, 12, 0, tzinfo=timezone.utc),
        datetime(2026, 10, 4, 9, 0, tzinfo=timezone.utc),
        datetime(2026, 10, 4, 0, 0, tzinfo=timezone.utc),
        None,
    ]


def test_parse_sitemap_makes_a_title_from_the_slug_words():
    stories = feed.parse_sitemap(sitemap_of("https://alphasignal.ai/news/runway-bets-200m-on-london", "https://alphasignal.ai/news/a_b-c"))
    assert stories[0]["title"] == "Runway bets 200m on london"
    assert stories[1]["title"] == "A b c"


def test_parse_sitemap_works_without_the_namespace():
    sitemap_xml = "<urlset><url><loc> https://alphasignal.ai/news/plain </loc><lastmod>2026-10-04T12:00:00Z</lastmod></url></urlset>"
    stories = feed.parse_sitemap(sitemap_xml)
    assert story_urls(stories) == ["https://alphasignal.ai/news/plain"]
    assert stories[0]["published"] == datetime(2026, 10, 4, 12, 0, tzinfo=timezone.utc)


def test_parse_sitemap_rejects_a_doctype_and_non_xml():
    with pytest.raises(ElementTree.ParseError, match="sitemap has a DOCTYPE"):
        feed.parse_sitemap('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><urlset/>')
    with pytest.raises(ElementTree.ParseError):
        feed.parse_sitemap("<html><body>Gone")


def test_select_new_stories_skips_seen_undated_and_stale_ones_oldest_first():
    seen = {"https://alphasignal.ai/news/older_story": "2026-10-04"}
    selected = feed.select_new_stories(feed.parse_sitemap(SITEMAP_XML), seen, NOW, since_hours=48)
    assert story_urls(selected) == [
        "https://alphasignal.ai/news/offset",
        "https://alphasignal.ai/news/newest-story",
    ]


def ld_json(block_text):
    return f'<script type="application/ld+json">{block_text}</script>'


def test_article_headline_and_date_reads_a_nested_graph():
    article_html = ld_json(
        '{"@context":"https://schema.org","@graph":[{"@type":"BreadcrumbList","itemListElement":[]},'
        '{"@type":"NewsArticle","headline":"  Runway bets big  ","datePublished":"2026-10-04T08:30:00Z"}]}'
    )
    assert feed.article_headline_and_date(article_html) == ("Runway bets big", datetime(2026, 10, 4, 8, 30, tzinfo=timezone.utc))


def test_article_headline_and_date_is_none_without_json_ld():
    assert feed.article_headline_and_date("<html><body>Nothing here</body></html>") == (None, None)


def test_article_headline_and_date_skips_bad_blocks_and_empty_or_bad_values():
    article_html = (
        ld_json("{broken json")
        + ld_json('{"headline":"   ","datePublished":"yesterday-ish"}')
        + ld_json('{"headline":42,"about":[{"headline":"Real headline"}],"datePublished":"2026-10-03"}')
    )
    assert feed.article_headline_and_date(article_html) == ("Real headline", datetime(2026, 10, 3, 0, 0, tzinfo=timezone.utc))


def test_article_headline_and_date_prefers_the_article_over_a_cited_work_in_an_earlier_block():
    article_html = (
        ld_json('{"@type":"WebPage","citation":[{"headline":"Old paper","datePublished":"2020-01-01"}]}')
        + ld_json('{"@type":"NewsArticle","headline":"The article","datePublished":"2026-10-04T08:30:00Z"}')
    )
    assert feed.article_headline_and_date(article_html) == ("The article", datetime(2026, 10, 4, 8, 30, tzinfo=timezone.utc))


def test_article_headline_and_date_returns_none_for_the_part_that_is_missing():
    assert feed.article_headline_and_date(ld_json('{"headline":"Only a headline"}')) == ("Only a headline", None)
    assert feed.article_headline_and_date(ld_json('{"datePublished":"2026-10-03T10:00:00Z"}')) == (
        None, datetime(2026, 10, 3, 10, 0, tzinfo=timezone.utc),
    )


def test_extract_citations_cleans_tracking_and_duplicates():
    assert feed.extract_citations(ARTICLE_HTML) == [
        "https://huggingface.co/a/b",
        "https://arxiv.org/abs/2512.24157",
    ]


def test_extract_citations_accepts_objects_and_single_strings():
    html_text = (
        '<script type="application/ld+json">{"@graph":['
        '{"citation":{"url":"https://github.com/o/r"}},'
        '{"citation":"https://x.com/u/status/1?utm_medium=x&s=20"},'
        '{"citation":"not a url"}]}</script>'
    )
    assert feed.extract_citations(html_text) == [
        "https://github.com/o/r",
        "https://x.com/u/status/1",
    ]


def test_extract_citations_without_json_ld_is_empty():
    assert feed.extract_citations("<html><body>No data</body></html>") == []


def test_extract_citations_drops_links_back_to_alphasignal():
    html_text = (
        '<script type="application/ld+json">{"citation":['
        '"https://github.com/o/r",'
        '"https://alphasignal.ai/news/another-story",'
        '"https://www.alphasignal.ai/topic/llms"]}</script>'
    )
    assert feed.extract_citations(html_text) == ["https://github.com/o/r"]


RSS_FEED = """<?xml version="1.0"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>My Blog</title>
<item><title>Full</title><link>https://example.com/full</link><pubDate>Sun, 01 Nov 2026 08:00:00 GMT</pubDate><description>short</description><content:encoded><![CDATA[<p>long body</p>]]></content:encoded></item>
<item><title>Brief</title><link>https://example.com/brief</link><dc:date>2026-11-01T09:30:00Z</dc:date><description>only description</description></item>
<item><title>No link</title><pubDate>Sun, 01 Nov 2026 08:00:00 GMT</pubDate></item>
</channel></rss>"""

ATOM_FEED = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>/r/LocalLLaMA</title>
<entry><title>With content</title><link rel="replies" href="https://example.com/replies"/><link rel="alternate" href="https://example.com/a"/><content type="html">&lt;p&gt;body&lt;/p&gt;</content><summary>sum</summary><published>2026-10-31T10:00:00+00:00</published><updated>2026-11-01T10:00:00+00:00</updated></entry>
<entry><title>Only updated</title><link href="https://example.com/b"/><summary>sum only</summary><updated>2026-11-01T08:00:00+00:00</updated></entry>
</feed>"""

RDF_FEED = """<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel><title>Old Style</title></channel>
<item><title>One</title><link>https://example.com/1</link><description>first</description><dc:date>2026-11-01T07:00:00+00:00</dc:date></item>
<item><title>Two</title><link>https://example.com/2</link><dc:date>2026-10-31T07:00:00Z</dc:date></item>
</rdf:RDF>"""


def test_parse_entries_reads_rss():
    title, entries = feed.parse_entries(RSS_FEED)
    assert title == "My Blog"
    assert story_urls(entries) == ["https://example.com/full", "https://example.com/brief"]
    assert entries[0]["title"] == "Full"
    assert entries[0]["text_html"] == "<p>long body</p>"
    assert entries[0]["published"] == datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)
    assert entries[1]["text_html"] == "only description"
    assert entries[1]["published"] == datetime(2026, 11, 1, 9, 30, tzinfo=timezone.utc)


def test_parse_entries_reads_atom():
    title, entries = feed.parse_entries(ATOM_FEED)
    assert title == "/r/LocalLLaMA"
    assert story_urls(entries) == ["https://example.com/a", "https://example.com/b"]
    assert entries[0]["text_html"] == "<p>body</p>"
    assert entries[0]["published"] == datetime(2026, 10, 31, 10, 0, tzinfo=timezone.utc)
    assert entries[1]["text_html"] == "sum only"
    assert entries[1]["published"] == datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)


def test_parse_entries_reads_rdf():
    title, entries = feed.parse_entries(RDF_FEED)
    assert title == "Old Style"
    assert story_urls(entries) == ["https://example.com/1", "https://example.com/2"]
    assert entries[0]["text_html"] == "first"
    assert entries[0]["published"] == datetime(2026, 11, 1, 7, 0, tzinfo=timezone.utc)
    assert entries[1]["published"] == datetime(2026, 10, 31, 7, 0, tzinfo=timezone.utc)


def test_parse_entries_keeps_an_rss_item_whose_atom_self_link_comes_before_its_link():
    feed_xml = (
        '<?xml version="1.0"?><rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"><channel><title>T</title>'
        '<item><title>Post</title><atom:link rel="self" href="https://example.com/self"/><link>https://example.com/a</link>'
        "<pubDate>Sun, 01 Nov 2026 08:00:00 GMT</pubDate></item></channel></rss>"
    )
    _, entries = feed.parse_entries(feed_xml)
    assert story_urls(entries) == ["https://example.com/a"]


def test_parse_entries_prefers_the_plain_title_over_a_media_title_before_it():
    feed_xml = (
        '<?xml version="1.0"?><rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>T</title>'
        "<item><media:title>Video caption</media:title><title>The headline</title><link>https://example.com/a</link>"
        "<pubDate>Sun, 01 Nov 2026 08:00:00 GMT</pubDate></item></channel></rss>"
    )
    _, entries = feed.parse_entries(feed_xml)
    assert entries[0]["title"] == "The headline"


def test_parse_entries_rejects_html():
    with pytest.raises(ElementTree.ParseError):
        feed.parse_entries("<html><body>hi</body></html>")


@pytest.mark.parametrize("bad_text", [
    '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss/>',
    '<?xml version="1.0"?><!doctype rss><rss/>',
    '<?xml version="1.0"?><!-- <rss> --><!DOCTYPE x [<!ENTITY a "aaaa">]><rss/>',
    "not xml",
    "<note/>",
])
def test_parse_entries_rejects(bad_text):
    with pytest.raises(ElementTree.ParseError):
        feed.parse_entries(bad_text)


def test_parse_entries_accepts_a_doctype_mentioned_inside_an_entry():
    feed_xml = (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>Blog</title><item><title>HTML tips</title>'
        "<link>https://example.com/html</link><description><![CDATA[Start with <!DOCTYPE html> always.]]></description>"
        "</item></channel></rss>"
    )
    title, entries = feed.parse_entries(feed_xml)
    assert entries[0]["text_html"] == "Start with <!DOCTYPE html> always."


def test_reddit_outside_link():
    content = ('submitted by <a href="https://www.reddit.com/user/x">/u/x</a> <br/> '
               '<span><a href="https://arxiv.org/abs/2610.1">[link]</a></span> '
               '<span><a href="https://www.reddit.com/r/LocalLLaMA/comments/abc/">[comments]</a></span>')
    assert feed.reddit_outside_link(content) == "https://arxiv.org/abs/2610.1"
    assert feed.reddit_outside_link('<a href="https://x.org/">text post</a>') is None


@pytest.mark.parametrize("url, expected", [
    ("https://www.reddit.com/r/x/.rss", True),
    ("https://old.reddit.com/r/x/.rss", True),
    ("https://reddit.com/r/x/.rss", True),
    ("https://notreddit.com/feed", False),
    ("https://example.com/reddit.com", False),
    ("https://redd.it/abc", True),
    ("https://i.redd.it/abc.png", True),
    ("https://v.redd.it/abc", True),
    ("https://preview.redd.it/abc.jpg", True),
    ("https://notredd.it/abc", False),
])
def test_is_reddit(url, expected):
    assert feed.is_reddit(url) is expected


class FlakyFetch:
    def __init__(self, failures):
        self.failures = failures
        self.calls = 0

    def __call__(self, url):
        self.calls += 1
        if self.calls <= self.failures:
            raise sources.SourceError("HTTP 429 Too Many Requests", status=429)
        return "<rss/>"


def test_fetch_feed_xml_paces_and_retries_reddit():
    sleeps = []
    xml_text = feed.fetch_feed_xml(FlakyFetch(failures=1), "https://www.reddit.com/r/x/.rss", sleeps.append, {"requested": True})
    assert xml_text == "<rss/>"
    assert sleeps == [5, 30]


def test_fetch_feed_xml_does_not_pause_for_the_first_reddit_request_but_marks_it():
    sleeps = []
    reddit_pacing = {"requested": False}
    feed.fetch_feed_xml(FlakyFetch(failures=0), "https://www.reddit.com/r/x/.rss", sleeps.append, reddit_pacing)
    assert sleeps == []
    assert reddit_pacing == {"requested": True}


def test_fetch_feed_xml_reraises_429_from_other_hosts_and_leaves_reddit_pacing_alone():
    sleeps = []
    reddit_pacing = {"requested": False}
    with pytest.raises(sources.SourceError):
        feed.fetch_feed_xml(FlakyFetch(failures=1), "https://example.com/feed.xml", sleeps.append, reddit_pacing)
    assert sleeps == []
    assert reddit_pacing == {"requested": False}


def test_fetch_feed_xml_reraises_a_second_reddit_429_and_still_marks_the_request():
    sleeps = []
    fetch_page = FlakyFetch(failures=2)
    reddit_pacing = {"requested": False}
    with pytest.raises(sources.SourceError):
        feed.fetch_feed_xml(fetch_page, "https://www.reddit.com/r/x/.rss", sleeps.append, reddit_pacing)
    assert fetch_page.calls == 2
    assert sleeps == [30]
    assert reddit_pacing == {"requested": True}


def test_has_dated_entry():
    assert feed.has_dated_entry([{"published": None}, {"published": "a time"}]) is True
    assert feed.has_dated_entry([{"published": None}]) is False
    assert feed.has_dated_entry([]) is False
