import email.message
import io
import json
import socket
import subprocess
import urllib.request
import urllib.response

import pytest

from ainews import sources
from tests.helpers import converted_browser_capture, raw_browser_capture

ARXIV_ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<title>Training Report of
  TeleChat3-MoE</title>
<summary>  We present a
  model. </summary>
<published>2025-12-30T10:00:00Z</published>
<author><name>A. Author</name></author><author><name>B. Author</name></author>
</entry></feed>"""


PUBLIC_TEST_ADDRESS = "93.184.216.34"
REAL_GETADDRINFO = socket.getaddrinfo  # kept before the autouse fixture below replaces it


def address_answer(*addresses):
    """What socket.getaddrinfo returns for these addresses."""
    answer = []
    for address in addresses:
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        answer.append((family, socket.SOCK_STREAM, 6, "", (address, 0)))
    return answer


@pytest.fixture(autouse=True)
def clear_sorsa_key(monkeypatch):
    monkeypatch.delenv("SORSA_API_KEY", raising=False)
    monkeypatch.setattr(sources, "sorsa_unavailable", False)


@pytest.fixture(autouse=True)
def resolve_every_host_to_a_public_address(monkeypatch):
    """No test resolves real DNS: every host is at a public test address unless the test says otherwise."""
    monkeypatch.setattr(sources.socket, "getaddrinfo", lambda host, port, **options: address_answer(PUBLIC_TEST_ADDRESS))


def resolve_to(monkeypatch, *addresses):
    monkeypatch.setattr(sources.socket, "getaddrinfo", lambda host, port, **options: address_answer(*addresses))


def fake_http(responses):
    """An http_get stand-in: the first matching URL prefix answers (text) or fails (exception)."""
    calls = []

    def http_get(url, headers=None, timeout=30):
        calls.append(url)
        for prefix, reply in responses:
            if url.startswith(prefix):
                if isinstance(reply, Exception):
                    raise reply
                return reply
        raise sources.SourceError(f"HTTP 404 from {url}")

    return http_get, calls


@pytest.mark.parametrize(
    "url, kind",
    [
        ("https://huggingface.co/a/b", "huggingface"),
        ("https://www.github.com/o/r", "github"),
        ("https://arxiv.org/pdf/2609.18323", "arxiv"),
        ("https://twitter.com/u/status/1", "x"),
        ("https://x.com/u/status/1", "x"),
        ("https://docs.cohere.com/docs/north", "web"),
    ],
)
def test_classify(url, kind):
    assert sources.classify(url) == kind


@pytest.mark.parametrize(
    "url, readme_url",
    [
        ("https://huggingface.co/a/b", "https://huggingface.co/a/b/raw/main/README.md"),
        ("https://huggingface.co/a/b/tree/main", "https://huggingface.co/a/b/raw/main/README.md"),
        ("https://huggingface.co/datasets/o/d", "https://huggingface.co/datasets/o/d/raw/main/README.md"),
        ("https://huggingface.co/blog/some-post", None),
        ("https://huggingface.co/openbmb", None),
    ],
)
def test_huggingface_readme_url(url, readme_url):
    assert sources.huggingface_readme_url(url) == readme_url


def test_github_readme_api_url_only_for_repository_roots():
    assert sources.github_readme_api_url("https://github.com/o/r") == "https://api.github.com/repos/o/r/readme"
    assert sources.github_readme_api_url("https://github.com/o/r/pull/26") is None


@pytest.mark.parametrize(
    "url, paper_id",
    [
        ("https://arxiv.org/abs/2512.24157", "2512.24157"),
        ("https://arxiv.org/pdf/2609.18323v2", "2609.18323"),
        ("https://arxiv.org/html/2609.13916v1", "2609.13916"),
        ("https://arxiv.org/list/cs.AI/recent", None),
    ],
)
def test_arxiv_id(url, paper_id):
    assert sources.arxiv_id(url) == paper_id


def test_tweet_id():
    assert sources.tweet_id("https://x.com/cohere/status/2106422961494433962?s=20") == "2106422961494433962"
    assert sources.tweet_id("https://x.com/cohere") is None


def test_parse_arxiv_atom():
    assert sources.parse_arxiv_atom(ARXIV_ATOM) == (
        "Title: Training Report of TeleChat3-MoE\n"
        "Published: 2025-12-30\n"
        "Authors: A. Author, B. Author\n\n"
        "Abstract:\nWe present a model."
    )


def test_parse_arxiv_atom_without_entry_raises():
    with pytest.raises(sources.SourceError, match="no entry"):
        sources.parse_arxiv_atom('<feed xmlns="http://www.w3.org/2005/Atom"></feed>')


def test_parse_fxtwitter_response():
    payload = {"code": 200, "tweet": {"text": "We released North Small Translate", "created_at": "Sat Oct 03 2026", "author": {"screen_name": "cohere"}}}
    assert sources.parse_fxtwitter_response(payload) == "Post by @cohere on Sat Oct 03 2026:\n\nWe released North Small Translate"


def test_parse_twitterapi_response_without_tweets_raises():
    payload = {"error": "Unauthorized", "message": "Credits is not enough.Please recharge"}
    with pytest.raises(sources.SourceError, match="Credits"):
        sources.parse_twitterapi_response(payload)


def test_html_to_text_keeps_content_and_drops_scripts_and_navigation():
    html_text = (
        "<html><head><title>Kolibri-1</title><style>p{}</style></head><body>"
        "<nav>Home About</nav><h1>Kolibri-1</h1><p>78B total,&nbsp;3.46B active.</p>"
        "<script>var x=1;</script><ul><li>Apache 2.0</li><li>1M context</li></ul>"
        "<footer>Cookie settings</footer></body></html>"
    )
    assert sources.html_to_text(html_text) == "Kolibri-1\nKolibri-1\n78B total, 3.46B active.\n- Apache 2.0\n- 1M context"


def test_truncate_marks_long_text():
    truncated = sources.truncate("a" * 50000)
    assert truncated.startswith("a" * sources.MAX_SOURCE_CHARS)
    assert truncated.endswith("[truncated: source is 50000 characters, kept the first 40000]")
    assert sources.truncate("short") == "short"


def test_read_source_uses_huggingface_raw_readme(monkeypatch):
    http_get, calls = fake_http([("https://huggingface.co/a/b/raw/main/README.md", "---\nlicense: apache-2.0\n---\n# Model")])
    monkeypatch.setattr(sources, "http_get", http_get)
    kind, text = sources.read_source("https://huggingface.co/a/b")
    assert kind == "huggingface"
    assert "license: apache-2.0" in text
    assert calls == ["https://huggingface.co/a/b/raw/main/README.md"]


def test_read_source_falls_back_to_the_page_when_the_readme_is_missing(monkeypatch):
    page = "<html><body><p>" + "Model card text. " * 30 + "</p></body></html>"
    http_get, calls = fake_http([
        ("https://huggingface.co/a/b/raw", sources.SourceError("HTTP 404 from huggingface.co")),
        ("https://huggingface.co/a/b", page),
    ])
    monkeypatch.setattr(sources, "http_get", http_get)
    kind, text = sources.read_source("https://huggingface.co/a/b")
    assert kind == "huggingface"
    assert "Model card text." in text
    assert calls == ["https://huggingface.co/a/b/raw/main/README.md", "https://huggingface.co/a/b"]


def test_read_source_github_repository_uses_the_readme_api(monkeypatch):
    http_get, calls = fake_http([("https://api.github.com/repos/o/r/readme", "# FreeVideo\nRuns on 8 GB VRAM")])
    monkeypatch.setattr(sources, "http_get", http_get)
    assert sources.read_source("https://github.com/o/r") == ("github", "# FreeVideo\nRuns on 8 GB VRAM")


def test_read_source_arxiv_uses_the_export_api(monkeypatch):
    http_get, calls = fake_http([("https://export.arxiv.org/api/query?id_list=2512.24157", ARXIV_ATOM)])
    monkeypatch.setattr(sources, "http_get", http_get)
    kind, text = sources.read_source("https://arxiv.org/abs/2512.24157v3")
    assert kind == "arxiv"
    assert text.startswith("Title: Training Report of TeleChat3-MoE")


def test_read_source_x_falls_back_to_fxtwitter(monkeypatch):
    monkeypatch.setenv("TWITTERAPI_IO_KEY", "test-key")
    monkeypatch.setattr(sources, "twitterapi_unavailable", False)
    http_get, calls = fake_http([
        ("https://api.twitterapi.io/", sources.SourceError("HTTP 402 from api.twitterapi.io")),
        ("https://api.fxtwitter.com/status/42", json.dumps({"tweet": {"text": "Launch day", "created_at": "Sat", "author": {"screen_name": "lab"}}})),
    ])
    monkeypatch.setattr(sources, "http_get", http_get)
    kind, text = sources.read_source("https://x.com/lab/status/42")
    assert kind == "x"
    assert "Launch day" in text
    assert calls == ["https://api.twitterapi.io/twitter/tweets?tweet_ids=42", "https://api.fxtwitter.com/status/42"]


def test_read_source_x_skips_twitterapi_after_its_first_failure(monkeypatch):
    monkeypatch.setenv("TWITTERAPI_IO_KEY", "test-key")
    monkeypatch.setattr(sources, "twitterapi_unavailable", False)
    fxtwitter_reply = json.dumps({"tweet": {"text": "Launch day", "created_at": "Sat", "author": {"screen_name": "lab"}}})
    http_get, calls = fake_http([
        ("https://api.twitterapi.io/", sources.SourceError("HTTP 402 from api.twitterapi.io", status=402)),
        ("https://api.fxtwitter.com/status/", fxtwitter_reply),
    ])
    monkeypatch.setattr(sources, "http_get", http_get)
    sources.read_source("https://x.com/lab/status/1")
    sources.read_source("https://x.com/lab/status/2")
    assert calls == [
        "https://api.twitterapi.io/twitter/tweets?tweet_ids=1",
        "https://api.fxtwitter.com/status/1",
        "https://api.fxtwitter.com/status/2",
    ]


def test_read_source_x_keeps_trying_twitterapi_when_it_only_lacks_one_post(monkeypatch):
    monkeypatch.setenv("TWITTERAPI_IO_KEY", "test-key")
    monkeypatch.setattr(sources, "twitterapi_unavailable", False)
    fxtwitter_reply = json.dumps({"tweet": {"text": "Launch day", "created_at": "Sat", "author": {"screen_name": "lab"}}})
    http_get, calls = fake_http([
        ("https://api.twitterapi.io/", json.dumps({"tweets": [], "message": "not found"})),
        ("https://api.fxtwitter.com/status/", fxtwitter_reply),
    ])
    monkeypatch.setattr(sources, "http_get", http_get)
    sources.read_source("https://x.com/lab/status/1")
    sources.read_source("https://x.com/lab/status/2")
    assert calls[2] == "https://api.twitterapi.io/twitter/tweets?tweet_ids=2"


def test_format_source_file_and_source_file_url_round_trip():
    text = sources.format_source_file("https://e.com/a", "Body text")
    assert text == "URL: https://e.com/a\n\nBody text\n"
    assert sources.source_file_url(text) == "https://e.com/a"
    assert sources.source_file_url("no header\nURL: https://e.com/a") is None
    assert sources.source_file_url("") is None


def test_story_source_files_lists_every_txt_except_unconverted_browser_captures(tmp_path):
    (tmp_path / "1-web.txt").write_text(sources.format_source_file("https://e.com/a", "text"), encoding="utf-8")
    (tmp_path / "2-browser.txt").write_text(converted_browser_capture("https://e.com/b"), encoding="utf-8")
    (tmp_path / "3-browser.txt").write_text(raw_browser_capture("https://e.com/c"), encoding="utf-8")
    (tmp_path / "4-webfetch.txt").write_text(sources.format_source_file("https://e.com/d", "text"), encoding="utf-8")
    (tmp_path / "notes.md").write_text("not a source", encoding="utf-8")
    names = []
    for source_path in sources.story_source_files(tmp_path):
        names.append(source_path.name)
    assert names == ["1-web.txt", "2-browser.txt", "4-webfetch.txt"]
    assert sources.story_source_files(tmp_path / "absent") == []


def test_read_source_rejects_page_with_almost_no_text(monkeypatch):
    http_get, calls = fake_http([("https://example.com/app", "<html><body><div id='root'></div><script>app()</script></body></html>")])
    monkeypatch.setattr(sources, "http_get", http_get)
    with pytest.raises(sources.SourceError, match="almost no readable text"):
        sources.read_source("https://example.com/app")


def test_http_get_turns_a_non_ascii_url_into_a_source_error():
    with pytest.raises(sources.SourceError, match="unusable URL"):
        sources.http_get("https://example.invalid/caf\u00e9-news")


def test_read_source_arxiv_falls_back_to_the_abstract_page_when_the_api_fails(monkeypatch):
    abstract_page = (
        "<html><body><h1>Title: Harness Search for LLM Agents</h1>"
        "<blockquote>Abstract: " + "The performance of LLM-based agents depends on their harness. " * 6 + "</blockquote>"
        "</body></html>"
    )
    http_get, calls = fake_http([
        ("https://export.arxiv.org/api/query", sources.SourceError("HTTP 429 from export.arxiv.org")),
        ("https://arxiv.org/abs/2606.09498", abstract_page),
    ])
    monkeypatch.setattr(sources, "http_get", http_get)
    kind, text = sources.read_source("https://arxiv.org/pdf/2606.09498v2")
    assert kind == "arxiv"
    assert "The performance of LLM-based agents" in text
    assert calls == ["https://export.arxiv.org/api/query?id_list=2606.09498", "https://arxiv.org/abs/2606.09498"]


class FakeResponse:
    def __init__(self, body, content_type):
        import email.message
        self.body = body
        self.headers = email.message.Message()
        self.headers["Content-Type"] = content_type

    def read(self, size=-1):
        if size >= 0:
            return self.body[:size]
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exception_details):
        return False


def test_http_get_retries_through_curl_when_the_certificate_check_fails(monkeypatch):
    import ssl
    import urllib.error

    def failing_urlopen(request, timeout=30):
        raise urllib.error.URLError(ssl.SSLCertVerificationError(1, "unable to get local issuer certificate"))

    curl_calls = []

    def fake_curl_get(url, headers, timeout):
        curl_calls.append((url, headers))
        return "<html>abstract page</html>"

    monkeypatch.setattr(sources, "open_url", failing_urlopen)
    monkeypatch.setattr(sources, "curl_get", fake_curl_get)
    assert sources.http_get("https://arxiv.org/abs/2511.22677", {"Accept": "text/html"}) == "<html>abstract page</html>"
    assert curl_calls[0][0] == "https://arxiv.org/abs/2511.22677"
    assert curl_calls[0][1]["Accept"] == "text/html"
    assert curl_calls[0][1]["User-Agent"] == sources.USER_AGENT


@pytest.mark.parametrize("bad_url", ["file:README.md", "file:////host/share/x", "ftp://example.com/x", "http://[bad/post"])
def test_http_get_refuses_a_link_that_is_not_http_before_any_request(monkeypatch, bad_url):
    def urlopen_must_not_run(request, timeout=30):
        raise AssertionError("urlopen was called")

    monkeypatch.setattr(sources, "open_url", urlopen_must_not_run)
    with pytest.raises(sources.SourceError, match="not an http or https link"):
        sources.http_get(bad_url)


def test_http_get_reports_a_pdf_instead_of_returning_binary(monkeypatch):
    def pdf_urlopen(request, timeout=30):
        return FakeResponse(b"%PDF-1.7 binary stream", "application/pdf")

    monkeypatch.setattr(sources, "open_url", pdf_urlopen)
    with pytest.raises(sources.SourceError, match="PDF document"):
        sources.http_get("https://example.org/paper.pdf")


def test_curl_get_sends_headers_on_stdin_and_rejects_pdf(monkeypatch):
    import subprocess

    runs = []

    def fake_run(command, input=None, capture_output=False, timeout=None):
        runs.append((command, input))
        body = b"%PDF-1.4 binary" if command[-1].endswith(".pdf") else b"<html>ok</html>"
        return subprocess.CompletedProcess(command, 0, stdout=body, stderr=b"")

    monkeypatch.setattr(sources.subprocess, "run", fake_run)
    assert sources.curl_get("https://arxiv.org/abs/1", {"X-API-Key": "secret-value"}, 30) == "<html>ok</html>"
    command, stdin_text = runs[0]
    assert "secret-value" not in " ".join(command)
    assert command[command.index("--max-filesize") + 1] == str(sources.MAX_RESPONSE_BYTES)
    assert "X-API-Key: secret-value" in stdin_text.decode("utf-8")
    with pytest.raises(sources.SourceError, match="PDF document"):
        sources.curl_get("https://example.org/paper.pdf", {}, 30)


def test_curl_get_reports_a_failed_request(monkeypatch):
    import subprocess

    def failing_run(command, input=None, capture_output=False, timeout=None):
        return subprocess.CompletedProcess(command, 22, stdout=b"", stderr=b"curl: (22) The requested URL returned error: 404")

    monkeypatch.setattr(sources.subprocess, "run", failing_run)
    with pytest.raises(sources.SourceError, match="404"):
        sources.curl_get("https://arxiv.org/abs/1", {}, 30)


def x_post_after_twitterapi_failure(monkeypatch, failure):
    monkeypatch.setenv("TWITTERAPI_IO_KEY", "test-key")
    monkeypatch.setattr(sources, "twitterapi_unavailable", False)
    fxtwitter_reply = json.dumps({"tweet": {"text": "Launch day", "created_at": "Sat", "author": {"screen_name": "lab"}}})
    http_get, calls = fake_http([
        ("https://api.twitterapi.io/", failure),
        ("https://api.fxtwitter.com/status/", fxtwitter_reply),
    ])
    monkeypatch.setattr(sources, "http_get", http_get)
    sources.read_source("https://x.com/lab/status/1")
    sources.read_source("https://x.com/lab/status/2")
    return calls


def test_x_post_uses_separate_sorsa_key_and_preserves_id(monkeypatch):
    monkeypatch.setenv("SORSA_API_KEY", "test-sorsa")
    monkeypatch.setenv("TWITTERAPI_IO_KEY", "test-legacy")
    post_id = "1999999999999999999"

    def respond(request, timeout):
        assert request.full_url == "https://api.sorsa.io/v3/tweet-info"
        assert request.get_method() == "POST"
        assert json.loads(request.data) == {"tweet_link": post_id}
        assert request.unredirected_hdrs["Apikey"] == "test-sorsa"
        assert "X-api-key" not in request.headers
        return io.BytesIO(json.dumps({
            "id": post_id, "full_text": "Launch", "user": {"username": "lab"}, "created_at": "Sat",
        }).encode())

    monkeypatch.setattr(sources, "open_url", respond)
    assert sources.read_x_post(f"https://x.com/lab/status/{post_id}") == "Post by @lab on Sat:\n\nLaunch"


def test_x_post_uses_mirror_after_discontinuation(monkeypatch):
    calls = x_post_after_twitterapi_failure(monkeypatch, sources.SourceError("Gone", status=410))
    assert calls.count("https://api.twitterapi.io/twitter/tweets?tweet_ids=1") == 1
    assert "https://api.twitterapi.io/twitter/tweets?tweet_ids=2" not in calls
    assert calls[-1] == "https://api.fxtwitter.com/status/2"


def test_read_source_x_stops_using_twitterapi_after_a_402(monkeypatch):
    calls = x_post_after_twitterapi_failure(monkeypatch, sources.SourceError("HTTP 402 from api.twitterapi.io", status=402))
    assert "https://api.twitterapi.io/twitter/tweets?tweet_ids=2" not in calls


def test_read_source_x_keeps_using_twitterapi_after_a_timeout(monkeypatch):
    calls = x_post_after_twitterapi_failure(monkeypatch, sources.SourceError("could not reach api.twitterapi.io: timed out"))
    assert "https://api.twitterapi.io/twitter/tweets?tweet_ids=2" in calls


def test_read_source_x_keeps_using_twitterapi_after_a_429(monkeypatch):
    calls = x_post_after_twitterapi_failure(monkeypatch, sources.SourceError("HTTP 429 from api.twitterapi.io", status=429))
    assert "https://api.twitterapi.io/twitter/tweets?tweet_ids=2" in calls


def test_html_to_text_keeps_text_inside_a_form_wrapping_the_whole_page():
    html_text = (
        "<html><body><form id=aspnetForm><main><h1>Release notes</h1>"
        "<p>Version 4 ships with 2x faster decoding.</p></main></form></body></html>"
    )
    text = sources.html_to_text(html_text)
    assert "Release notes" in text
    assert "Version 4 ships with 2x faster decoding." in text


def test_http_get_reads_at_most_the_size_cap(monkeypatch):
    read_sizes = []

    class CountingResponse(FakeResponse):
        def read(self, size=-1):
            read_sizes.append(size)
            if size >= 0:
                return self.body[:size]
            return self.body

    def big_urlopen(request, timeout=30):
        return CountingResponse(b"a" * (sources.MAX_RESPONSE_BYTES + 1000), "text/html")

    monkeypatch.setattr(sources, "open_url", big_urlopen)
    text = sources.http_get("https://example.org/huge")
    assert read_sizes == [sources.MAX_RESPONSE_BYTES]
    assert len(text) == sources.MAX_RESPONSE_BYTES


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
    "224.0.0.1", "255.255.255.255", "::1", "fe80::1%12", "fc00::1", "::ffff:127.0.0.1", "2002:7f00:0001::", "ff02::1",
    "::7f00:1",  # IPv4-compatible ::127.0.0.1, which Python's is_global lets through on 3.11 to 3.13
])
def test_is_public_address_rejects_local_and_reserved_addresses(address):
    assert not sources.is_public_address(address)


@pytest.mark.parametrize("address", ["93.184.216.34", "2606:4700::1111"])
def test_is_public_address_accepts_public_addresses(address):
    assert sources.is_public_address(address)


def test_check_public_url_accepts_a_public_host_and_returns_its_addresses(monkeypatch):
    resolve_to(monkeypatch, "93.184.216.34", "2606:4700::1111")
    assert sources.check_public_url("https://example.org/page") == ["93.184.216.34", "2606:4700::1111"]


def test_check_public_url_rejects_a_private_host_without_naming_the_address(monkeypatch):
    resolve_to(monkeypatch, "192.168.1.1")
    with pytest.raises(sources.SourceError, match="not a public address: intranet.example") as caught:
        sources.check_public_url("http://intranet.example/x")
    assert "192.168" not in str(caught.value)


def test_check_public_url_rejects_a_host_with_one_private_address_among_several(monkeypatch):
    resolve_to(monkeypatch, "93.184.216.34", "10.0.0.5")
    with pytest.raises(sources.SourceError, match="not a public address"):
        sources.check_public_url("https://mixed.example/")


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://[::1]/", "http://evil.example@127.0.0.1/"])
def test_check_public_url_rejects_loopback_literals_with_the_real_resolver(monkeypatch, url):
    monkeypatch.setattr(sources.socket, "getaddrinfo", REAL_GETADDRINFO)  # an address literal needs no DNS lookup
    with pytest.raises(sources.SourceError, match="not a public address"):
        sources.check_public_url(url)


def test_check_public_url_turns_a_host_that_cannot_be_encoded_into_a_source_error(monkeypatch):
    def encoding_getaddrinfo(host, port, **options):
        raise UnicodeError("encoding with 'idna' codec failed (UnicodeError: label empty or too long)")

    monkeypatch.setattr(sources.socket, "getaddrinfo", encoding_getaddrinfo)
    with pytest.raises(sources.SourceError, match="could not reach a..b"):
        sources.check_public_url("http://a..b/")


@pytest.mark.parametrize("url", ["http://x.com:8080/", "https://x.com:22/", "http://x.com:99999/"])
def test_check_public_url_rejects_other_ports(url):
    with pytest.raises(sources.SourceError, match="port .* is not allowed: x.com"):
        sources.check_public_url(url)


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.org/x"])
def test_check_public_url_rejects_other_schemes(url):
    with pytest.raises(sources.SourceError, match="not an http or https link"):
        sources.check_public_url(url)


@pytest.mark.parametrize("url", ["https://example.org:443/x", "http://example.org:80/x"])
def test_check_public_url_accepts_the_standard_ports(url):
    assert sources.check_public_url(url) == [PUBLIC_TEST_ADDRESS]


def test_check_public_url_turns_a_resolution_failure_into_a_source_error(monkeypatch):
    def failing_getaddrinfo(host, port, **options):
        raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr(sources.socket, "getaddrinfo", failing_getaddrinfo)
    with pytest.raises(sources.SourceError, match="could not reach nowhere.example"):
        sources.check_public_url("https://nowhere.example/")


def test_address_rejections_are_never_browser_fallback_gaps(monkeypatch):
    resolve_to(monkeypatch, "127.0.0.1")
    with pytest.raises(sources.SourceError) as caught:
        sources.read_source("http://local.example/x")
    for gap_text in ("almost no readable text", "HTTP 403", "HTTP 429", "HTTP 503"):
        assert gap_text not in str(caught.value)
    assert caught.value.status is None
    with pytest.raises(sources.SourceError) as port_caught:
        sources.read_source("http://example.org:8080/x")
    assert "almost no readable text" not in str(port_caught.value)
    assert port_caught.value.status is None


def test_http_get_refuses_a_private_target_before_any_request(monkeypatch):
    def open_must_not_run(request, timeout=30):
        raise AssertionError("a request was sent")

    resolve_to(monkeypatch, "127.0.0.1")
    monkeypatch.setattr(sources, "open_url", open_must_not_run)
    with pytest.raises(sources.SourceError, match="not a public address"):
        sources.http_get("http://localhost.example/x")


def redirect(handler, url, new_url, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    return handler.redirect_request(request, None, 302, "Found", {}, new_url)


@pytest.mark.parametrize("new_url", ["ftp://example.org/x", "http://evil.example:8080/x"])
def test_redirect_handler_refuses_an_ftp_or_wrong_port_hop(new_url):
    with pytest.raises(sources.SourceError):
        redirect(sources.PublicRedirectHandler(), "https://example.org/a", new_url)


def test_redirect_handler_refuses_a_hop_to_a_private_address(monkeypatch):
    resolve_to(monkeypatch, "192.168.1.1")
    with pytest.raises(sources.SourceError, match="not a public address: nas.example"):
        redirect(sources.PublicRedirectHandler(), "https://example.org/a", "http://nas.example/x")


def test_redirect_handler_passes_a_public_hop_through():
    new_request = redirect(sources.PublicRedirectHandler(), "https://example.org/a", "https://example.org/b")
    assert new_request.full_url == "https://example.org/b"


CREDENTIAL_HEADERS = {"Authorization": "Bearer s1", "Cookie": "a=b", "X-API-Key": "s2", "X-Auth-Token": "s3", "Accept": "text/html"}


def test_redirect_handler_drops_credentials_on_a_hop_to_another_host():
    new_request = redirect(sources.PublicRedirectHandler(), "https://example.org/a", "https://other.example/b", CREDENTIAL_HEADERS)
    assert {name.lower() for name in new_request.headers} == {"accept"}


def test_redirect_handler_keeps_credentials_on_a_hop_within_the_host():
    new_request = redirect(sources.PublicRedirectHandler(), "https://example.org/a", "https://www.example.org/b", CREDENTIAL_HEADERS)
    kept_headers = {}
    for name, value in new_request.headers.items():
        kept_headers[name.lower()] = value
    assert kept_headers == {"authorization": "Bearer s1", "cookie": "a=b", "x-api-key": "s2", "x-auth-token": "s3", "accept": "text/html"}


def test_redirect_handler_drops_credentials_on_a_hop_from_https_down_to_http():
    new_request = redirect(sources.PublicRedirectHandler(), "https://example.org/a", "http://example.org/b", CREDENTIAL_HEADERS)
    assert {name.lower() for name in new_request.headers} == {"accept"}


class RedirectingHTTPHandler(urllib.request.HTTPHandler):
    """Answers every http request with a 302 to http://nas.example/x, without any network."""

    def http_open(self, request):
        headers = email.message.Message()
        headers["Location"] = "http://nas.example/x"
        response = urllib.response.addinfourl(io.BytesIO(b""), headers, request.full_url, 302)
        response.msg = "Found"
        return response


def test_http_get_refuses_a_redirect_to_a_private_address_through_the_real_opener(monkeypatch):
    def getaddrinfo_by_host(host, port, **options):
        if host == "nas.example":
            return address_answer("192.168.1.10")
        return address_answer(PUBLIC_TEST_ADDRESS)

    monkeypatch.setattr(sources.socket, "getaddrinfo", getaddrinfo_by_host)
    monkeypatch.setattr(sources, "public_opener", urllib.request.build_opener(
        urllib.request.ProxyHandler({}), sources.PublicRedirectHandler(), RedirectingHTTPHandler(),
    ))
    with pytest.raises(sources.SourceError, match="^not a public address: nas.example$"):
        sources.http_get("http://example.org/a")


def scripted_curl(monkeypatch, replies):
    """Patch subprocess.run to answer each curl call with the next (status, redirect_url); returns the recorded calls."""
    calls = []

    def fake_run(command, input=None, capture_output=False, timeout=None):
        status, redirect_url = replies[len(calls)]
        calls.append((command, input))
        marker = command[command.index("--write-out") + 1].split("%")[0]
        return subprocess.CompletedProcess(command, 0, stdout=f"<html>page</html>{marker}{status} {redirect_url}".encode("utf-8"), stderr=b"")

    monkeypatch.setattr(sources.subprocess, "run", fake_run)
    return calls


def test_curl_get_is_pinned_and_does_not_follow_redirects_itself(monkeypatch):
    calls = scripted_curl(monkeypatch, [(200, "")])
    assert sources.curl_get("https://example.org/a", {}, 30) == "<html>page</html>"
    command = calls[0][0]
    assert command[command.index("--resolve") + 1] == f"example.org:443:{PUBLIC_TEST_ADDRESS}"
    assert "--location" not in command
    assert command[command.index("--proto") + 1] == "=http,https"


def test_curl_get_brackets_an_ipv6_address_when_pinning(monkeypatch):
    resolve_to(monkeypatch, "2606:4700::1111")
    calls = scripted_curl(monkeypatch, [(200, "")])
    sources.curl_get("http://example.org/a", {}, 30)
    command = calls[0][0]
    assert command[command.index("--resolve") + 1] == "example.org:80:[2606:4700::1111]"


def test_curl_get_follows_a_redirect_to_a_public_url_with_a_second_pinned_call(monkeypatch):
    calls = scripted_curl(monkeypatch, [(302, "https://other.example/b"), (200, "")])
    assert sources.curl_get("https://example.org/a", {}, 30) == "<html>page</html>"
    assert len(calls) == 2
    second_command = calls[1][0]
    assert second_command[-1] == "https://other.example/b"
    assert second_command[second_command.index("--resolve") + 1] == f"other.example:443:{PUBLIC_TEST_ADDRESS}"


def test_curl_get_refuses_a_private_hop_after_a_public_first_call(monkeypatch):
    calls = scripted_curl(monkeypatch, [(302, "http://private.example/x"), (200, "")])
    answers = iter([PUBLIC_TEST_ADDRESS, "10.0.0.9"])
    monkeypatch.setattr(sources.socket, "getaddrinfo", lambda host, port, **options: address_answer(next(answers)))
    with pytest.raises(sources.SourceError, match="not a public address: private.example"):
        sources.curl_get("https://example.org/a", {}, 30)
    assert len(calls) == 1


def test_curl_get_gives_up_after_five_redirects(monkeypatch):
    calls = scripted_curl(monkeypatch, [(302, f"https://example.org/{number}") for number in range(6)])
    with pytest.raises(sources.SourceError, match="too many redirects from example.org"):
        sources.curl_get("https://example.org/start", {}, 30)
    assert len(calls) == 6


def test_curl_get_accepts_five_redirects(monkeypatch):
    replies = [(302, f"https://example.org/{number}") for number in range(5)] + [(200, "")]
    calls = scripted_curl(monkeypatch, replies)
    assert sources.curl_get("https://example.org/start", {}, 30) == "<html>page</html>"
    assert len(calls) == 6


def test_curl_get_drops_credentials_on_a_hop_to_another_host_only(monkeypatch):
    calls = scripted_curl(monkeypatch, [(302, "https://example.org/b"), (302, "https://other.example/c"), (200, "")])
    sources.curl_get("https://example.org/a", {"Authorization": "Bearer s1", "X-API-Key": "s2", "Accept": "text/html"}, 30)
    assert "Authorization: Bearer s1" in calls[0][1].decode("utf-8")
    assert "X-API-Key: s2" in calls[1][1].decode("utf-8")
    assert calls[2][1].decode("utf-8") == "Accept: text/html"


def test_curl_get_drops_credentials_on_a_hop_from_https_down_to_http(monkeypatch):
    calls = scripted_curl(monkeypatch, [(302, "http://example.org/b"), (200, "")])
    sources.curl_get("https://example.org/a", {"Authorization": "Bearer s1", "Accept": "text/html"}, 30)
    assert calls[1][1].decode("utf-8") == "Accept: text/html"


def test_curl_get_without_its_end_marker_returns_the_body_and_follows_nothing(monkeypatch):
    calls = []

    def fake_run(command, input=None, capture_output=False, timeout=None):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=b"302 http://evil.example/x", stderr=b"")

    monkeypatch.setattr(sources.subprocess, "run", fake_run)
    assert sources.curl_get("https://example.org/a", {}, 30) == "302 http://evil.example/x"
    assert len(calls) == 1


def test_curl_get_ignores_any_proxy(monkeypatch):
    calls = scripted_curl(monkeypatch, [(200, "")])
    sources.curl_get("https://example.org/a", {}, 30)
    command = calls[0][0]
    assert command[command.index("--noproxy") + 1] == "*"


def test_the_opener_ignores_any_proxy():
    for handler in sources.public_opener.handlers:
        if isinstance(handler, urllib.request.ProxyHandler):
            assert handler.proxies == {}


def test_html_to_text_keeps_table_cells_apart():
    html_text = "<table><tr><th>Model</th><th>Price</th></tr><tr><td>$122</td><td>174.1</td></tr></table>"
    text = sources.html_to_text(html_text)
    assert "$122 174.1" in text
    assert "Model Price" in text


def test_html_to_text_keeps_digits_of_neighbouring_elements_apart():
    html_text = "<div><span>Claude Sonnet 5</span><span>45.1%</span> and <b>OpenAI</b> <i>v</i><i>2</i></div>"
    assert sources.html_to_text(html_text) == "Claude Sonnet 5 45.1% and OpenAI v2"
