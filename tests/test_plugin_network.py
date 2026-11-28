"""GitHub as the plugins read it (ADR-009 P5b, src/core/PluginNetwork.py).

Every request goes through a stand-in for requests.get: nothing here reaches
GitHub. Pinned: https to GitHub's hosts only (a redirect elsewhere is
refused before it is requested), the User-Agent and the API's Accept, the
size caps, the download's resume (206 from where the part ends, a 200 starts
over, a 416 once from the start), a download larger than its release says
cut off, the retries and Autona's end stopping a download.
"""
import json

import pytest
import requests

from src.core import PluginNetwork as net
from src.core.PluginTypes import RELEASE_DESCRIPTOR_MAX_BYTES


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None, chunks=None,
                 broken=None):
        self.status_code = status
        self.headers = dict(headers or {})
        self._chunks = chunks if chunks is not None else (
            [body] if body else [])
        self._broken = broken
        self.closed = False

    def iter_content(self, size):
        for chunk in self._chunks:
            yield chunk
        if self._broken is not None:
            raise self._broken

    def close(self):
        self.closed = True


class FakeGet:
    """requests.get: answers ``responses`` in order (a callable gets the
    url and headers); records each call."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, *, headers, stream, timeout, allow_redirects):
        assert stream is True and allow_redirects is False
        assert timeout == net.TIMEOUT
        self.calls.append((url, dict(headers)))
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer(url, headers) if callable(answer) else answer


def _network(get, stopping=lambda: False):
    return net.GitHubNetwork(lambda: "2.4.0", stopping=stopping, get=get,
                             sleep=lambda _secs: None)


@pytest.mark.parametrize("url, allowed", [
    ("https://github.com/a/b", True),
    ("https://api.github.com/repos/a/b", True),
    ("https://raw.githubusercontent.com/a/b/main/x.json", True),
    ("https://release-assets.githubusercontent.com/x", True),
    ("https://objects.githubusercontent.com/x", True),
    ("https://GitHub.com:443/a/b", True),
    ("http://github.com/a/b", False),
    ("https://example.com/a", False),
    ("https://github.com.example.com/a", False),
    ("https://user:pw@github.com/a", False),
    ("https://github.com:8443/a", False),
    ("https://github.com:x/a", False),
    (None, False),
])
def test_only_https_to_github_s_hosts_is_allowed(url, allowed):
    assert net.AllowedUrl(url) is allowed


def test_a_file_is_read_with_the_user_agent_and_a_redirect_followed():
    get = FakeGet(
        FakeResponse(302, headers={
            "Location": "https://release-assets.githubusercontent.com/f"}),
        FakeResponse(200, b'{"listed": []}'))
    content = _network(get).GetBytes(
        "https://github.com/a/b/releases/latest/download/x.json", 1024)
    assert content == b'{"listed": []}'
    assert [url for url, _h in get.calls] == [
        "https://github.com/a/b/releases/latest/download/x.json",
        "https://release-assets.githubusercontent.com/f"]
    for _url, headers in get.calls:
        assert headers["User-Agent"] == "Autona/2.4.0"
        # Not an API call: no API headers, and never a token.
        assert "Accept" not in headers and "Authorization" not in headers


def test_a_redirect_elsewhere_is_refused_before_it_is_requested():
    get = FakeGet(FakeResponse(302, headers={
        "Location": "https://example.com/steal"}))
    with pytest.raises(net.NetworkError):
        _network(get).GetBytes("https://github.com/a/b", 1024)
    assert len(get.calls) == 1


def test_a_redirect_loop_ends():
    get = FakeGet(*[FakeResponse(302, headers={
        "Location": "https://github.com/loop"})
        for _ in range(net.MAX_REDIRECTS + 1)])
    with pytest.raises(net.NetworkError):
        _network(get).GetBytes("https://github.com/a/b", 1024)
    assert len(get.calls) == net.MAX_REDIRECTS + 1


def test_an_answer_past_its_cap_is_refused():
    declared = FakeGet(FakeResponse(200, b"x", headers={
        "Content-Length": "2048"}))
    with pytest.raises(net.NetworkError):
        _network(declared).GetBytes("https://github.com/a", 1024)
    streamed = FakeGet(FakeResponse(200, chunks=[b"x" * 600, b"y" * 600]))
    with pytest.raises(net.NetworkError):
        _network(streamed).GetBytes("https://github.com/a", 1024)


def test_a_status_other_than_200_fails():
    get = FakeGet(FakeResponse(404))
    with pytest.raises(net.NetworkError):
        _network(get).GetBytes("https://github.com/a", 1024)


def test_the_api_is_asked_unauthenticated_for_json():
    get = FakeGet(FakeResponse(200, json.dumps(
        {"full_name": "owner/tool", "id": 42}).encode()),
        FakeResponse(200, json.dumps({"id": 42}).encode()))
    network = _network(get)
    assert network.RepoName(42) == "owner/tool"
    assert network.RepoId("owner/tool") == 42
    assert [url for url, _h in get.calls] == [
        "https://api.github.com/repositories/42",
        "https://api.github.com/repos/owner/tool"]
    for _url, headers in get.calls:
        assert headers["Accept"] == "application/vnd.github+json"
        assert "Authorization" not in headers


def test_what_is_not_a_repository_is_never_requested():
    get = FakeGet()
    network = _network(get)
    for bad in (0, -1, True, "1"):
        with pytest.raises(net.NetworkError):
            network.RepoName(bad)
    for bad in ("x", "a/b/c", "a/..", "../b"):
        with pytest.raises(net.NetworkError):
            network.RepoId(bad)
        with pytest.raises(net.NetworkError):
            network.LatestDescriptor(bad)
    assert get.calls == []


def test_the_latest_descriptor_is_capped():
    get = FakeGet(FakeResponse(200, b"x" * (RELEASE_DESCRIPTOR_MAX_BYTES + 1)))
    with pytest.raises(net.NetworkError):
        _network(get).LatestDescriptor("owner/tool")
    assert get.calls[0][0] == ("https://github.com/owner/tool/releases/"
                               "latest/download/autona-plugin.json")


# ── the download ────────────────────────────────────────────────────────

URL = "https://github.com/owner/tool/releases/download/v1.0.0/tool.zip"


def test_a_download_writes_the_file_and_says_how_far_it_is(tmp_path):
    target = tmp_path / "tool.zip.part"
    get = FakeGet(FakeResponse(200, chunks=[b"ab", b"cd", b"ef"]))
    seen = []
    _network(get).Download("owner/tool", "v1.0.0", "tool.zip", str(target),
                           6, progress=lambda done, size: seen.append(
                               (done, size)))
    assert target.read_bytes() == b"abcdef"
    assert seen == [(2, 6), (4, 6), (6, 6)]
    assert get.calls[0][0] == URL
    assert "Range" not in get.calls[0][1]


def test_a_download_resumes_from_where_the_part_ends(tmp_path):
    target = tmp_path / "tool.zip.part"
    target.write_bytes(b"abc")
    get = FakeGet(FakeResponse(206, b"def", headers={
        "Content-Range": "bytes 3-5/6"}))
    _network(get).Download("owner/tool", "v1.0.0", "tool.zip", str(target), 6)
    assert target.read_bytes() == b"abcdef"
    assert get.calls[0][1]["Range"] == "bytes=3-"


def test_a_resume_answered_whole_starts_over(tmp_path):
    target = tmp_path / "tool.zip.part"
    target.write_bytes(b"zzz")
    get = FakeGet(FakeResponse(200, b"abcdef"))
    _network(get).Download("owner/tool", "v1.0.0", "tool.zip", str(target), 6)
    assert target.read_bytes() == b"abcdef"


def test_a_resume_not_where_the_part_ends_fails(tmp_path):
    target = tmp_path / "tool.zip.part"
    target.write_bytes(b"abc")
    get = FakeGet(FakeResponse(206, b"cdef", headers={
        "Content-Range": "bytes 2-5/6"}))
    with pytest.raises(net.NetworkError):
        _network(get).Download("owner/tool", "v1.0.0", "tool.zip",
                               str(target), 6)


def test_a_range_refused_starts_over_once(tmp_path):
    target = tmp_path / "tool.zip.part"
    target.write_bytes(b"abc")
    get = FakeGet(FakeResponse(416), FakeResponse(200, b"abcdef"))
    _network(get).Download("owner/tool", "v1.0.0", "tool.zip", str(target), 6)
    assert target.read_bytes() == b"abcdef"
    assert "Range" not in get.calls[1][1]


def test_a_part_larger_than_the_release_starts_over(tmp_path):
    target = tmp_path / "tool.zip.part"
    target.write_bytes(b"0123456789")
    get = FakeGet(FakeResponse(200, b"abcdef"))
    _network(get).Download("owner/tool", "v1.0.0", "tool.zip", str(target), 6)
    assert target.read_bytes() == b"abcdef"
    assert "Range" not in get.calls[0][1]


def test_a_download_past_its_size_is_cut_off(tmp_path):
    target = tmp_path / "tool.zip.part"
    get = FakeGet(FakeResponse(200, chunks=[b"abcd", b"efgh"]))
    with pytest.raises(net.NetworkError):
        _network(get).Download("owner/tool", "v1.0.0", "tool.zip",
                               str(target), 6)
    # Nothing past the size is kept: the part is emptied.
    assert target.read_bytes() == b""


def test_a_broken_answer_is_resumed(tmp_path):
    target = tmp_path / "tool.zip.part"
    get = FakeGet(
        FakeResponse(200, chunks=[b"abc"],
                     broken=requests.ConnectionError("reset")),
        FakeResponse(206, b"def", headers={"Content-Range": "bytes 3-5/6"}))
    _network(get).Download("owner/tool", "v1.0.0", "tool.zip", str(target), 6)
    assert target.read_bytes() == b"abcdef"
    assert get.calls[1][1]["Range"] == "bytes=3-"


def test_a_download_that_never_moves_gives_up(tmp_path):
    target = tmp_path / "tool.zip.part"
    get = FakeGet(*[requests.ConnectionError("down")
                    for _ in range(net.DOWNLOAD_RETRIES)])
    with pytest.raises(net.NetworkError):
        _network(get).Download("owner/tool", "v1.0.0", "tool.zip",
                               str(target), 6)
    assert len(get.calls) == net.DOWNLOAD_RETRIES


def test_autona_s_end_stops_a_download(tmp_path):
    target = tmp_path / "tool.zip.part"
    stopping = {"now": False}

    def answer(_url, _headers):
        stopping["now"] = True
        return FakeResponse(200, chunks=[b"abc", b"def"])

    get = FakeGet(answer)
    with pytest.raises(net.NetworkError):
        _network(get, stopping=lambda: stopping["now"]).Download(
            "owner/tool", "v1.0.0", "tool.zip", str(target), 6)
    assert len(get.calls) == 1


def test_a_cancel_never_waits_for_a_retry(tmp_path):
    target = tmp_path / "tool.zip.part"
    state = {"cancelled": False}

    get = FakeGet(FakeResponse(200, chunks=[b"abc"],
                               broken=requests.ConnectionError("stalled")),
                  FakeResponse(200, b"abcdef"))
    slept = []
    network = net.GitHubNetwork(lambda: "2.4.0", get=get,
                                sleep=slept.append)
    with pytest.raises(net.NetworkError):
        # Cancelled after the first chunk, while the answer stalls.
        network.Download("owner/tool", "v1.0.0", "tool.zip", str(target), 6,
                         progress=lambda done, size: state.update(
                             cancelled=True),
                         cancelled=lambda: state["cancelled"])
    # No pause, no second request; what came is kept for a resume.
    assert len(get.calls) == 1 and slept == []
    assert target.read_bytes() == b"abc"


def test_a_cancelled_download_makes_no_request(tmp_path):
    get = FakeGet()
    with pytest.raises(net.NetworkError):
        _network(get).Download("owner/tool", "v1.0.0", "tool.zip",
                               str(tmp_path / "x.part"), 6,
                               cancelled=lambda: True)
    assert get.calls == []


def test_a_release_asset_that_does_not_fit_a_url_is_never_requested(
        tmp_path):
    get = FakeGet()
    network = _network(get)
    for name, tag, zipName, size in (
            ("owner/tool", "v1/../x", "tool.zip", 6),
            ("owner/tool", "v1", "a/b.zip", 6),
            ("owner/tool", "v1", "a b.zip", 6),
            ("owner/tool", "v1", "tool.zip", 0),
            ("owner", "v1", "tool.zip", 6)):
        with pytest.raises(net.NetworkError):
            network.Download(name, tag, zipName,
                             str(tmp_path / "x.part"), size)
    assert get.calls == []
