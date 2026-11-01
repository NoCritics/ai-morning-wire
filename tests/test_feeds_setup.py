import pytest

import feeds
from ainews import config, sources

DATED_FEED = """<?xml version="1.0"?><rss version="2.0"><channel><title>Example Blog</title>
<item><title>First post</title><link>https://example.com/1</link><pubDate>Sun, 04 Oct 2026 16:00:00 GMT</pubDate></item>
<item><title>Second post</title><link>https://example.com/2</link><pubDate>Sat, 03 Oct 2026 16:00:00 GMT</pubDate></item>
</channel></rss>"""
UNDATED_FEED = """<?xml version="1.0"?><rss version="2.0"><channel><title>Undated Blog</title>
<item><title>Only post</title><link>https://undated.example.org/1</link></item>
</channel></rss>"""
NON_ASCII_FEED = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Блог про ИИ</title>
<item><title>Пост</title><link>https://example.ru/1</link><pubDate>Sun, 04 Oct 2026 16:00:00 GMT</pubDate></item>
</channel></rss>"""
RESERVED_TITLE_FEED = DATED_FEED.replace("Example Blog", "Hacker News")
SUBREDDIT_FEED = DATED_FEED.replace("Example Blog", "LocalLLaMA")
EXISTING_FILE = """[[feed]]
name = "Old One"
url = "https://old.example.com/feed"
ai_only = true
max = 7

[[feed]]
name = "Old Two"
url = "https://older.example.com/feed"
ai_only = false
max = 2
"""
BLOG_URL = "https://example.com/feed"


class ScriptedAsk:
    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if len(self.answers) == 0:
            return ""
        return self.answers.pop(0)


class Shown:
    def __init__(self):
        self.lines = []

    def __call__(self, text):
        self.lines.append(text)

    def text(self):
        return "\n".join(self.lines)


class FakePages:
    def __init__(self, pages):
        self.pages = pages

    def __call__(self, url):
        if url not in self.pages:
            raise sources.SourceError("HTTP 404", status=404)
        return self.pages[url]


class Sleeps:
    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)


def run(root, answers, pages, list_only=False):
    ask = ScriptedAsk(answers)
    shown = Shown()
    sleeps = Sleeps()
    code = feeds.run_setup(root, ask, shown, FakePages(pages), sleeps, list_only)
    return code, shown, sleeps, ask


@pytest.mark.parametrize("typed", ["LocalLLaMA", "r/LocalLLaMA", "/r/LocalLLaMA"])
def test_subreddit_name(typed):
    assert feeds.subreddit_name(typed) == "LocalLLaMA"


@pytest.mark.parametrize("typed", ["a", "bad name", "x" * 22])
def test_subreddit_name_rejects_bad_names(typed):
    assert feeds.subreddit_name(typed) is None


def test_setup_adds_a_subreddit_and_a_feed(tmp_path):
    pages = {"https://www.reddit.com/r/LocalLLaMA/.rss": SUBREDDIT_FEED, BLOG_URL: DATED_FEED}
    code, shown, sleeps, ask = run(tmp_path, ["LocalLLaMA", "", BLOG_URL, "", "e", ""], pages)
    assert code == 0
    assert config.load_feeds(tmp_path) == [
        {"name": "r/LocalLLaMA", "url": "https://www.reddit.com/r/LocalLLaMA/.rss", "ai_only": True, "max": 5},
        {"name": "Example Blog", "url": BLOG_URL, "ai_only": False, "max": 5},
    ]
    assert "First post" in shown.text()


def test_setup_removes_a_feed_by_number(tmp_path):
    (tmp_path / "feeds.toml").write_text(EXISTING_FILE, encoding="utf-8")
    code, shown, sleeps, ask = run(tmp_path, ["1 9"], {})
    assert code == 0
    assert config.load_feeds(tmp_path) == [
        {"name": "Old Two", "url": "https://older.example.com/feed", "ai_only": False, "max": 2},
    ]
    assert "9" in shown.text()


def test_setup_keeps_max_of_remaining_feeds(tmp_path):
    (tmp_path / "feeds.toml").write_text(EXISTING_FILE, encoding="utf-8")
    run(tmp_path, ["2"], {})
    assert config.load_feeds(tmp_path)[0]["max"] == 7


def test_setup_writes_nothing_when_nothing_changes(tmp_path):
    code, shown, sleeps, ask = run(tmp_path, [], {})
    assert code == 0
    assert not (tmp_path / "feeds.toml").exists()


def test_setup_list_only_never_asks(tmp_path):
    (tmp_path / "feeds.toml").write_text(EXISTING_FILE, encoding="utf-8")

    def ask_that_fails(prompt):
        raise AssertionError("asked: " + prompt)

    shown = Shown()
    code = feeds.run_setup(tmp_path, ask_that_fails, shown, FakePages({}), Sleeps(), True)
    assert code == 0
    assert "Old One" in shown.text()


def test_setup_rejects_a_page_that_is_not_a_feed(tmp_path):
    pages = {"https://example.com/page": "<html><body>hi</body></html>", BLOG_URL: DATED_FEED}
    code, shown, sleeps, ask = run(tmp_path, ["", "https://example.com/page", BLOG_URL, "", ""], pages)
    assert code == 0
    assert "not a feed" in shown.text()
    assert config.load_feeds(tmp_path)[0]["url"] == BLOG_URL


def test_setup_shows_not_found_pages(tmp_path):
    code, shown, sleeps, ask = run(tmp_path, ["", "https://missing.example.com/feed"], {})
    assert "not found or blocked" in shown.text()
    assert not (tmp_path / "feeds.toml").exists()


def test_setup_survives_an_odd_failure(tmp_path):
    def broken_fetch(url):
        raise RuntimeError("boom")

    shown = Shown()
    code = feeds.run_setup(tmp_path, ScriptedAsk(["", BLOG_URL]), shown, broken_fetch, Sleeps(), False)
    assert code == 0
    assert "could not read this feed: RuntimeError: boom" in shown.text()


@pytest.mark.parametrize("keep_answer,expected_count", [("y", 1), ("n", 0)])
def test_setup_warns_about_an_undated_feed(tmp_path, keep_answer, expected_count):
    url = "https://undated.example.org/feed"
    code, shown, sleeps, ask = run(tmp_path, ["", url, keep_answer, "", ""], {url: UNDATED_FEED})
    assert code == 0
    assert "won't deliver" in shown.text()
    assert len(config.load_feeds(tmp_path)) == expected_count


class RecordingPages:
    def __init__(self):
        self.requested = []

    def __call__(self, url):
        self.requested.append(url)
        return DATED_FEED


def test_setup_does_not_add_a_subreddit_that_differs_only_in_letter_case(tmp_path):
    existing_file = (
        '[[feed]]\nname = "r/LocalLLaMA"\nurl = "https://www.reddit.com/r/LocalLLaMA/.rss"\nai_only = true\nmax = 5\n'
    )
    (tmp_path / "feeds.toml").write_text(existing_file, encoding="utf-8")
    pages = RecordingPages()
    code = feeds.run_setup(tmp_path, ScriptedAsk(["", "localllama", ""]), Shown(), pages, Sleeps(), False)
    assert code == 0
    assert pages.requested == []
    assert (tmp_path / "feeds.toml").read_text(encoding="utf-8") == existing_file


@pytest.mark.parametrize("pasted_link", [
    "https://old.example.com/feed",
    "https://old.example.com/feed/",
    "https://OLD.example.com/feed",
    "http://www.old.example.com/feed",
])
def test_setup_refuses_a_link_that_is_already_in_the_feeds(tmp_path, pasted_link):
    (tmp_path / "feeds.toml").write_text(EXISTING_FILE, encoding="utf-8")
    pages = RecordingPages()
    shown = Shown()
    code = feeds.run_setup(tmp_path, ScriptedAsk(["", "", pasted_link, ""]), shown, pages, Sleeps(), False)
    assert code == 0
    assert pages.requested == []
    assert "That feed is already in your feeds." in shown.text()
    assert len(config.load_feeds(tmp_path)) == 2


@pytest.mark.parametrize("bad_name", ["Hacker News", "Old One", "hacker news", "OLD one"])
def test_setup_rejects_a_reserved_or_duplicate_name(tmp_path, bad_name):
    (tmp_path / "feeds.toml").write_text(EXISTING_FILE, encoding="utf-8")
    pages = {BLOG_URL: DATED_FEED}
    code, shown, sleeps, ask = run(tmp_path, ["", "", BLOG_URL, bad_name, "Fresh Name", "", ""], pages)
    assert code == 0
    names = []
    for saved_feed in config.load_feeds(tmp_path):
        names.append(saved_feed["name"])
    assert names == ["Old One", "Old Two", "Fresh Name"]


def test_setup_skips_a_feed_whose_default_name_is_reserved(tmp_path):
    pages = {BLOG_URL: RESERVED_TITLE_FEED}
    code, shown, sleeps, ask = run(tmp_path, ["", BLOG_URL, "", ""], pages)
    assert code == 0
    assert not (tmp_path / "feeds.toml").exists()


def test_setup_leaves_a_broken_feeds_file_alone(tmp_path):
    broken = b"[[feed]]\nname = \n"
    (tmp_path / "feeds.toml").write_bytes(broken)
    code, shown, sleeps, ask = run(tmp_path, [], {})
    assert code == 3
    assert (tmp_path / "feeds.toml").read_bytes() == broken
    assert "feeds.toml" in shown.text()


def test_setup_treats_end_of_input_as_enter(tmp_path):
    (tmp_path / "feeds.toml").write_text(EXISTING_FILE, encoding="utf-8")
    original = (tmp_path / "feeds.toml").read_bytes()
    code, shown, sleeps, ask = run(tmp_path, [], {})
    assert code == 0
    assert (tmp_path / "feeds.toml").read_bytes() == original


def test_setup_keeps_non_ascii_feed_names(tmp_path):
    url = "https://example.ru/feed"
    code, shown, sleeps, ask = run(tmp_path, ["", url, "", "", ""], {url: NON_ASCII_FEED})
    assert code == 0
    assert config.load_feeds(tmp_path)[0]["name"] == "Блог про ИИ"
    assert "Блог про ИИ" in (tmp_path / "feeds.toml").read_text(encoding="utf-8")


def test_setup_paces_two_subreddits(tmp_path):
    pages = {
        "https://www.reddit.com/r/LocalLLaMA/.rss": SUBREDDIT_FEED,
        "https://www.reddit.com/r/MachineLearning/.rss": SUBREDDIT_FEED,
    }
    code, shown, sleeps, ask = run(tmp_path, ["LocalLLaMA MachineLearning", "", ""], pages)
    assert code == 0
    assert sleeps.calls == [5]
    assert len(config.load_feeds(tmp_path)) == 2


def test_setup_strips_control_characters_from_a_typed_name_and_a_pasted_link(tmp_path):
    code, shown, sleeps, ask = run(tmp_path, ["", "https://example.com/\x07feed\x7f", "Lab\x7fBlog\x1b", "", ""], {BLOG_URL: DATED_FEED})
    assert code == 0
    assert config.load_feeds(tmp_path) == [{"name": "LabBlog", "url": BLOG_URL, "ai_only": True, "max": 5}]


def test_setup_writes_nothing_when_the_new_file_would_not_load(tmp_path, monkeypatch):
    (tmp_path / "feeds.toml").write_text(EXISTING_FILE, encoding="utf-8")
    original = (tmp_path / "feeds.toml").read_bytes()

    def broken_format(feeds_list):
        return '[[feed]]\nname = "Lab\x7fBlog"\nurl = "https://example.com/feed"\n'

    monkeypatch.setattr(feeds, "format_feeds_toml", broken_format)
    code, shown, sleeps, ask = run(tmp_path, ["2"], {})
    assert code == 3
    assert (tmp_path / "feeds.toml").read_bytes() == original
    assert "The new feeds.toml would not load, so nothing was saved: feeds.toml is not valid TOML" in shown.text()


def test_plain_text_removes_control_characters_and_truncates():
    cleaned = feeds.plain_text("a\x1b[31mb\nc" + "x" * 200)
    assert "\x1b" not in cleaned
    assert "\n" not in cleaned
    assert len(cleaned) <= 103
