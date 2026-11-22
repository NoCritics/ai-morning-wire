"""Story discovery: AlphaSignal's news sitemap and the headline, date and citation list on each article page."""
import json
import re
import xml.etree.ElementTree as ElementTree
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

from ainews import sources, urls

SITEMAP_URL = "https://alphasignal.ai/sitemaps/news.xml"
REDDIT_PAUSE_SECONDS = 5
REDDIT_RETRY_SECONDS = 30
LD_JSON_BLOCK = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.DOTALL)


def parse_publish_time(text):
    try:
        published = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    return published


def parse_sitemap(sitemap_xml):
    """AlphaSignal's https://alphasignal.ai/news/<slug> entries in sitemap order: url, title, published (aware
    datetime from lastmod, or None when missing or unparseable).

    The sitemap has no titles, so the title is the slug's words until the article page is read. Raises
    ElementTree.ParseError for non-XML or a DOCTYPE.
    """
    if has_doctype(sitemap_xml):
        raise ElementTree.ParseError("sitemap has a DOCTYPE")
    stories = []
    for element in ElementTree.fromstring(sitemap_xml).iter():
        if not isinstance(element.tag, str) or local_name(element.tag) != "url":
            continue
        url = child_text(element, "loc")
        if urls.host_of(url) != "alphasignal.ai":
            continue
        url_parts = sources.path_parts(url)
        if len(url_parts) != 2 or url_parts[0] != "news":
            continue
        stories.append({
            "url": url,
            "title": slug_words(url_parts[1]),
            "published": parse_any_time(child_text(element, "lastmod")),
        })
    return stories


def slug_words(slug):
    """A slug's words as a title: hyphens and underscores become spaces and the first letter is upper-cased."""
    words = slug.replace("-", " ").replace("_", " ")
    return words[:1].upper() + words[1:]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def namespace_of(tag):
    if tag.startswith("{"):
        return tag[1:].split("}", 1)[0]
    return ""


def child_elements(parent, name):
    """Direct children called name: those in the parent's own namespace first (none for RSS 2.0, the RSS 1.0 one for
    RDF items, the Atom one for entries), then those in any other namespace, each group in document order."""
    parent_namespace = namespace_of(parent.tag)
    own_matches = []
    other_matches = []
    for child in parent:
        if not isinstance(child.tag, str) or local_name(child.tag) != name:
            continue
        if namespace_of(child.tag) == parent_namespace:
            own_matches.append(child)
        else:
            other_matches.append(child)
    return own_matches + other_matches


def child_text(parent, name):
    """Text of the first direct child called name (markup inside it flattened), or "" when there is none."""
    for child in child_elements(parent, name):
        return "".join(child.itertext()).strip()
    return ""


def parse_any_time(text):
    """An RFC 822 or ISO 8601 date as an aware datetime (naive means UTC), or None when unparseable."""
    text = text.strip()
    if text == "":
        return None
    published = parse_publish_time(text)
    if published is not None:
        return published
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        published = datetime.fromisoformat(text)
    except ValueError:
        return None
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    return published


def first_time(entry_element, names):
    for name in names:
        published = parse_any_time(child_text(entry_element, name))
        if published is not None:
            return published
    return None


def first_nonempty_text(entry_element, names):
    for name in names:
        text = child_text(entry_element, name)
        if text != "":
            return text
    return ""


def atom_link(entry_element):
    for link_element in child_elements(entry_element, "link"):
        if link_element.get("rel", "alternate") == "alternate":
            return (link_element.get("href") or "").strip()
    return ""


def has_doctype(feed_xml):
    """True when a DOCTYPE comes before the root element's opening tag, in any letter case.

    A DOCTYPE is how entity-expansion attacks arrive, and a feed from the web has no need for one. Only the part
    before the root element counts, so an entry whose text mentions <!DOCTYPE html> (in CDATA) is fine.
    """
    position = 0
    while True:
        tag_start = feed_xml.find("<", position)
        if tag_start == -1:
            return False
        if feed_xml[tag_start:tag_start + len("<!DOCTYPE")].upper() == "<!DOCTYPE":
            return True
        if feed_xml.startswith("<?", tag_start):
            end_marker = "?>"
        elif feed_xml.startswith("<!--", tag_start):
            end_marker = "-->"
        else:
            return False  # the root element's opening tag
        tag_end = feed_xml.find(end_marker, tag_start)
        if tag_end == -1:
            return False
        position = tag_end + len(end_marker)


def parse_entries(feed_xml):
    """Feed title and entries in feed order (RSS 2.0, RSS 1.0/RDF or Atom): url, title, published, text_html.

    Raises ElementTree.ParseError for non-XML, a DOCTYPE, or XML that is not a feed.
    """
    if has_doctype(feed_xml):
        raise ElementTree.ParseError("feed has a DOCTYPE")
    root = ElementTree.fromstring(feed_xml)
    root_name = local_name(root.tag)
    entries = []
    if root_name == "feed":
        for entry_element in child_elements(root, "entry"):
            url = atom_link(entry_element)
            if url == "":
                continue
            entries.append({
                "url": url,
                "title": child_text(entry_element, "title"),
                "published": first_time(entry_element, ("published", "updated")),
                "text_html": first_nonempty_text(entry_element, ("content", "summary")),
            })
        return child_text(root, "title"), entries
    if root_name not in ("rss", "RDF"):
        raise ElementTree.ParseError("not an RSS or Atom feed")
    title = ""
    for element in root.iter():
        if isinstance(element.tag, str) and local_name(element.tag) == "channel":
            title = child_text(element, "title")
            break
    for element in root.iter():
        if not isinstance(element.tag, str) or local_name(element.tag) != "item":
            continue
        url = child_text(element, "link")
        if url == "":
            continue
        entries.append({
            "url": url,
            "title": child_text(element, "title"),
            "published": first_time(element, ("pubDate", "date")),
            "text_html": first_nonempty_text(element, ("encoded", "description")),
        })
    return title, entries


class OutsideLinkFinder(HTMLParser):
    def __init__(self):
        super().__init__()
        self.current_href = None
        self.current_text = ""
        self.outside_link = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.current_href = dict(attrs).get("href")
            self.current_text = ""

    def handle_data(self, data):
        if self.current_href is not None:
            self.current_text += data

    def handle_endtag(self, tag):
        if tag != "a" or self.current_href is None:
            return
        if self.current_text.strip() == "[link]" and self.outside_link is None:
            self.outside_link = self.current_href
        self.current_href = None


def reddit_outside_link(text_html):
    """The href of the anchor whose text is [link] in a Reddit feed entry, or None."""
    finder = OutsideLinkFinder()
    finder.feed(text_html)
    return finder.outside_link


def is_reddit(url):
    """True for reddit.com and redd.it (Reddit's image, video and preview hosts) and their subdomains."""
    host = urls.host_of(url)
    for reddit_host in ("reddit.com", "redd.it"):
        if urls.host_is_or_under(host, reddit_host):
            return True
    return False


def has_dated_entry(entries):
    """True when at least one entry carries a publish time; a feed without any never delivers a story."""
    for entry in entries:
        if entry["published"] is not None:
            return True
    return False


def fetch_feed_xml(fetch_page, url, sleep, reddit_pacing):
    """The feed's text. Reddit requests are spaced out, and a 429 from Reddit is retried once after a pause.

    reddit_pacing is {"requested": bool}, shared by every fetch in one run: after the first Reddit request (even a
    failed one) each later one waits first.
    """
    on_reddit = is_reddit(url)
    if on_reddit:
        if reddit_pacing["requested"]:
            sleep(REDDIT_PAUSE_SECONDS)
        reddit_pacing["requested"] = True
    try:
        return fetch_page(url)
    except sources.SourceError as error:
        if not (on_reddit and error.status == 429):
            raise
    sleep(REDDIT_RETRY_SECONDS)
    return fetch_page(url)


def select_new_stories(stories, seen, now, since_hours):
    """Stories not seen yet and published within the window, oldest first. Undated ones are skipped."""
    cutoff = now - timedelta(hours=since_hours)
    selected = []
    for story in stories:
        if story["url"] in seen:
            continue
        if story["published"] is None or story["published"] < cutoff:
            continue
        selected.append(story)
    selected.sort(key=lambda story: story["published"])
    return selected


def add_citation_values(value, found):
    if isinstance(value, str):
        found.append(value)
    elif isinstance(value, dict):
        for key in ("url", "@id"):
            if isinstance(value.get(key), str):
                found.append(value[key])
                break
    elif isinstance(value, list):
        for element in value:
            add_citation_values(element, found)


def collect_citations(node, found):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "citation":
                add_citation_values(value, found)
            else:
                collect_citations(value, found)
    elif isinstance(node, list):
        for element in node:
            collect_citations(element, found)


def find_string_value(node, key):
    """The first non-empty string (stripped) under key anywhere in the JSON-LD node, or None."""
    if isinstance(node, dict):
        value = node.get(key)
        if isinstance(value, str) and value.strip() != "":
            return value.strip()
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return None
    for child in children:
        found = find_string_value(child, key)
        if found is not None:
            return found
    return None


def find_time_value(node, key):
    """The first datetime that parse_any_time accepts under key anywhere in the JSON-LD node, or None."""
    if isinstance(node, dict):
        value = node.get(key)
        if isinstance(value, str):
            published = parse_any_time(value)
            if published is not None:
                return published
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return None
    for child in children:
        found = find_time_value(child, key)
        if found is not None:
            return found
    return None


def article_headline_and_date(article_html):
    """(headline, published) from the article's JSON-LD, each None when missing: the headline stripped, the date an
    aware datetime."""
    headline = None
    published = None
    for block_text in LD_JSON_BLOCK.findall(article_html):
        try:
            block = json.loads(block_text)
        except json.JSONDecodeError:
            continue
        if headline is None:
            headline = find_string_value(block, "headline")
        if published is None:
            published = find_time_value(block, "datePublished")
    return headline, published


def extract_citations(article_html):
    """Source URLs from the article's JSON-LD 'citation' field: tracking removed, in order, no duplicates."""
    found = []
    for block_text in LD_JSON_BLOCK.findall(article_html):
        try:
            block = json.loads(block_text)
        except json.JSONDecodeError:
            continue
        collect_citations(block, found)
    unique_urls = []
    for url in found:
        if not url.startswith(("http://", "https://")):
            continue
        if urls.host_of(url) == "alphasignal.ai":
            continue  # AlphaSignal only discovers stories; its own pages are never a source
        clean_url = urls.without_tracking(url)
        if clean_url not in unique_urls:
            unique_urls.append(clean_url)
    return unique_urls
