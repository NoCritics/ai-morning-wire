"""The optional config.toml next to the scripts: which sources run, limits, the schedule."""
import re
import tomllib

from ainews import urls

DEFAULTS = {
    "time": "08:00",
    "hacker_news": True,
    "daily_papers": True,
    "alphasignal": False,
    "telegram": False,
    "telegram_channels": ["neuraldvig", "whackdoor"],
    "hacker_news_max": 12,
    "daily_papers_max": 8,
    "max_stories_per_day": 25,
    "browser_fallback": False,
    "claude_ai_page": False,
    "python": "",
    "claude": "",
    "task_name": "AI Morning Wire",
}
SOURCES_KEYS = (
    "hacker_news",
    "daily_papers",
    "alphasignal",
    "telegram",
    "telegram_channels",
    "hacker_news_max",
    "daily_papers_max",
)
AT_LEAST_ONE_KEYS = ("max_stories_per_day", "hacker_news_max", "daily_papers_max")
TIME_OF_DAY = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


class ConfigError(Exception):
    """config.toml is unreadable or has a bad key. The message names the key."""


def check_value(key, value):
    default = DEFAULTS[key]
    if isinstance(default, bool):
        if not isinstance(value, bool):
            raise ConfigError(f"config.toml: '{key}' must be true or false")
    elif isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"config.toml: '{key}' must be a whole number")
    elif isinstance(default, list):
        if not isinstance(value, list):
            raise ConfigError(f"config.toml: '{key}' must be a list of strings")
        for entry in value:
            if not isinstance(entry, str):
                raise ConfigError(f"config.toml: '{key}' must be a list of strings")
    elif not isinstance(value, str):
        raise ConfigError(f"config.toml: '{key}' must be a string")
    if key in AT_LEAST_ONE_KEYS and value < 1:
        raise ConfigError(f"config.toml: '{key}' must be 1 or more, not {value}")
    if key == "time" and not TIME_OF_DAY.fullmatch(value):
        raise ConfigError(f"config.toml: 'time' must look like \"08:00\" (24-hour HH:MM), not {value!r}")


def apply_table(settings, table, allowed_keys, where):
    for key, value in table.items():
        if key not in allowed_keys:
            raise ConfigError(f"config.toml: unknown key '{key}' {where}")
        check_value(key, value)
        settings[key] = value


def load_config(root):
    settings = dict(DEFAULTS)
    settings["telegram_channels"] = list(DEFAULTS["telegram_channels"])
    path = root / "config.toml"
    if not path.exists():
        return settings
    try:
        with open(path, "rb") as config_file:
            parsed = tomllib.load(config_file)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"config.toml is not valid TOML: {error}") from error
    except OSError as error:
        raise ConfigError(f"config.toml could not be read: {error}") from error
    sources = parsed.pop("sources", {})
    if not isinstance(sources, dict):
        raise ConfigError("config.toml: 'sources' must be a table")
    top_level_keys = []
    for key in DEFAULTS:
        if key not in SOURCES_KEYS:
            top_level_keys.append(key)
    apply_table(settings, parsed, top_level_keys, "at the top level")
    apply_table(settings, sources, SOURCES_KEYS, "in [sources]")
    if settings["telegram"] and len(settings["telegram_channels"]) == 0:
        raise ConfigError("config.toml: telegram is on but telegram_channels is empty")
    return settings


FEED_DEFAULT_MAX = 5
RESERVED_FEED_NAMES = ("AlphaSignal", "Hacker News", "Hugging Face Daily Papers", "Telegram")
FEED_KEYS = ("name", "url", "ai_only", "max")


def check_feed(feed_table, number):
    where = f"feeds.toml: feed {number}"
    if not isinstance(feed_table, dict):
        raise ConfigError(f"{where}: must be a [[feed]] table")
    for key in feed_table:
        if key not in FEED_KEYS:
            raise ConfigError(f"{where}: unknown key '{key}'")
    for required_key in ("name", "url"):
        if required_key not in feed_table:
            raise ConfigError(f"{where}: '{required_key}' is missing")
        required_value = feed_table[required_key]
        if not isinstance(required_value, str) or required_value.strip() == "":
            raise ConfigError(f"{where}: '{required_key}' must be a non-empty string")
    name = feed_table["name"]
    if name in RESERVED_FEED_NAMES:
        raise ConfigError(f"{where}: '{name}' is a built-in source name, pick another")
    url = feed_table["url"]
    if not urls.is_web_url(url):
        raise ConfigError(f"{where}: 'url' must be an http:// or https:// link, not {url!r}")
    ai_only = feed_table.get("ai_only", True)
    if not isinstance(ai_only, bool):
        raise ConfigError(f"{where}: 'ai_only' must be true or false")
    maximum = feed_table.get("max", FEED_DEFAULT_MAX)
    if isinstance(maximum, bool) or not isinstance(maximum, int):
        raise ConfigError(f"{where}: 'max' must be a whole number")
    if maximum < 1:
        raise ConfigError(f"{where}: 'max' must be 1 or more, not {maximum}")
    return {"name": name, "url": url, "ai_only": ai_only, "max": maximum}


def load_feeds(root):
    path = root / "feeds.toml"
    if not path.exists():
        return []
    try:
        feeds_text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise ConfigError(f"feeds.toml is not valid TOML: {error}") from error
    except OSError as error:
        raise ConfigError(f"feeds.toml could not be read: {error}") from error
    return feeds_from_text(feeds_text)


def feeds_from_text(feeds_text):
    """The feeds a feeds.toml text describes, checked the way load_feeds checks the file. Raises ConfigError."""
    try:
        parsed = tomllib.loads(feeds_text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"feeds.toml is not valid TOML: {error}") from error
    for key in parsed:
        if key != "feed":
            raise ConfigError(f"feeds.toml: unknown key '{key}' at the top level")
    feed_tables = parsed.get("feed", [])
    if not isinstance(feed_tables, list):
        raise ConfigError("feeds.toml: 'feed' must be a list of [[feed]] tables")
    feeds = []
    names_seen = []
    for index, feed_table in enumerate(feed_tables, start=1):
        feed = check_feed(feed_table, index)
        if feed["name"] in names_seen:
            raise ConfigError(f"feeds.toml: two feeds are named '{feed['name']}'")
        names_seen.append(feed["name"])
        feeds.append(feed)
    return feeds
