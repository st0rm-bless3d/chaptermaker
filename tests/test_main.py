import os
import subprocess
import sys
import time

import pytest
from conftest import save, speech

from chaptermaker import __main__ as main
from chaptermaker import finder
from chaptermaker.finder import Found


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    (tmp_path / "state").mkdir()
    save(tmp_path / "books/Author/Title/book.mp3", speech(30), "-b:a", "32k")
    monkeypatch.setattr(finder, "find", lambda *_: Found([(0.0, "One"), (15.0, "Two")], "a test"))
    monkeypatch.setattr(os, "nice", lambda _: None)
    for name in [name for name in os.environ if name.startswith(("CHAPTERMAKER", "AUDIOBOOKSHELF", "QBITTORRENT"))]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("CHAPTERMAKER_LIBRARY", str(tmp_path / "books"))
    monkeypatch.setenv("CHAPTERMAKER_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("CHAPTERMAKER_WAIT", "0")

    def call(*arguments, **settings):
        for name, value in settings.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(sys, "argv", ["chaptermaker", *arguments])
        try:
            main.main()
            code = 0
        except SystemExit as stop:
            code = stop.code
        return code, capsys.readouterr().out
    return call


def test_a_dry_run_changes_nothing(run, tmp_path):
    before = (tmp_path / "books/Author/Title/book.mp3").read_bytes()
    assert run("book", "Author/Title", "--dry-run") == (0, "Author/Title/book.mp3\n  found: a test\n  0:00:00  One\n  0:00:15  Two\n")
    assert run("list") == (0, "") and (tmp_path / "books/Author/Title/book.mp3").read_bytes() == before


def test_scan_list_undo(run):
    assert run("scan")[0] == 0
    assert "Author/Title/book.mp3  (a test)" in run("list", "--status", "done")[1]
    assert run("undo", "Author/Title/book.mp3")[0] == 0
    assert run("list", "--status", "done") == (0, "")
    assert "not added" in run("undo", "Author/Title")[0]


@pytest.mark.parametrize("settings, message", [
    ({"CHAPTERMAKER_WRITE": "tape"}, "file, m4b or audiobookshelf"),
    ({"CHAPTERMAKER_WRITE": "audiobookshelf"}, "AUDIOBOOKSHELF_URL"),
    ({"AUDIOBOOKSHELF_URL": "http://shelf"}, "AUDIOBOOKSHELF_TOKEN"),
    ({"CHAPTERMAKER_LIBRARY": "/nowhere"}, "/nowhere does not exist"),
])
def test_wrong_settings_are_explained(run, settings, message):
    assert message in run("scan", **settings)[0]


def test_wrong_paths_are_explained(run):
    assert "not a book" in run("book", "Author/Nothing")[0]
    assert "not a book" in run("book", "/etc/passwd")[0]


def test_books_wait_for_a_server_that_does_not_answer(run):
    server = {"AUDIOBOOKSHELF_URL": "http://127.0.0.1:9", "AUDIOBOOKSHELF_TOKEN": "x"}
    assert run("scan", **server) == (0, "") and run("list") == (0, "")
    assert "127.0.0.1:9" in run("book", "Author/Title", **server)[0]


def test_the_loop_reports_and_stops_cleanly(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "books").mkdir()
    env = os.environ | {"CHAPTERMAKER_LIBRARY": str(tmp_path / "books"), "CHAPTERMAKER_STATE": str(tmp_path / "state"),
                        "CHAPTERMAKER_METRICS": str(tmp_path / "chaptermaker.prom")}
    other = tmp_path / "other"
    other.write_text("unrelated")
    (tmp_path / "chaptermaker.prom.new").symlink_to(other)
    loop = subprocess.Popen([sys.executable, "-m", "chaptermaker", "watch"], env=env)
    try:
        for _ in range(100):
            if (tmp_path / "chaptermaker.prom").exists():
                break
            time.sleep(0.1)
        text = (tmp_path / "chaptermaker.prom").read_text()
        assert 'chaptermaker_books{status="done"} 0' in text and "chaptermaker_last_tick_timestamp_seconds" in text
        assert (tmp_path / "chaptermaker.prom").stat().st_mode & 0o777 == 0o644
        assert other.read_text() == "unrelated"
        assert loop.poll() is None
    finally:
        loop.terminate()
    assert loop.wait(10) == 0


@pytest.mark.parametrize("name", ["../elsewhere", "linked", "link.mp3"])
def test_paths_cannot_leave_the_library(run, tmp_path, name):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    path = outside / "sound.mp3"
    path.touch()
    (tmp_path / "books/linked").symlink_to(outside)
    (tmp_path / "books/link.mp3").symlink_to(path)
    assert "not a book" in run("book", name)[0]


@pytest.mark.parametrize("command", ["--version", "list"])
def test_summary_commands_do_not_load_audio_packages(tmp_path, command):
    result = subprocess.run([sys.executable, "-S", "-m", "chaptermaker", command],
                            env={"CHAPTERMAKER_STATE": str(tmp_path), "CHAPTERMAKER_LIBRARY": str(tmp_path)},
                            capture_output=True, text=True)
    assert result.returncode == 0
    assert result.stdout.strip() == (main.VERSION if command == "--version" else "")
