"""Walk through adding and removing the feeds in feeds.toml.

Usage: python feeds.py setup [--root DIR] [--list-only]
Lists the current feeds, offers to remove some, then adds subreddits and pasted feed links, checking each one
by reading it once. feeds.toml is written only when something changed. With --list-only it just lists the feeds.
Exit code 3 means feeds.toml exists but does not load, or the new one would not load; the file is left untouched.
"""
import argparse
import json
import re
import sys
import time
import unicodedata
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from ainews import config, feed, sources, store, urls

SUBREDDIT_NAME = re.compile(r"[A-Za-z0-9_]{2,21}")
MAX_SHOWN_TITLE_CHARS = 100
NEWEST_TITLES_SHOWN = 3
TERMS_NOTE = (
    "Each site's terms apply to automated reading, and you are responsible for the feeds you add."
)
REDDIT_TERMS_WARNING = (
    "Reddit's User Agreement (effective 2026-07-01, section 7, read 2026-11-01) forbids accessing or collecting data "
    "from its services by automated means except as its terms or a separate agreement permit, conditionally allows "
    "crawling within its robots.txt, and prohibits scraping without prior written consent. "
    "Its Data API Terms (section 3.1) say that if you are interested in using the Data APIs \"for commercial purposes, "
    "research in excess of rate limits, or for any use that is not expressly permitted under the Data API Terms, then "
    "you will need to enter into a separate agreement\". "
    "robots.txt could not be read on 2026-11-01 (Reddit answered 403), so whether a feed request is permitted is unverified. "
    "This tool makes one feed request per subreddit per run (a second after a 429), with no login; whether that is "
    "allowed is your call."
)
REDDIT_THROTTLE_WARNING = (
    "Reddit throttles unauthenticated feed requests, so a morning can miss a subreddit."
)
FEEDS_FILE_HEADER = (
    "# Your own feeds for the AI Morning Wire. Edit by hand or run: python feeds.py setup\n"
    "# ai_only = true keeps only AI stories; max is the most stories taken from the feed per day.\n"
)


def subreddit_name(typed):
    """The bare name of a subreddit typed as LocalLLaMA, r/LocalLLaMA or /r/LocalLLaMA, or None for a bad name."""
    name = typed.strip().removeprefix("/").removeprefix("r/")
    if SUBREDDIT_NAME.fullmatch(name) is None:
        return None
    return name


def without_control_characters(text):
    """The text without control, format and other Unicode category C characters, which TOML strings cannot hold."""
    kept_characters = []
    for character in text:
        if unicodedata.category(character).startswith("C"):
            continue
        kept_characters.append(character)
    return "".join(kept_characters)


def plain_text(text):
    """Text from an untrusted feed made safe to print: control characters removed, cut to about 100 characters."""
    cleaned = without_control_characters(text).strip()
    if len(cleaned) > MAX_SHOWN_TITLE_CHARS:
        cleaned = cleaned[:MAX_SHOWN_TITLE_CHARS] + "..."
    return cleaned


def check_feed(url, fetch_page, sleep, reddit_pacing):
    """Reads the feed once: its title, up to three newest entry titles and whether its entries carry dates.

    Raises sources.SourceError when it cannot be fetched and ElementTree.ParseError when it is not a feed.
    """
    feed_xml = feed.fetch_feed_xml(fetch_page, url, sleep, reddit_pacing)
    title, entries = feed.parse_entries(feed_xml)
    newest_titles = []
    for entry in entries[:NEWEST_TITLES_SHOWN]:
        newest_titles.append(entry["title"])
    return {"title": title, "newest_titles": newest_titles, "dated": feed.has_dated_entry(entries)}


def format_feeds_toml(feeds):
    text = FEEDS_FILE_HEADER
    for feed_settings in feeds:
        text += "\n[[feed]]\n"
        text += f"name = {json.dumps(feed_settings['name'], ensure_ascii=False)}\n"
        text += f"url = {json.dumps(feed_settings['url'], ensure_ascii=False)}\n"
        text += f"ai_only = {'true' if feed_settings['ai_only'] else 'false'}\n"
        text += f"max = {feed_settings['max']}\n"
    return text


def show_feed_list(feeds, show):
    if len(feeds) == 0:
        show("No feeds yet.")
        return
    show("Your feeds:")
    for number, feed_settings in enumerate(feeds, start=1):
        kind = "AI only" if feed_settings["ai_only"] else "everything"
        show(f"  {number}. {plain_text(feed_settings['name'])} — {feed_settings['url']} — {kind}")


def try_check(url, fetch_page, sleep, reddit_pacing):
    """(result, None) when the feed read fine, or (None, the reason) when it did not."""
    try:
        return check_feed(url, fetch_page, sleep, reddit_pacing), None
    except sources.SourceError as error:
        return None, f"not found or blocked: {plain_text(str(error))}"
    except ElementTree.ParseError as error:
        return None, f"not a feed: {plain_text(str(error))}"
    except Exception as error:
        return None, f"could not read this feed: {type(error).__name__}: {plain_text(str(error))}"


def ask_whether_ai_only(ask, label):
    """True for AI stories only (the default), False for everything."""
    while True:
        answer = ask(f"Only AI stories from {label}, or everything? [A/e] ").strip().lower()
        if answer in ("", "a", "ai"):
            return True
        if answer in ("e", "everything"):
            return False
        # Anything else: ask again.


def ask_numbers_to_remove(feeds, ask, show):
    """The feeds left after the user's removals."""
    answer = ask("Remove any? Type their numbers separated by spaces, or press Enter to keep all. ")
    numbers_to_remove = []
    for word in answer.split():
        if word.isdecimal() and 1 <= int(word) <= len(feeds):
            numbers_to_remove.append(int(word))
        else:
            show(f"Ignoring '{plain_text(word)}': there is no feed with that number.")
    remaining = []
    for number, feed_settings in enumerate(feeds, start=1):
        if number not in numbers_to_remove:
            remaining.append(feed_settings)
    return remaining


def names_in_use(feeds):
    """The feed names in letter-case-folded form, for comparing without regard to case."""
    names = []
    for feed_settings in feeds:
        names.append(feed_settings["name"].casefold())
    return names


def is_reserved_name(name):
    for reserved_name in config.RESERVED_FEED_NAMES:
        if name.casefold() == reserved_name.casefold():
            return True
    return False


def is_feed_link_in_use(feeds, link):
    """True when a feed already has this link, ignoring scheme, www., host letter case, a trailing slash and tracking parameters."""
    for feed_settings in feeds:
        if urls.normalize_url(feed_settings["url"]) == urls.normalize_url(link):
            return True
    return False


def add_subreddits(feeds, ask, show, fetch_page, sleep, reddit_pacing):
    answer = ask("Add subreddits? Type names separated by spaces, or press Enter to skip. ")
    for typed_name in answer.split():
        name = subreddit_name(typed_name)
        if name is None:
            show(f"'{plain_text(typed_name)}' is not a subreddit name (2 to 21 letters, digits or underscores).")
            continue
        feed_name = "r/" + name
        url = f"https://www.reddit.com/r/{name}/.rss"
        if feed_name.casefold() in names_in_use(feeds):
            show(f"{feed_name} is already in your feeds.")
            continue
        result, problem = try_check(url, fetch_page, sleep, reddit_pacing)
        if problem is not None:
            show(f"Skipping {feed_name}: {problem}")
            continue
        ai_only = ask_whether_ai_only(ask, feed_name)
        feeds.append({"name": feed_name, "url": url, "ai_only": ai_only, "max": config.FEED_DEFAULT_MAX})
        show(f"Added {feed_name}.")


def ask_feed_name(feeds, default_name, ask, show):
    """The name for a new feed, or None when no usable name was given."""
    while True:
        typed = without_control_characters(ask(f"Name for this feed [{default_name}]: ")).strip()
        name = typed or default_name
        if is_reserved_name(name):
            show(f"'{plain_text(name)}' is the name of a built-in source, pick another.")
        elif name.casefold() in names_in_use(feeds):
            show(f"You already have a feed named '{plain_text(name)}', pick another.")
        else:
            return name
        if typed == "":
            show("Skipping this feed: it has no usable default name.")
            return None


def add_pasted_feeds(feeds, ask, show, fetch_page, sleep, reddit_pacing):
    while True:
        link = without_control_characters(ask("Add a feed? Paste its link, or press Enter to finish. ")).strip()
        if link == "":
            return
        if not urls.is_web_url(link):
            show("Only http:// and https:// links work.")
            continue
        if is_feed_link_in_use(feeds, link):
            show("That feed is already in your feeds.")
            continue
        result, problem = try_check(link, fetch_page, sleep, reddit_pacing)
        if problem is not None:
            show(problem)
            continue
        show(f"Feed title: {plain_text(result['title']) or '(none)'}")
        for newest_title in result["newest_titles"]:
            show(f"  newest: {plain_text(newest_title)}")
        if not result["dated"]:
            show("This feed has no dates on its entries, so it won't deliver any stories.")
            keep = ask("Keep it anyway? [y/N] ").strip().lower()
            if keep not in ("y", "yes"):
                continue
        default_name = plain_text(result["title"]) or urls.host_of(link)
        name = ask_feed_name(feeds, default_name, ask, show)
        if name is None:
            continue
        ai_only = ask_whether_ai_only(ask, name)
        feeds.append({"name": name, "url": link, "ai_only": ai_only, "max": config.FEED_DEFAULT_MAX})
        show(f"Added {plain_text(name)}.")


def run_setup(root, ask, show, fetch_page, sleep, list_only):
    try:
        existing_feeds = config.load_feeds(root)
    except config.ConfigError as error:
        show(f"{error}")
        show("Fix feeds.toml (or move it aside) and run this again. Nothing was changed.")
        return 3
    show_feed_list(existing_feeds, show)
    if list_only:
        return 0
    feeds = list(existing_feeds)  # a copy: the add steps append to it, and the end compares it with the file's feeds
    if len(feeds) > 0:
        feeds = ask_numbers_to_remove(feeds, ask, show)
    show(TERMS_NOTE)
    show(REDDIT_TERMS_WARNING)
    show(REDDIT_THROTTLE_WARNING)
    reddit_pacing = {"requested": False}
    add_subreddits(feeds, ask, show, fetch_page, sleep, reddit_pacing)
    add_pasted_feeds(feeds, ask, show, fetch_page, sleep, reddit_pacing)
    if feeds == existing_feeds:
        show("No changes.")
        return 0
    feeds_text = format_feeds_toml(feeds)
    try:
        saved_feeds = config.feeds_from_text(feeds_text)
    except config.ConfigError as error:
        show(f"The new feeds.toml would not load, so nothing was saved: {error}")
        return 3
    store.write_text_atomic(root / "feeds.toml", feeds_text)
    show("Saved feeds.toml.")
    show_feed_list(saved_feeds, show)
    return 0


def ask_on_console(prompt):
    try:
        return input(prompt)
    except EOFError:
        return ""


def main(argv=None):
    store.use_utf8_console()
    parser = argparse.ArgumentParser(description="Add and remove your own feeds.")
    parser.add_argument("command", choices=["setup"])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--list-only", action="store_true")
    arguments = parser.parse_args(argv)
    try:
        return run_setup(arguments.root, ask_on_console, print, sources.http_get, time.sleep, arguments.list_only)
    except Exception as error:
        print(f"feeds setup failed: unexpected error: {type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
