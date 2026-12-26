import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from chaptermaker import editions, services
from chaptermaker.services import Audiobookshelf, QBittorrent, Unavailable


@pytest.fixture
def serve():
    """A small web server. The test gives it a function (method, path, body, headers) -> answer or status."""
    running = []

    def start(answer):
        class Handler(BaseHTTPRequestHandler):
            def handle_any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                result = answer(self.command, self.path, body, self.headers)
                status, result, more = result if isinstance(result, tuple) else (200, result, {})
                self.send_response(status)
                for name, value in more.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode() if not isinstance(result, str) else result.encode())

            do_GET = do_POST = handle_any

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server in running:
        server.shutdown()
        server.server_close()


def shelf(serve, chapters, posted):
    def answer(method, path, body, headers):
        assert headers["Authorization"] == "Bearer secret"
        if path == "/api/libraries":
            return {"libraries": [{"id": "books", "mediaType": "book"}, {"id": "casts", "mediaType": "podcast"}]}
        if path.startswith("/api/libraries/books/items"):
            return {"results": [
                {"id": "one", "path": "/data/fiction/Author/Title", "relPath": "Author/Title", "media": {"numChapters": len(chapters)}},
                {"id": "two", "path": "/data/fiction/Loose.mp3", "relPath": "Loose.mp3", "media": {"numChapters": 1}}]}
        if path == "/api/items/two/scan":
            return 500, {}, {}
        if method == "POST":
            posted.append((path, json.loads(body)))
            return "OK"
        assert path in ("/api/items/one", "/api/items/two")
        return {"media": {"chapters": chapters}}
    return Audiobookshelf(serve(answer), "secret")


def test_the_server_shows_the_new_chapters(serve):
    posted = []
    server = shelf(serve, [{"start": 0, "title": "Whole book"}], posted)
    assert server.show("Author/Title/book.mp3", [(0.0, "One"), (60.5, "Two")], 100.0)
    assert posted == [("/api/items/one/scan", {}), ("/api/items/one/chapters", {"chapters": [
        {"id": 0, "start": 0.0, "end": 60.5, "title": "One"}, {"id": 1, "start": 60.5, "end": 100.0, "title": "Two"}]})]
    assert server.chapters("Author/Title/book.mp3") == 2


def test_a_book_that_is_only_a_file_gets_its_chapters_without_a_scan(serve):
    posted = []
    assert shelf(serve, [{"start": 0, "title": "Whole book"}], posted).show("Loose.mp3", [(0.0, "One"), (60.5, "Two")], 100.0)
    assert [path for path, _ in posted] == ["/api/items/two/chapters"]


def test_chapters_that_the_server_read_itself_are_left_alone(serve):
    posted = []
    server = shelf(serve, [{"start": 0, "title": "One"}, {"start": 60.52, "title": "Two"}], posted)
    assert server.show("Author/Title/book.mp3", [(0.0, "One"), (60.5, "Two")], 100.0)
    assert [path for path, _ in posted] == ["/api/items/one/scan"]


def test_books_are_matched_by_their_place_in_the_library(serve):
    server = shelf(serve, [], [])
    assert (server.chapters("Loose.mp3"), server.chapters("fiction/Loose.mp3")) == (1, 1)
    assert not server.show("Other/Title/book.mp3", [], 1.0) and not server.show("Title/book.mp3", [], 1.0)


def test_the_token_does_not_follow_a_redirect(serve):
    asked = []
    other = serve(lambda method, path, body, headers: asked.append(path) or {"libraries": []})
    first = serve(lambda *args: (302, "", {"Location": other + "/api/libraries?state=private"}))
    with pytest.raises(Unavailable, match="redirects") as error:
        Audiobookshelf(first, "secret").chapters("Loose.mp3")
    assert not asked and "private" not in str(error.value)


def test_catalogue_answers_are_bounded(serve, monkeypatch):
    monkeypatch.setattr(services, "MAX_REPLY", 32)
    with pytest.raises(editions.Unreachable, match="too large"):
        editions._get(serve(lambda *args: {"books": ["x" * 32]}))


@pytest.mark.parametrize("reply", [{}, "not JSON", [{"progress": 1}], (206, [], {}), (200, [], {"Content-Length": "3"})])
def test_an_incomplete_list_does_not_clear_a_book_for_writing(serve, reply):
    with pytest.raises(Unavailable):
        QBittorrent(serve(lambda *args: reply)).progress("Loose.mp3")


def test_a_bad_library_reply_is_retried(serve):
    with pytest.raises(Unavailable):
        Audiobookshelf(serve(lambda *args: "sign in"), "example").chapters("Loose.mp3")


def test_torrents_are_found_after_signing_in(serve):
    def answer(method, path, body, headers):
        if path == "/api/v2/auth/login":
            return (200, "Ok.", {"Set-Cookie": "SID=1; path=/"}) if body == "username=me&password=p%26w" else "Fails."
        if headers.get("Cookie") != "SID=1":
            return 403, "Forbidden", {}
        return [{"content_path": "/downloads/library/Author/Title", "progress": 1},
                {"content_path": "/downloads/library/Author/Half/book.mp3", "progress": 0.5}]
    client = QBittorrent(serve(answer), "me", "p&w")
    assert client.progress("Author/Title/book.mp3") == 1
    assert client.progress("Author/Half/book.mp3") == 0.5
    assert client.progress("Author/Another Title/book.mp3") is None
    with pytest.raises(Unavailable, match="403"):
        QBittorrent(client.url, "me", "wrong").progress("Loose.mp3")
    with pytest.raises(Unavailable):
        QBittorrent("http://127.0.0.1:9").progress("Loose.mp3")
