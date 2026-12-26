"""Put chapters into an audio file. Only explicit M4B conversion may re-encode the sound.

Every change is made to a copy beside the book. The copy takes the place of the book
only after its sound has been compared with the original and its chapters read back.
"""

from __future__ import annotations

import errno
import io
import os
import re
import shutil
import stat
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from mutagen import File, MutagenError
from mutagen.id3 import ID3, ID3NoHeaderError
from mutagen.mp4 import MP4, MP4Cover

from chaptermaker.book import Audio, cover, media_input, probe

MP4_FILES = {".m4b", ".m4a"}
TAGGED = {".opus", ".ogg", ".flac"}         # chapters are ordinary tags here
HOLD_CHAPTERS = {".mp3"} | MP4_FILES | TAGGED
COPY = ".chaptermaker-"                     # hidden, so that media servers ignore it

Chapters = list[tuple[float, str]]


class NotWritten(Exception):
    """The requested change could not be completed."""


def _ffmpeg(path: Path, *arguments, text: str | None = None) -> str:
    result = subprocess.run(["ffmpeg", "-v", "error", "-xerror", *media_input(path), *map(str, arguments)],
                            input=text or "", capture_output=True, text=True, errors="replace")
    if result.returncode:
        raise NotWritten((result.stderr.strip() or "FFmpeg failed").splitlines()[-1])
    return result.stdout


def _sound(path: Path) -> str:
    """A checksum of the audio, without tags and covers."""
    return _ffmpeg(path, "-map", "0:a:0", "-c", "copy", "-f", "md5", "-")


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
    _copy(path, new, sound, b"ID3" + bytes([version, 0, 0]) + _syncsafe(len(body)) + body)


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
        body = new.rename(new.with_suffix(".body"))
        _copy(body, new, front=front)


def _m4b(path: Path, new: Path, chapters: Chapters, length: float, *encode) -> None:
    _ffmpeg(path, "-f", "ffmetadata", "-i", "pipe:0", "-map", "0:a:0", "-map_metadata", "0",
            "-map_chapters", "1" if chapters else "-1", *encode, "-movflags", "+faststart", "-f", "ipod", new,
            text=_ffmetadata(chapters, length))


def _mp4(path: Path, new: Path, chapters: Chapters, length: float) -> None:
    _m4b(path, new, chapters, length, "-c", "copy")
    # FFmpeg drops some tags and the cover, so they come from the original.
    before, after = MP4(path), MP4(new)
    if before.tags is not None:
        if after.tags is None:
            after.add_tags()
        after.tags.clear()
        after.tags.update(before.tags)
        after.save()


def _check(new: Path, chapters: Chapters) -> Audio:
    written = probe(new)
    if written is None or len(written.chapters) != len(chapters) or any(
            abs(ours - theirs) > 0.1 for (ours, _), (theirs, _) in zip(chapters, written.chapters)):
        raise NotWritten("the chapters could not be read back")
    return written


def _sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _mkdir(folder: Path) -> None:
    if not folder.is_dir():
        _mkdir(folder.parent)
        folder.mkdir(exist_ok=True)
        _sync(folder.parent)


def _name(new: Path, target: Path) -> None:
    """Give a finished file its name, unless that name is taken."""
    try:
        os.link(new, target)
    except OSError as error:
        if error.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS):
            raise
        # Some network shares and USB disks know no hard links. Take the name first.
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        os.replace(new, target)


def _keep(path: Path, backup: Path) -> None:
    """Publish the original without overwriting another book, even across filesystems."""
    _mkdir(backup.parent)
    try:
        os.link(path, backup)
    except OSError as error:
        if error.errno not in (errno.EXDEV, errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS):
            raise
        with TemporaryDirectory(dir=backup.parent, prefix=COPY) as folder:
            copy = Path(folder) / path.name
            shutil.copy2(path, copy)
            _sync(copy)
            _name(copy, backup)
    _sync(backup.parent)


@contextmanager
def _staged(path: Path, target: Path, audio: Audio, originals: Path | None = None):
    """Only publish a complete, checked copy. Keep the source until a conversion is durable."""
    if audio.tracks != 1:
        raise NotWritten("the book must have one audio track")
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise NotWritten("the book is not a regular file")
    backup = originals / path.name if originals else None
    for name in (target if target != path else None, backup):
        if name and os.path.lexists(name):
            raise NotWritten(f"{name.name} exists already")

    def unchanged():
        now = path.lstat()
        if not os.path.samestat(before, now) or (now.st_size, now.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise NotWritten("the book changed while the copy was being made")

    with TemporaryDirectory(dir=path.parent, prefix=COPY) as folder:
        new = Path(folder) / ("book" + target.suffix.lower())
        try:
            yield new
        except MutagenError as error:
            raise NotWritten(f"the tags cannot be written: {error}") from error
        os.chmod(new, before.st_mode & 0o777)
        try:
            os.chown(new, before.st_uid, before.st_gid)
        except PermissionError:
            pass                            # only root may give files away
        _sync(new)
        unchanged()
        if target == path:
            os.replace(new, path)
        else:
            _name(new, target)              # fails if another file arrived during conversion
            _sync(target.parent)
            if backup:
                _keep(path, backup)
            unchanged()
            path.unlink()
        _sync(path.parent)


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
    with _staged(path, path, audio) as new:
        writer(path, new, chapters, length)
        _check(new, chapters)
        if _sound(new) != _sound(path):
            raise NotWritten("the sound of the copy differs")


def convert(path: Path, chapters: Chapters, audio: Audio, originals: Path | None) -> Path:
    """Turn the book into an M4B with these chapters, for formats and players that need it."""
    target = path.with_suffix(".m4b")
    rate = max(32_000, min(audio.bitrate or 128_000, 64_000 * min(audio.channels, 2)))
    encode = ["-c:a", "copy"] if audio.codec == "aac" else ["-c:a", "aac", "-aac_coder", "fast", "-b:a", rate, "-ac", min(audio.channels, 2)]
    with _staged(path, target, audio, originals) as new:
        _m4b(path, new, chapters, audio.length, *encode)
        picture = _picture(path)
        if picture:
            tags = MP4(new)
            tags["covr"] = [MP4Cover(picture, MP4Cover.FORMAT_PNG if picture[:4] == b"\x89PNG" else MP4Cover.FORMAT_JPEG)]
            tags.save()
        length = _check(new, chapters).length
        if abs(length - audio.length) > 2 + 0.001 * audio.length:
            raise NotWritten(f"the M4B is {length:.0f} seconds long instead of {audio.length:.0f}")
    return target


def _picture(path: Path) -> bytes | None:
    """The cover inside the file, or the one beside it."""
    result = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", *media_input(path), "-map", "0:v:0", "-frames:v", "1",
                             "-c", "copy", "-f", "image2pipe", "-"], capture_output=True)
    if result.returncode == 0 and result.stdout[:3] in (b"\xff\xd8\xff", b"\x89PN"):
        return result.stdout
    return cover(path.parent)
