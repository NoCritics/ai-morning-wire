"""Find new stories and save their primary sources as raw text.

Usage: python collect.py [--root DIR] [--date YYYY-MM-DD] [--since-hours 48]
Stories come from the sources config.toml turns on: AlphaSignal (its articles' citations), AI stories on
Hacker News, the most upvoted Hugging Face Daily Papers and AI posts of the configured Telegram channels
that link outside Telegram, plus the recent entries of each feed in feeds.toml. A story whose source page is
already cited, today or in an earlier digest, is dropped as a duplicate; site front pages never count.
max_stories_per_day caps the rest, taking one story from each source (every feed is its own source) in turn.
Writes work/<date>/stories.json and work/<date>/sources/<story>/<n>-<kind>.txt.
Exit code 2 means every enabled source was unreadable, 3 a bad config.toml or feeds.toml; one source failing is only noted.
"""
import argparse
import json
import shutil
import sys
import time
import xml.etree.ElementTree as ElementTree
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ainews import config, discovery, feed, sources, store, urls

MAX_SOURCES_PER_STORY = 5
ALPHASIGNAL = "AlphaSignal"
MAX_SLUG_LENGTH = 80
FEED_STEP_MAX_SECONDS = 90  # the whole feed step, pauses included; the morning session runs collect.py with a 10-minute tool timeout
FEED_FETCH_TIMEOUT_SECONDS = 15
UNREADABLE_PAGE_ERRORS = (sources.SourceError, json.JSONDecodeError, KeyError, TypeError, ValueError)
BUILT_IN_SOURCES = {  # source name -> setting key, in the order the daily cap takes stories; feeds come after them
    ALPHASIGNAL: "alphasignal",
    discovery.HACKER_NEWS: "hacker_news",
    discovery.DAILY_PAPERS: "daily_papers",
    discovery.TELEGRAM: "telegram",
}


class EverySourceUnreadable(Exception):
    """Every source config.toml turns on failed outright. The message lists each source's error."""


class FeedTimeLimitReached(Exception):
    """The feed step's time budget is spent."""


def fetch_feed_page(url):
    return sources.http_get(url, timeout=FEED_FETCH_TIMEOUT_SECONDS)


def new_record(story, slug, via):
    record = {
        "slug": slug,
        "story_url": story["url"],
        "via": via,
        "headline": story["title"],
        "published": story["published"].date().isoformat(),
        "sources": [],
    }
    if story.get("note"):
        record["note"] = story["note"]
    return record


def unique_slug(slug, used_slugs):
    """The slug as lower-case letters, digits and hyphens cut to MAX_SLUG_LENGTH, with -2, -3, ... added (still within
    the limit) when another story already has it. Slugs name folders, and an AlphaSignal slug comes from a sitemap URL."""
    slug = urls.slugify(slug, MAX_SLUG_LENGTH)
    if slug == "":
        slug = "story"
    candidate = slug
    number = 2
    while candidate in used_slugs:
        suffix = f"-{number}"
        candidate = slug[:MAX_SLUG_LENGTH - len(suffix)] + suffix
        number += 1
    used_slugs.add(candidate)
    return candidate


def unexpected_error_text(error):
    return f"unexpected error: {type(error).__name__}: {error}"


def save_sources(root, work_dir, record, source_urls, read_source, post_text=None):
    """Reads and saves each source URL as <n>-<kind>.txt, then the story's own text, when given, as <n>-post.txt."""
    story_dir = work_dir / "sources" / record["slug"]
    if story_dir.resolve().parent != (work_dir / "sources").resolve():
        raise ValueError(f"slug {record['slug']!r} does not name a folder inside {work_dir / 'sources'}")
    if story_dir.exists():
        shutil.rmtree(story_dir)  # files of an earlier run must not reach the summarizer
    for number, source_url in enumerate(source_urls[:MAX_SOURCES_PER_STORY], start=1):
        source_record = {"url": source_url, "kind": sources.classify(source_url), "file": None, "error": None}
        try:
            kind, text = read_source(source_url)
            file_path = story_dir / f"{number}-{kind}.txt"
            store.write_text_atomic(file_path, sources.format_source_file(source_url, text))
            source_record["file"] = file_path.relative_to(root).as_posix()
        except sources.SourceError as error:
            source_record["error"] = str(error)
        except Exception as error:
            source_record["error"] = unexpected_error_text(error)
        record["sources"].append(source_record)
    if post_text is not None:
        post_path = story_dir / f"{len(source_urls[:MAX_SOURCES_PER_STORY]) + 1}-post.txt"
        store.write_text_atomic(post_path, sources.format_source_file(record["story_url"], sources.truncate(post_text)))
        record["sources"].append({"url": record["story_url"], "kind": "post", "file": post_path.relative_to(root).as_posix(), "error": None})


def published_source_urls(root):
    """Normalized URLs of the specific pages (not site front pages) that items already in the digest cite."""
    published_keys = set()
    for day in store.load_days(root / "data" / "days"):
        for item in day["items"]:
            source_urls = []
            for source in item["sources"]:
                source_urls.append(source["url"])
            published_keys.update(urls.specific_page_keys(source_urls))
    return published_keys


def json_source_stories(fetch_page, source_name, url, parse_stories, max_stories, notes, failures):
    """The stories of a JSON source, or [] after noting it and leaving it in failures when it cannot be read."""
    try:
        return parse_stories(json.loads(fetch_page(url)), max_stories)
    except UNREADABLE_PAGE_ERRORS as error:
        notes.append(f"{source_name} unreadable: {error}")
        failures[source_name] = str(error)
        return []


def extra_stories(fetch_page, now, since_hours, run_date, settings, notes, failures):
    """Hacker News, Daily Papers and Telegram stories, for the sources that are turned on. A source that
    cannot be read is noted, not fatal; one that failed outright is also left in failures (name -> error)."""
    found = []
    if settings["hacker_news"]:
        found.extend(json_source_stories(
            fetch_page,
            discovery.HACKER_NEWS,
            discovery.hacker_news_search_url(now, since_hours),
            discovery.hacker_news_stories,
            settings["hacker_news_max"],
            notes,
            failures,
        ))
    if settings["daily_papers"]:
        found.extend(json_source_stories(
            fetch_page,
            discovery.DAILY_PAPERS,
            discovery.daily_papers_url(run_date - timedelta(days=1)),
            discovery.daily_paper_stories,
            settings["daily_papers_max"],
            notes,
            failures,
        ))
    if settings["telegram"]:
        channel_errors = []
        for channel in settings["telegram_channels"]:
            try:
                found.extend(discovery.telegram_stories(telegram_channel_posts(fetch_page, channel, now, since_hours), now, since_hours))
            except (sources.SourceError, KeyError, TypeError, ValueError) as error:
                notes.append(f"{discovery.TELEGRAM} @{channel} unreadable: {error}")
                channel_errors.append(f"@{channel}: {error}")
        if len(channel_errors) > 0 and len(channel_errors) == len(settings["telegram_channels"]):
            failures[discovery.TELEGRAM] = ", ".join(channel_errors)
    return found


def feed_source_stories(fetch_page, feeds, now, since_hours, sleep, notes, failures, clock):
    """The recent stories of each feed in feeds.toml, fetched one at a time. A feed that cannot be fetched or
    parsed, or fails in any unexpected way, is noted and left in failures (name -> error), and the other feeds are
    still read; one with no dated entries is only noted.

    The whole step has a time budget of FEED_STEP_MAX_SECONDS (clock returns seconds), since the morning run has a
    time limit: once it is spent, each feed not yet fetched is skipped, and so is a feed whose next pause (between
    Reddit requests or before a retry) would go past it. A skipped feed is noted and left in failures."""
    found = []
    reddit_pacing = {"requested": False}
    start_seconds = clock()

    def sleep_within_the_time_budget(seconds):
        if clock() - start_seconds + seconds > FEED_STEP_MAX_SECONDS:
            raise FeedTimeLimitReached()
        sleep(seconds)

    for user_feed in feeds:
        try:
            if clock() - start_seconds >= FEED_STEP_MAX_SECONDS:
                raise FeedTimeLimitReached()
            feed_xml = feed.fetch_feed_xml(fetch_page, user_feed["url"], sleep_within_the_time_budget, reddit_pacing)
            _, entries = feed.parse_entries(feed_xml)
            if not feed.has_dated_entry(entries):
                notes.append(f"{user_feed['name']} feed has no dated entries")
                continue
            found.extend(discovery.feed_stories(entries, user_feed, now, since_hours))
        except FeedTimeLimitReached:
            notes.append(f"{user_feed['name']} feed skipped: time limit for feeds reached")
            failures[user_feed["name"]] = "skipped: time limit for feeds reached"
        except (sources.SourceError, ElementTree.ParseError) as error:
            notes.append(f"{user_feed['name']} feed unreadable: {error}")
            failures[user_feed["name"]] = str(error)
        except Exception as error:  # one odd feed must not stop the morning run
            error_text = unexpected_error_text(error)
            notes.append(f"{user_feed['name']} feed unreadable: {error_text}")
            failures[user_feed["name"]] = error_text
    return found


def telegram_channel_posts(fetch_page, channel, now, since_hours):
    """Preview pages of one channel, newest first, until the oldest post is outside the window.

    If an older page cannot be read, the posts already read are kept.
    """
    posts = []
    before = None
    for page_number in range(discovery.TELEGRAM_MAX_PAGES):
        try:
            page_html = fetch_page(discovery.telegram_preview_url(channel, before))
        except sources.SourceError:
            if before is None:
                raise
            break
        page_posts = discovery.telegram_posts(page_html)
        if len(page_posts) == 0:
            break
        posts.extend(page_posts)
        oldest_post = min(page_posts, key=lambda post: post["id"])
        if oldest_post["published"] < now - timedelta(hours=since_hours):
            break
        before = oldest_post["id"]
    return posts


def pick_round_robin(candidates, max_stories, claimed_keys, source_names, resolve_candidate=None):
    """Up to max_stories of the (record, source_urls, source_keys) candidates, taking one from each source in turn
    (source_names order), each source's own order kept.

    A candidate whose source_keys are already in claimed_keys is a duplicate: it is skipped without using a slot. Picking a candidate claims its source_keys, so only stories that
    survive the cap can make another story a duplicate. A candidate whose source_keys are None is not resolved yet:
    resolve_candidate(candidate) returns it with its source_urls and source_keys filled in, or None to skip it
    without using a slot. Returns (picked, duplicates), both in candidate order.
    """
    remaining_by_source = []
    for via in source_names:
        remaining = []
        for index, candidate in enumerate(candidates):
            if candidate[0]["via"] == via:
                remaining.append((index, candidate))
        remaining_by_source.append(remaining)
    claimed_keys = set(claimed_keys)
    picked_with_index = []
    duplicates_with_index = []
    while len(picked_with_index) < max_stories:
        any_remaining = False
        for remaining in remaining_by_source:
            if len(remaining) > 0:
                any_remaining = True
            while len(remaining) > 0 and len(picked_with_index) < max_stories:
                index, candidate = remaining.pop(0)
                if candidate[2] is None:
                    candidate = resolve_candidate(candidate)
                    if candidate is None:
                        continue
                if not claimed_keys.isdisjoint(candidate[2]):
                    duplicates_with_index.append((index, candidate))
                    continue
                picked_with_index.append((index, candidate))
                claimed_keys.update(candidate[2])
                break
        if not any_remaining:
            break
    picked_with_index.sort(key=lambda pair: pair[0])
    duplicates_with_index.sort(key=lambda pair: pair[0])
    picked = []
    for index, candidate in picked_with_index:
        picked.append(candidate)
    duplicates = []
    for index, candidate in duplicates_with_index:
        duplicates.append(candidate)
    return picked, duplicates


def collect(root, run_date, now, since_hours, fetch_page=None, read_source=None, settings=None, feeds=None, sleep=None, clock=None):
    """Returns (records, notes). Raises config.ConfigError when no source (built-in or feed) is turned on or a
    config file is bad, and EverySourceUnreadable when every source that is turned on failed outright or was
    skipped for lack of time. Feeds are read with fetch_page, or with fetch_feed_page when none is given."""
    feed_fetch_page = fetch_page
    if fetch_page is None:
        fetch_page = sources.http_get
        feed_fetch_page = fetch_feed_page
    if clock is None:
        clock = time.monotonic
    if read_source is None:
        read_source = sources.read_source
    if settings is None:
        settings = config.load_config(root)
    if feeds is None:
        feeds = config.load_feeds(root)
    if sleep is None:
        sleep = time.sleep
    enabled_sources = []
    for source_name, setting_key in BUILT_IN_SOURCES.items():
        if settings[setting_key]:
            enabled_sources.append(source_name)
    for user_feed in feeds:
        enabled_sources.append(user_feed["name"])
    if len(enabled_sources) == 0:
        raise config.ConfigError("no source is turned on in [sources] and feeds.toml has no feeds")
    work_dir = root / "work" / run_date.isoformat()
    seen = store.load_seen(root / "data" / "seen.json")
    published_keys = published_source_urls(root)
    candidates = []
    notes = []
    failures = {}
    used_slugs = set()
    alphasignal_stories = []
    if settings["alphasignal"]:
        try:
            alphasignal_stories = feed.select_new_stories(feed.parse_sitemap(fetch_page(feed.SITEMAP_URL)), seen, now, since_hours)
        except (sources.SourceError, ElementTree.ParseError) as error:
            notes.append(f"{ALPHASIGNAL} sitemap unreadable: {error}")
            failures[ALPHASIGNAL] = str(error)
    for story in alphasignal_stories:  # the article page, which lists the sources, is read only if the cap reaches the story
        record = new_record(story, unique_slug(sources.path_parts(story["url"])[-1], used_slugs), ALPHASIGNAL)
        candidates.append((record, None, None))
    skip_notes = []

    def resolve_alphasignal_candidate(candidate):
        record = candidate[0]
        try:
            article_html = fetch_page(record["story_url"])
            citation_urls = feed.extract_citations(article_html)
            headline, published = feed.article_headline_and_date(article_html)
        except sources.SourceError as error:
            skip_notes.append(f"{ALPHASIGNAL} story skipped, article page unreadable: {error}: {record['headline']}")
            return None
        except Exception as error:
            skip_notes.append(f"{ALPHASIGNAL} story skipped, article page unreadable: {unexpected_error_text(error)}: {record['headline']}")
            return None
        if published is not None and published < now - timedelta(hours=since_hours):  # a lastmod moves when an article is edited
            skip_notes.append(f"{ALPHASIGNAL} story skipped, published before the window: {record['headline']}")
            return None
        if headline is not None:
            record["headline"] = headline
        if published is not None:
            record["published"] = published.date().isoformat()
        if len(citation_urls) == 0:
            skip_notes.append(f"{ALPHASIGNAL} story skipped, article lists no sources: {record['headline']}")
            return None
        return record, citation_urls, urls.specific_page_keys(citation_urls)

    extra_notes = []
    found_stories = extra_stories(fetch_page, now, since_hours, run_date, settings, extra_notes, failures)
    found_stories.extend(feed_source_stories(feed_fetch_page, feeds, now, since_hours, sleep, extra_notes, failures, clock))
    post_texts = {}  # slug -> a feed entry's own text, saved as a source file but never written to stories.json
    for story in found_stories:
        if story["url"] in seen or story["published"] is None:
            continue
        record = new_record(story, unique_slug(story["slug"], used_slugs), story["via"])
        if story.get("post_text") is not None:
            post_texts[record["slug"]] = story["post_text"]
        key_urls = story["source_urls"]
        if len(key_urls) == 0:  # a text post: the post itself is the page other stories must not repeat
            key_urls = [story["url"]]
        candidates.append((record, story["source_urls"], urls.specific_page_keys(key_urls)))
    if len(failures) == len(enabled_sources):
        error_texts = []
        for source_name in enabled_sources:
            error_texts.append(f"{source_name}: {failures[source_name]}")
        raise EverySourceUnreadable("; ".join(error_texts))
    picked, duplicates = pick_round_robin(candidates, settings["max_stories_per_day"], published_keys, enabled_sources, resolve_alphasignal_candidate)
    notes.extend(skip_notes)
    notes.extend(extra_notes)
    for record, source_urls, source_keys in duplicates:
        if record["via"] in BUILT_IN_SOURCES:
            notes.append(f"{record['via']} story already covered: {record['headline']}")
        else:  # a feed's headline is untrusted text, so the morning session's notes get its link instead
            notes.append(f"{record['via']} story already covered: {record['story_url']}")
    records = []
    for record, source_urls, source_keys in picked:
        records.append(record)
        save_sources(root, work_dir, record, source_urls, read_source, post_texts.get(record["slug"]))
    store.write_json_atomic(work_dir / "stories.json", records)
    return records, notes


def has_readable_source(record):
    for source_record in record["sources"]:
        if source_record["file"] is not None:
            return True
    return False


def main():
    store.use_utf8_console()
    parser = argparse.ArgumentParser(description="Collect new stories and their primary sources.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--date", type=date.fromisoformat, default=date.today())
    parser.add_argument("--since-hours", type=int, default=48)
    arguments = parser.parse_args()
    log_path = arguments.root / "data" / "runs.log"
    try:
        records, notes = collect(arguments.root, arguments.date, datetime.now(timezone.utc), arguments.since_hours)
    except EverySourceUnreadable as error:
        store.append_run_log(log_path, f"collect failed: every enabled source unreadable: {error}")
        print(f"collect failed: every enabled source unreadable: {error}", file=sys.stderr)
        return 2
    except config.ConfigError as error:
        store.append_run_log(log_path, f"collect failed: config: {error}")
        print(f"collect failed: config: {error}", file=sys.stderr)
        return 3
    readable_count = 0
    problems = []
    counts_by_source = {}
    for record in records:
        counts_by_source[record["via"]] = counts_by_source.get(record["via"], 0) + 1
        if has_readable_source(record):
            readable_count += 1
        else:
            problems.append(f"{record['slug']} (no source could be read)")
    breakdown = []
    for via, count in counts_by_source.items():
        breakdown.append(f"{via} {count}")
    summary = f"collected: {len(records)} new stories ({', '.join(breakdown) or 'none'}), {readable_count} with readable sources"
    if problems:
        summary += "; unreadable: " + "; ".join(problems)
    store.append_run_log(log_path, summary)
    print(summary)
    for note in notes:
        store.append_run_log(log_path, f"collect note: {note}")
        print(f"note: {note}")
    print(f"Details: work/{arguments.date.isoformat()}/stories.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
