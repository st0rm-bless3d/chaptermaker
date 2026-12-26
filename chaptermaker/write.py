"""Put chapters into an audio file. The sound itself is copied, never converted.

Every change is made to a copy beside the book. The copy takes the place of the book
only after its sound has been compared with the original and its chapters read back.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
from pathlib import Path

from mutagen import File, MutagenError
from mutagen.id3 import ID3, ID3NoHeaderError
from mutagen.mp4 import MP4, MP4Cover

from chaptermaker.book import Audio, cover, probe

MP4_FILES = {".m4b", ".m4a"}
TAGGED = {".opus", ".ogg", ".flac"}         # chapters are ordinary tags here
HOLD_CHAPTERS = {".mp3"} | MP4_FILES | TAGGED
COPY = ".chaptermaker"                      # hidden, so that media servers ignore it

Chapters = list[tuple[float, str]]


class NotWritten(Exception):
    """The book stays as it was."""


def _ffmpeg(*arguments, text: str | None = None) -> str:
    result = subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, arguments)],
                            input=text or "", capture_output=True, text=True, errors="replace")
    if result.returncode:
        raise NotWritten((result.stderr.strip() or "FFmpeg failed").splitlines()[-1])
    return result.stdout


def _sound(path: Path) -> str:
    """A checksum of the audio, without tags and covers."""
    return _ffmpeg("-i", path, "-map", "0:a:0", "-c", "copy", "-f", "md5", "-")


def _ends(chapters: Chapters, length: float) -> list[float]:
    # The length that an M4B states can be too short: 32 bits hold 27 hours.
    return [start for start, _ in chapters[1:]] + [max(length, chapters[-1][0] + 1)] if chapters else []


def _ffmetadata(chapters: Chapters, length: float) -> str:
    lines = [";FFMETADATA1"]
    for (start, title), end in zip(chapters, _ends(chapters, length)):
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={round(start * 1000)}", f"END={round(end * 1000)}",
                  "title=" + re.sub(r"([=;#\\\n])", r"\\\1", title)]
    return "\n".join(lines) + "\n"


def _syncsafe(number: int) -> bytes:
    return bytes(number >> shift & 0x7F for shift in (21, 14, 7, 0))


def _title(title: str, version: int) -> bytes:
    """A title frame's text. FFmpeg reads frames within frames only below 128 bytes in version 2.4."""
    if version == 3:
        return b"\1" + title.encode("utf-16") + b"\0\0"
    text = title.encode()
    if len(text) > 125:
        text = text[:122].decode(errors="ignore").rstrip().encode() + "…".encode()
    return b"\3" + text + b"\0"


def _mp3(path: Path, new: Path, chapters: Chapters, length: float) -> None:
    try:
        tags = ID3(path, translate=False)
        if tags.version < (2, 3, 0):
            tags = ID3(path)                # the library brings old tags to version 2.4
    except ID3NoHeaderError:
        tags = ID3()
    sound = tags.size
    version = 3 if tags.version[:2] == (2, 3) else 4
    tags.delall("CHAP")
    tags.delall("CTOC")
    plain = io.BytesIO()
    tags.save(plain, v1=0, v2_version=version, padding=lambda _: 0)

    def frame(name: bytes, body: bytes) -> bytes:
        return name + (_syncsafe(len(body)) if version == 4 else len(body).to_bytes(4, "big")) + b"\0\0" + body

    # The library sorts frames by size, but players show chapters in the order of the file.
    frames = [plain.getvalue()[10:]]
    names = [b"chp%d\0" % number for number in range(len(chapters))]
    if names:                               # the table of contents has room for 255 entries
        frames.append(frame(b"CTOC", b"toc\0\x03" + bytes([len(names[:255])]) + b"".join(names[:255])))
    for name, (start, title), end in zip(names, chapters, _ends(chapters, length)):
        times = b"".join(round(second * 1000).to_bytes(4, "big") for second in (start, end))
        frames.append(frame(b"CHAP", name + times + b"\xff" * 8 + frame(b"TIT2", _title(title, version))))
    body = b"".join(frames)
    with open(path, "rb") as source, open(new, "wb") as copy:
        copy.write(b"ID3" + bytes([version, 0, 0]) + _syncsafe(len(body)) + body)
        source.seek(sound)
        shutil.copyfileobj(source, copy, 1 << 20)


def _id3_in_front(path: Path) -> bytes:
    """An ID3 tag that some program put in front of an Ogg file, or nothing."""
    with open(path, "rb") as source:
        head = source.read(10)
        if len(head) < 10 or head[:3] != b"ID3":
            return b""
        size = 10 + sum(byte << shift for byte, shift in zip(head[6:], (21, 14, 7, 0))) + (10 if head[5] & 0x10 else 0)
        source.seek(0)
        front = source.read(size)
        return front if source.read(4) == b"OggS" else b""


def _copy(path: Path, new: Path, start: int = 0, front: bytes = b"") -> None:
    with open(path, "rb") as source, open(new, "wb") as copy:
        copy.write(front)
        source.seek(start)
        shutil.copyfileobj(source, copy, 1 << 20)


def _tagged(path: Path, new: Path, chapters: Chapters, length: float) -> None:
    front = _id3_in_front(path)             # the tag library cannot write behind it
    _copy(path, new, len(front))
    audio = File(new)
    if audio is None:
        raise NotWritten("the tags cannot be read")
    if audio.tags is None:
        audio.add_tags()
    for key in [key for key in audio.tags.keys() if re.fullmatch(r"chapter\d+(name|url)?", key, re.I)]:
        del audio.tags[key]
    for number, (start, title) in enumerate(chapters):
        minutes, seconds = divmod(start, 60)
        audio.tags[f"CHAPTER{number:03}"] = f"{int(minutes) // 60:02}:{int(minutes) % 60:02}:{seconds:06.3f}"
        audio.tags[f"CHAPTER{number:03}NAME"] = title
    audio.save()
    if front:
        body = new.with_name(new.name + ".body")
        os.replace(new, body)
        try:
            _copy(body, new, front=front)
        finally:
            body.unlink()


def _mp4(path: Path, new: Path, chapters: Chapters, length: float) -> None:
    _ffmpeg("-i", path, "-f", "ffmetadata", "-i", "pipe:0", "-map", "0:a:0", "-map_metadata", "0",
            "-map_chapters", "1" if chapters else "-1", "-c", "copy", "-movflags", "+faststart", "-f", "ipod", new,
            text=_ffmetadata(chapters, length))
    # FFmpeg drops some tags and the cover, so they come from the original.
    before, after = MP4(path), MP4(new)
    if before.tags is not None:
        if after.tags is None:
            after.add_tags()
        after.tags.clear()
        after.tags.update(before.tags)
        after.save()


def _check(new: Path, chapters: Chapters) -> None:
    written = probe(new)
    if written is None or len(written.chapters) != len(chapters) or any(
            abs(ours - theirs) > 0.1 for (ours, _), (theirs, _) in zip(chapters, written.chapters)):
        raise NotWritten("the chapters could not be read back")


def _replace(path: Path, new: Path, target: Path) -> None:
    owner = path.stat()
    os.chmod(new, owner.st_mode & 0o777)
    try:
        os.chown(new, owner.st_uid, owner.st_gid)
    except PermissionError:
        pass                                # only root may give files away
    os.replace(new, target)


def write(path: Path, chapters: Chapters, length: float) -> None:
    """Give the file exactly these chapters. An empty list takes them out."""
    kind = path.suffix.lower()
    if kind not in HOLD_CHAPTERS:
        raise NotWritten(f"{kind} files cannot hold chapters")
    if shutil.disk_usage(path.parent).free < 1.2 * path.stat().st_size + 100_000_000:
        raise NotWritten("not enough free space for a copy")
    audio = probe(path)
    # How to write depends on what a file is, and names can be wrong.
    writers = {"mp3": _mp3, "mov,mp4,m4a,3gp,3g2,mj2": _mp4, "ogg": _tagged, "flac": _tagged}
    writer = writers.get(audio.container) if audio else None
    if writer is None:
        raise NotWritten("the file cannot be read")
    new = path.with_name(COPY + kind)
    try:
        writer(path, new, chapters, length)
        _check(new, chapters)
        if _sound(new) != _sound(path):
            raise NotWritten("the sound of the copy differs")
        _replace(path, new, path)
    except MutagenError as error:
        raise NotWritten(f"the tags cannot be written: {error}") from error
    finally:
        new.unlink(missing_ok=True)


def convert(path: Path, chapters: Chapters, audio: Audio, originals: Path | None) -> Path:
    """Turn the book into an M4B with these chapters, for formats and players that need it."""
    target, new = path.with_suffix(".m4b"), path.with_name(COPY + ".m4b")
    if target.exists():
        raise NotWritten(f"{target.name} exists already")
    rate = max(32_000, min(audio.bitrate or 128_000, 64_000 * min(audio.channels, 2)))
    encode = ["-c:a", "copy"] if audio.codec == "aac" else ["-c:a", "aac", "-aac_coder", "fast", "-b:a", rate, "-ac", min(audio.channels, 2)]
    try:
        _ffmpeg("-i", path, "-f", "ffmetadata", "-i", "pipe:0", "-map", "0:a:0", "-map_metadata", "0", "-map_chapters", "1",
                *encode, "-movflags", "+faststart", "-f", "ipod", new, text=_ffmetadata(chapters, audio.length))
        _check(new, chapters)
        length = probe(new).length
        if abs(length - audio.length) > 2 + 0.001 * audio.length:
            raise NotWritten(f"the M4B is {length:.0f} seconds long instead of {audio.length:.0f}")
        picture = _picture(path)
        if picture:
            tags = MP4(new)
            tags["covr"] = [MP4Cover(picture, MP4Cover.FORMAT_PNG if picture[:4] == b"\x89PNG" else MP4Cover.FORMAT_JPEG)]
            tags.save()
        _replace(path, new, target)
    except MutagenError as error:
        raise NotWritten(f"the tags cannot be written: {error}") from error
    finally:
        new.unlink(missing_ok=True)
    if originals:
        originals.mkdir(parents=True, exist_ok=True)
        shutil.move(path, originals / path.name)
    else:
        path.unlink()
    return target


def _picture(path: Path) -> bytes | None:
    """The cover inside the file, or the one beside it."""
    result = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:v:0", "-frames:v", "1",
                             "-c", "copy", "-f", "image2pipe", "-"], capture_output=True)
    if result.returncode == 0 and result.stdout[:3] in (b"\xff\xd8\xff", b"\x89PN"):
        return result.stdout
    beside = cover(path.parent)
    return beside.read_bytes() if beside and beside.read_bytes()[:3] in (b"\xff\xd8\xff", b"\x89PN") else None
