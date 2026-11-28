"""GitHub as the plugin installs and the listing read it (ADR-009 D7,
appendix C.3 / C.5; wiring I6): PluginTypes.ReleaseNetwork, plus the
listing's fetch (``GetBytes``).

What it asks
------------
- ``RepoName(repoId)``: ``GET https://api.github.com/repositories/<id>``
  -> ``full_name``. ``RepoId(name)``: ``GET https://api.github.com/repos/
  <owner>/<repo>`` -> ``id`` (a renamed repository answers a 301 to
  ``/repositories/<id>``, followed). Unauthenticated (60 an hour per IP: C.3
  asks it once per install), ``Accept: application/vnd.github+json``.
- ``LatestDescriptor(name)``: ``https://github.com/<name>/releases/latest/
  download/autona-plugin.json`` (RELEASE_DESCRIPTOR_MAX_BYTES at most; no
  API, as C.4 wants).
- ``Download(name, tag, zipName, target, size)``: ``https://github.com/
  <name>/releases/download/<tag>/<zipName>`` into ``target`` (``<id>.part``):
  resumed with ``Range: bytes=<what is there>-`` when the file is there --
  a 206 starting there appends, a 200 (the server ignored the range) starts
  over, a 416 starts over once; cut off past ``size`` (the part removed);
  the connection's breaks are tried again (DOWNLOAD_RETRIES in a row
  without a byte, DOWNLOAD_PAUSE_SECS apart); ``progress(done, size)``
  after each chunk.
- ``GetBytes(url, maxBytes)``: one file (the listing's plugins.json).

The rules every request keeps
-----------------------------
- https only, to the GitHub hosts of ALLOWED_HOSTS (measured 2026-11-28: a
  release asset is ``github.com`` -> 302 ``github.com/.../releases/download/
  <tag>/...`` -> 302 ``release-assets.githubusercontent.com``;
  ``objects.githubusercontent.com`` is where they were before; the listing
  is ``raw.githubusercontent.com``; the API ``api.github.com``). Redirects
  are followed here (requests' own following is off), each target checked
  against the same rule (no userinfo, no port but 443), MAX_REDIRECTS at
  most. Anything else is a NetworkError.
- TIMEOUT (connect, read): the read one per receive, short, so Autona's
  end (``stopping()``) is seen every few seconds; ``stopping()`` is also
  asked before each request and each chunk.
- ``User-Agent: Autona/<version>``.

Why requests and not urllib: the existing release downloads (core's
ArchiveWorkerInstaller, the updater) use it, with the same (connect, read)
timeouts and the same Range resume; this follows them.

Any failure raises (NetworkError, requests' RequestException, OSError):
the installer reads any exception as a network failure. Logs: the outcome
and an exception's type only, never a URL with a query, a path or a value
(E.3). Never called with a lock held.

Nothing is made, read or written on import (pitfalls #1); no Qt.
"""

import json
import os
import re
import time
from typing import Any, Callable, Optional
from urllib.parse import quote, urljoin, urlsplit

import requests
from loguru import logger

from .PluginRegistry import GITHUB_REPO
from .PluginTypes import RELEASE_DESCRIPTOR_MAX_BYTES

API_ROOT = "https://api.github.com"
DOWNLOAD_ROOT = "https://github.com"
DESCRIPTOR_NAME = "autona-plugin.json"
ALLOWED_HOSTS = frozenset({
    "github.com",
    "api.github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
MAX_REDIRECTS = 5
# requests' (connect, read) timeouts; the read one is per receive.
TIMEOUT = (5, 10)
# A repository's API answer (the fields read are a few; the whole is a few
# KB).
API_MAX_BYTES = 1024 * 1024
DOWNLOAD_RETRIES = 5
DOWNLOAD_PAUSE_SECS = 1.0
_CHUNK = 64 * 1024
_REDIRECTS = (301, 302, 303, 307, 308)


class NetworkError(Exception):
    """A request refused or failed (its words carry no URL or path)."""


def _RangeStart(response) -> Optional[int]:
    """Where a 206's Content-Range (``bytes START-END/TOTAL``) starts, or
    None (ArchiveWorkerInstaller's rule)."""
    match = re.fullmatch(r"bytes\s+([0-9]+)-[0-9]+/(?:[0-9]+|\*)",
                         (response.headers.get("Content-Range") or "").strip())
    return int(match.group(1)) if match else None


def AllowedUrl(url: Any) -> bool:
    """Whether a request (or a redirect) may go to ``url``: https, a host of
    ALLOWED_HOSTS, no userinfo, no port but 443."""
    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == "https" and parts.username is None
            and parts.password is None and port in (None, 443)
            and (parts.hostname or "").lower() in ALLOWED_HOSTS)


def _RepoName(name: Any) -> bool:
    return (isinstance(name, str) and bool(GITHUB_REPO.fullmatch(name))
            and name.split("/", 1)[1] not in (".", ".."))


def _UrlPart(text: Any) -> bool:
    """A tag / zip name that can go in a URL path (PluginInstaller's rule;
    quoted all the same)."""
    return (isinstance(text, str) and bool(text) and len(text) <= 200
            and not any(ch in "/\\%?#" or ord(ch) < 32 or ord(ch) == 127
                        or ch.isspace() for ch in text)
            and ".." not in text)


class GitHubNetwork:
    """``version()``: this Autona's version for the User-Agent. ``stopping()``:
    Autona is ending (TaskExecutor's ``stopping``). ``get``: requests.get
    (a test's stand-in). ``sleep``: time.sleep (the retries' pause)."""

    def __init__(self, version: Callable[[], Optional[str]] = lambda: "", *,
                 stopping: Callable[[], bool] = lambda: False,
                 get: Callable[..., Any] = requests.get,
                 sleep: Callable[[float], None] = time.sleep):
        self._version = version
        self._stopping = stopping
        self._get = get
        self._sleep = sleep

    # ── the requests ───────────────────────────────────────────────────

    def _Headers(self, api: bool = False, extra=None) -> dict:
        try:
            version = self._version() or ""
        except Exception:
            version = ""
        headers = {"User-Agent": f"Autona/{version}" if version else "Autona"}
        if api:
            headers["Accept"] = "application/vnd.github+json"
            headers["X-GitHub-Api-Version"] = "2022-11-28"
        if extra:
            headers.update(extra)
        return headers

    def _Step(self, cancelled: Optional[Callable[[], bool]] = None) -> None:
        if self._stopping():
            raise NetworkError("stopped")
        if cancelled is not None and cancelled():
            raise NetworkError("cancelled")

    def _Open(self, url: str, headers: dict,
              cancelled: Optional[Callable[[], bool]] = None):
        """The response of ``url`` (streamed), the redirects followed and
        each one checked (AllowedUrl); ``cancelled`` looked at before each
        request. The caller closes it."""
        for _hop in range(MAX_REDIRECTS + 1):
            if not AllowedUrl(url):
                raise NetworkError("a host that is not GitHub's")
            self._Step(cancelled)
            response = self._get(url, headers=headers, stream=True,
                                 timeout=TIMEOUT, allow_redirects=False)
            if response.status_code not in _REDIRECTS:
                return response
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise NetworkError("a redirect without a location")
            url = urljoin(url, location)
        raise NetworkError("too many redirects")

    def _Read(self, response, maxBytes: int) -> bytes:
        """The whole body, at most ``maxBytes`` (more: NetworkError)."""
        declared = response.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > maxBytes:
            raise NetworkError("the answer is too large")
        body = bytearray()
        for chunk in response.iter_content(_CHUNK):
            self._Step()
            if not chunk:
                continue
            body += chunk
            if len(body) > maxBytes:
                raise NetworkError("the answer is too large")
        return bytes(body)

    def GetBytes(self, url: str, maxBytes: int, *, api: bool = False
                 ) -> bytes:
        """One file's bytes (200 only), at most ``maxBytes``."""
        response = self._Open(url, self._Headers(api))
        try:
            if response.status_code != 200:
                raise NetworkError(f"HTTP {response.status_code}")
            return self._Read(response, maxBytes)
        finally:
            response.close()

    def _ApiObject(self, path: str) -> dict:
        content = self.GetBytes(API_ROOT + path, API_MAX_BYTES, api=True)
        data = json.loads(content.decode("utf-8"))
        if not isinstance(data, dict):
            raise NetworkError("the API's answer is not an object")
        return data

    # ── ReleaseNetwork ─────────────────────────────────────────────────

    def RepoName(self, repoId: int) -> str:
        if not (isinstance(repoId, int) and not isinstance(repoId, bool)
                and repoId > 0):
            raise NetworkError("not a repository id")
        name = self._ApiObject(f"/repositories/{repoId}").get("full_name")
        if not _RepoName(name):
            raise NetworkError("not a repository name")
        return name

    def RepoId(self, name: str) -> int:
        if not _RepoName(name):
            raise NetworkError("not a repository name")
        repoId = self._ApiObject(f"/repos/{name}").get("id")
        if not (isinstance(repoId, int) and not isinstance(repoId, bool)
                and repoId > 0):
            raise NetworkError("not a repository id")
        return repoId

    def LatestDescriptor(self, name: str) -> bytes:
        if not _RepoName(name):
            raise NetworkError("not a repository name")
        return self.GetBytes(
            f"{DOWNLOAD_ROOT}/{name}/releases/latest/download/"
            f"{DESCRIPTOR_NAME}", RELEASE_DESCRIPTOR_MAX_BYTES)

    def Download(self, name: str, tag: str, zipName: str, target: str,
                 size: int, progress: Optional[Callable[[int, int], None]]
                 = None, cancelled: Optional[Callable[[], bool]] = None
                 ) -> None:
        """``cancelled()`` is looked at as Autona's end is: before each
        request, each chunk and each retry's pause (a cancel never waits for
        a retry)."""
        if not (_RepoName(name) and _UrlPart(tag) and _UrlPart(zipName)):
            raise NetworkError("not a release asset")
        if not (isinstance(size, int) and not isinstance(size, bool)
                and size > 0):
            raise NetworkError("not a size")
        url = (f"{DOWNLOAD_ROOT}/{name}/releases/download/"
               f"{quote(tag, safe='')}/{quote(zipName, safe='')}")
        try:
            done = os.path.getsize(target)
        except OSError:
            done = 0
        if done > size:
            done = 0
        mode = "r+b" if os.path.exists(target) else "wb"
        idle = 0
        restartedOnce = False
        with open(target, mode) as out:
            out.truncate(done)
            out.seek(done)
            while done < size:
                self._Step(cancelled)
                before = done
                extra = {"Range": f"bytes={done}-"} if done else None
                try:
                    response = self._Open(url, self._Headers(extra=extra),
                                          cancelled)
                    try:
                        status = response.status_code
                        if status == 416 and done and not restartedOnce:
                            # The range is not the file's (another file
                            # under the name): once from the start.
                            restartedOnce = True
                            out.seek(0)
                            out.truncate()
                            done = 0
                            continue
                        if status not in (200, 206):
                            raise NetworkError(f"HTTP {status}")
                        if status == 206 and _RangeStart(response) != done:
                            raise NetworkError("the resume is not where "
                                               "the file ends")
                        if status == 200 and done:
                            logger.info("Plugin download: the server sent "
                                        "the whole file again")
                            out.seek(0)
                            out.truncate()
                            done = 0
                        for chunk in response.iter_content(_CHUNK):
                            self._Step(cancelled)
                            if not chunk:
                                continue
                            if done + len(chunk) > size:
                                raise _TooLarge()
                            out.write(chunk)
                            done += len(chunk)
                            if progress is not None:
                                progress(done, size)
                    finally:
                        response.close()
                    if done < size:
                        # The answer ended early: as a broken connection.
                        raise requests.ConnectionError("the answer ended")
                except _TooLarge:
                    out.seek(0)
                    out.truncate()
                    raise NetworkError("the download is larger than its "
                                       "release says") from None
                except requests.RequestException as error:
                    self._Step(cancelled)
                    idle = 0 if done > before else idle + 1
                    if idle >= DOWNLOAD_RETRIES:
                        raise NetworkError(
                            f"the download failed ({type(error).__name__})"
                        ) from None
                    logger.info(f"Plugin download: resumed "
                                f"({type(error).__name__})")
                    self._sleep(DOWNLOAD_PAUSE_SECS)
                    self._Step(cancelled)
            out.flush()
            os.fsync(out.fileno())


class _TooLarge(Exception):
    pass
