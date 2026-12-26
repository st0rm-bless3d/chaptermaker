import errno
import os
import stat
import subprocess

import numpy as np
import pytest
from conftest import save, speech
from mutagen import File
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, COMM, ID3, PRIV, TIT2, TXXX
from mutagen.mp4 import MP4, MP4Cover

from chaptermaker import write
from chaptermaker.book import probe

CHAPTERS = [(0.0, "Opening"), (9.75, "One: “Été” = 1; #2 \\ 3"), (20.5, "Two, a much longer title than the others"), (30.62, "3")]


def times(path):
    return [(round(start, 2), title) for start, title in probe(path).chapters]


@pytest.fixture(scope="module")
def jpeg(tmp_path_factory):
    path = tmp_path_factory.mktemp("cover") / "cover.jpg"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=32x32", "-frames:v", "1", str(path)], check=True)
    return path.read_bytes()


def with_tags(path, jpeg):
    """Tags that programs often lose: private ones, unusual names and the cover."""
    if path.suffix == ".mp3":
        tags = ID3()
        for tag in (TIT2(encoding=3, text="A Book"), TXXX(encoding=3, desc="ASIN", text="B000000001"), PRIV(owner="me", data=b"\0\1"),
                    COMM(encoding=3, lang="eng", desc="", text="A comment"), APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=jpeg)):
            tags.add(tag)
        tags.save(path, v2_version=3)
    elif path.suffix in (".m4b", ".m4a"):
        tags = MP4(path)
        tags["\xa9nam"], tags["----:com.apple.iTunes:ASIN"], tags["covr"] = "A Book", b"B000000001", [MP4Cover(jpeg, MP4Cover.FORMAT_JPEG)]
        tags.save()
    else:
        tags = File(path)
        tags["title"], tags["asin"] = "A Book", "B000000001"
        if isinstance(tags, FLAC):
            cover = Picture()
            cover.data, cover.type, cover.mime = jpeg, 3, "image/jpeg"
            tags.add_picture(cover)
        tags.save()
    return path


def other_tags(path):
    if path.suffix == ".mp3":
        return {key: repr(value) for key, value in ID3(path, translate=False).items() if key[:4] not in ("CHAP", "CTOC")}
    return {key: repr(value) for key, value in File(path).tags.items() if not key.lower().startswith("chapter")}


@pytest.mark.parametrize("name, options", [
    ("book.mp3", ["-b:a", "48k"]), ("book.m4b", ["-b:a", "48k", "-f", "ipod"]), ("book.m4a", ["-b:a", "48k"]),
    ("book.opus", ["-b:a", "32k"]), ("book.ogg", ["-c:a", "libvorbis"]), ("book.flac", [])])
def test_chapters_go_in_and_out_and_nothing_else_changes(tmp_path, jpeg, name, options):
    path = with_tags(save(tmp_path / name, speech(40), *options), jpeg)
    path.chmod(0o640)
    tags, sound, length = other_tags(path), write._sound(path), probe(path).length
    write.write(path, CHAPTERS, length)
    assert times(path) == CHAPTERS
    assert (other_tags(path), write._sound(path)) == (tags, sound)
    assert path.stat().st_mode & 0o777 == 0o640 and [item.name for item in tmp_path.iterdir()] == [name]
    write.write(path, CHAPTERS[:2], length)
    assert times(path) == CHAPTERS[:2]
    write.write(path, [], length)
    assert (times(path), other_tags(path), write._sound(path)) == ([], tags, sound)


def test_mp3_sound_under_an_m4b_name(tmp_path):
    path = save(tmp_path / "book.mp3", speech(40), "-b:a", "48k").rename(tmp_path / "book.m4b")
    sound = write._sound(path)
    write.write(path, CHAPTERS, 40)
    assert times(path) == CHAPTERS and probe(path).container == "mp3" and write._sound(path) == sound
    write.write(path, [], 40)
    assert times(path) == [] and write._sound(path) == sound
    assert [item.name for item in tmp_path.iterdir()] == ["book.m4b"]


def test_opus_behind_an_id3_tag(tmp_path):
    path = save(tmp_path / "book.opus", speech(40), "-b:a", "32k")
    tags = ID3()
    tags.add(TIT2(encoding=3, text="A Book"))
    tags.save(tmp_path / "front")
    front = (tmp_path / "front").read_bytes()
    path.write_bytes(front + path.read_bytes())
    (tmp_path / "front").unlink()
    sound = write._sound(path)
    for chapters in (CHAPTERS, CHAPTERS[:2], []):
        write.write(path, chapters, 40)
        assert times(path) == chapters and write._sound(path) == sound
        assert path.read_bytes().startswith(front + b"OggS")
    assert [item.name for item in tmp_path.iterdir()] == ["book.opus"]


def test_a_file_without_any_tags(tmp_path):
    path = save(tmp_path / "book.mp3", speech(40), "-b:a", "48k", "-id3v2_version", "0", "-write_id3v1", "0")
    write.write(path, CHAPTERS, 40)
    assert times(path) == CHAPTERS


def test_a_copy_that_sounds_different_is_thrown_away(tmp_path, monkeypatch):
    path = save(tmp_path / "book.mp3", speech(40), "-b:a", "48k")
    before = path.read_bytes()
    real = write._mp3
    monkeypatch.setattr(write, "_mp3", lambda old, new, *rest: (real(old, new, *rest), new.write_bytes(new.read_bytes()[:-5000])))
    with pytest.raises(write.NotWritten, match="sound"):
        write.write(path, CHAPTERS, 40)
    assert path.read_bytes() == before and len(list(tmp_path.iterdir())) == 1


def test_long_titles_in_an_mp3(tmp_path):
    path = save(tmp_path / "book.mp3", speech(40), "-b:a", "48k")
    ID3().save(path, v2_version=4)
    titles = ["Night has fully fallen by the time anybody leaves the house across the bay", "é" * 90, "The end"]
    write.write(path, list(zip((0.0, 10.0, 20.0), titles)), 40)
    assert times(path) == [(0.0, titles[0]), (10.0, "é" * 61 + "…"), (20.0, "The end")]


def test_a_stated_length_that_is_too_short(tmp_path):
    path = save(tmp_path / "book.m4b", speech(40), "-b:a", "48k", "-f", "ipod")
    write.write(path, CHAPTERS, 5)
    assert times(path) == CHAPTERS


def test_many_chapters(tmp_path):
    path = save(tmp_path / "book.mp3", speech(310), "-b:a", "32k")
    chapters = [(float(number), f"Chapter {number}") for number in range(300)]
    write.write(path, chapters, 310)
    assert times(path) == chapters


@pytest.mark.parametrize("name, options", [("book.wav", []), ("book.mp3", ["-b:a", "64k"]), ("book.aac", ["-b:a", "48k"])])
def test_an_m4b_replaces_the_book_and_the_original_can_be_kept(tmp_path, jpeg, name, options):
    path = save(tmp_path / "library" / name, speech(40), *options, "-metadata", "title=A Book")
    (path.parent / "cover.jpg").write_bytes(jpeg)
    new = write.convert(path, CHAPTERS, probe(path), tmp_path / "originals")
    assert (new.name, times(new), MP4(new)["covr"]) == ("book.m4b", CHAPTERS, [jpeg])
    assert not path.exists() and (tmp_path / "originals" / name).is_file()
    with pytest.raises(write.NotWritten, match="exists"):
        write.convert(save(path, speech(40), *options), CHAPTERS, probe(path), None)
    assert path.exists() and np.isclose(probe(new).length, 40, atol=0.2)


@pytest.mark.parametrize("name,options", [
    ("book.mp3", []), ("book.m4b", ["-f", "ipod"]), ("book.m4a", []),
    ("book.opus", []), ("book.ogg", ["-c:a", "libvorbis"]), ("book.flac", []), ("book.wav", [])])
def test_full_disk_at_flush_keeps_the_source(tmp_path, name, options, monkeypatch):
    path = save(tmp_path / name, speech(4), *options)
    before = path.read_bytes()

    def full(fd):
        assert stat.S_ISREG(os.fstat(fd).st_mode)
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="disk full"):
        if name.endswith(".wav"):
            write.convert(path, CHAPTERS[:1], probe(path), None)
        else:
            write.write(path, CHAPTERS[:1], 4)
    assert path.read_bytes() == before and list(tmp_path.iterdir()) == [path]


def test_conversion_keeps_source_until_the_new_name_is_durable(tmp_path, monkeypatch):
    path = save(tmp_path / "book.wav", speech(4))
    before = path.read_bytes()
    target = path.with_suffix(".m4b")
    sync = os.fsync

    def interrupted(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode) and target.exists():
            raise OSError("interrupted")
        sync(fd)

    monkeypatch.setattr(os, "fsync", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        write.convert(path, CHAPTERS[:1], probe(path), None)
    assert path.read_bytes() == before and times(target) == CHAPTERS[:1]


def test_a_share_without_hard_links(tmp_path, monkeypatch):
    def refused(*_):
        raise OSError(errno.EPERM, "no hard links here")
    monkeypatch.setattr(os, "link", refused)
    new, target = tmp_path / "new", tmp_path / "book.m4b"
    new.write_bytes(b"new")
    write._name(new, target)
    assert target.read_bytes() == b"new"
    new.write_bytes(b"other")
    with pytest.raises(FileExistsError):
        write._name(new, target)
    assert target.read_bytes() == b"new"
    write._keep(target, tmp_path / "originals" / "book.m4b")
    assert (tmp_path / "originals" / "book.m4b").read_bytes() == b"new"


def test_existing_original_is_never_replaced(tmp_path):
    path = save(tmp_path / "book.wav", speech(4))
    originals = tmp_path / "originals"
    originals.mkdir()
    previous = originals / path.name
    previous.write_bytes(b"earlier recording")
    with pytest.raises(write.NotWritten, match="exists"):
        write.convert(path, CHAPTERS[:1], probe(path), originals)
    assert previous.read_bytes() == b"earlier recording" and path.exists()
    assert not path.with_suffix(".m4b").exists()


def test_other_files_in_the_book_folder_are_left_alone(tmp_path):
    path = save(tmp_path / "book.mp3", speech(4))
    other = tmp_path / "other"
    other.write_bytes(b"another file")
    link = tmp_path / ".chaptermaker.mp3"
    link.symlink_to(other)
    write.write(path, CHAPTERS[:1], 4)
    assert link.is_symlink() and other.read_bytes() == b"another file"


def test_a_book_replaced_during_verification_is_kept(tmp_path, monkeypatch):
    path = save(tmp_path / "book.mp3", speech(4))
    replacement = save(tmp_path / "replacement.mp3", speech(5))
    before = replacement.read_bytes()
    sound = write._sound

    def checked(file):
        result = sound(file)
        if file == path:
            replacement.replace(path)
        return result

    monkeypatch.setattr(write, "_sound", checked)
    with pytest.raises(write.NotWritten, match="changed"):
        write.write(path, CHAPTERS[:1], 4)
    assert path.read_bytes() == before


def test_another_audio_track_is_not_discarded(tmp_path):
    path = save(tmp_path / "book.m4b", speech(4), "-map", "0:a", "-map", "0:a", "-f", "ipod")
    before = path.read_bytes()
    with pytest.raises(write.NotWritten, match="audio track"):
        write.write(path, CHAPTERS[:1], 4)
    assert path.read_bytes() == before
