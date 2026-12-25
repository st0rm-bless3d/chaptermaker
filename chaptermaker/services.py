"""Audiobookshelf, which shows the chapters, and qBittorrent, which may still share a book."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from pathlib import PurePosixPath

KEEP_LIST = 3600                # seconds before an unknown book makes us read the list of books again


class Unavailable(Exception):
    """A service did not answer as expected."""

    def __init__(self, message: str, code: int = 0):
        super().__init__(message)
        self.code = code


class _StayHere(urllib.request.HTTPRedirectHandler):
    """The sign-in must not travel to another address."""

    def redirect_request(self, request, file, code, message, headers, address):
        raise Unavailable(f"{request.host} redirects to {address}; please configure that address", code)


def _open(opener: urllib.request.OpenerDirector, request: urllib.request.Request, seconds: int) -> bytes:
    try:
        with opener.open(request, timeout=seconds) as answer:
            return answer.read()
    except urllib.error.HTTPError as error:
        path = urllib.parse.urlsplit(request.full_url).path
        raise Unavailable(f"{request.host} answered {error.code} to {path}", error.code) from error
    except OSError as error:
        raise Unavailable(f"{request.host}: {error}") from error


def _upward(path: str) -> list[str]:
    """A path inside the library and the folders above it, longest first."""
    parts = PurePosixPath(path).parts
    return ["/".join(parts[:count]) for count in range(len(parts), 0, -1)]


class Audiobookshelf:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        self._opener = urllib.request.build_opener(_StayHere)
        self._books: dict[str, tuple[str, int]] = {}
        self._read: float | None = None

    def _call(self, path: str, body=None):
        request = urllib.request.Request(self.url + path, None if body is None else json.dumps(body).encode(), self._headers)
        answer = _open(self._opener, request, 300)
        return json.loads(answer) if answer[:1] in (b"{", b"[") else None

    def _list(self) -> dict[str, tuple[str, int]]:
        """Number and count of chapters of every book, by its path."""
        books = {}
        for library in self._call("/api/libraries")["libraries"]:
            if library["mediaType"] != "book":
                continue
            for item in self._call(f"/api/libraries/{library['id']}/items?limit=0&minified=1")["results"]:
                parts = PurePosixPath(item["path"]).parts[1:]
                # Our library may start higher up than the server's: "fiction/Author/Title" there is "Author/Title".
                for start in range(len(parts) - len(PurePosixPath(item["relPath"]).parts) + 1):
                    books["/".join(parts[start:])] = item["id"], item["media"].get("numChapters") or 0
        return books

    def _find(self, path: str) -> tuple[str, int] | None:
        """A book is a folder, or a file that lies directly in the library."""
        for again in (False, True):
            found = next((self._books[part] for part in _upward(path) if part in self._books), None)
            if found or again or self._read is not None and time.monotonic() - self._read < KEEP_LIST:
                return found
            self._books, self._read = self._list(), time.monotonic()

    def chapters(self, path: str) -> int:
        """How many chapters the server shows for this book."""
        found = self._find(path)
        return found[1] if found else 0

    def show(self, path: str, chapters: list[tuple[float, str]], length: float) -> bool:
        """Make the server show these chapters. False while it does not list the book."""
        found = self._find(path)
        if not found:
            return False
        item = f"/api/items/{found[0]}"
        if path not in self._books:      # The server cannot read a single book again that is only a file.
            self._call(item + "/scan", {})
        shown = self._call(item)["media"]["chapters"]
        if len(shown) != len(chapters) or any(abs(theirs["start"] - start) > 1 or theirs["title"] != title
                                              for theirs, (start, title) in zip(shown, chapters)):
            ends = [start for start, _ in chapters[1:]] + [length]
            self._call(item + "/chapters", {"chapters": [
                {"id": number, "start": start, "end": end, "title": title}
                for number, ((start, title), end) in enumerate(zip(chapters, ends))]})
        self._books[next(part for part in _upward(path) if part in self._books)] = found[0], len(chapters)
        return True


class QBittorrent:
    """A torrent can no longer share a file that has changed, so its files are left alone."""

    def __init__(self, url: str, user: str = "", password: str = ""):
        self.url = url.rstrip("/")
        self._sign_in = urllib.parse.urlencode({"username": user, "password": password}).encode() if user else None
        self._opener = urllib.request.build_opener(_StayHere, urllib.request.HTTPCookieProcessor(CookieJar()))

    def _call(self, path: str, body: bytes | None = None) -> bytes:
        return _open(self._opener, urllib.request.Request(self.url + path, body, {"Referer": self.url}), 30)

    def progress(self, path: str) -> float | None:
        """How much of the torrent that uses this file is there, from 0 to 1. None when no torrent uses it."""
        try:
            torrents = self._call("/api/v2/torrents/info")
        except Unavailable as error:
            if error.code not in (401, 403) or not self._sign_in:
                raise
            self._call("/api/v2/auth/login", self._sign_in)
            torrents = self._call("/api/v2/torrents/info")
        # The library may have another name over there, so only the ends of the paths are compared.
        ends = tuple("/" + part for part in _upward(path))
        return min((torrent["progress"] for torrent in json.loads(torrents)
                    if torrent.get("content_path", "").rstrip("/").endswith(ends)), default=None)
