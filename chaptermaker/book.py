"""What is in a folder, and which book it is."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

AUDIO = {".mp3", ".m4b", ".m4a", ".flac", ".ogg", ".opus", ".wav", ".aac", ".wma"}
COVERS = ("cover.jpg", "cover.jpeg", "cover.png", "folder.jpg", "folder.png")
DISC = re.compile(r"(cd|dis[ck])\s*\d{1,3}", re.I)
LANGUAGES = {"english": ("en", "eng"), "german": ("de", "deu", "ger"), "french": ("fr", "fra", "fre"),
             "italian": ("it", "ita"), "spanish": ("es", "spa"), "japanese": ("ja", "jpn")}


@dataclass
class Audio:
    """What FFmpeg says about a file."""
    length: float = 0.0
    codec: str = ""
    bitrate: int = 0
    channels: int = 1
    tracks: int = 1
    container: str = ""     # what the file really is, whatever its name says
    tags: dict[str, str] = field(default_factory=dict)
    chapters: list[tuple[float, str]] = field(default_factory=list)


@dataclass
class Book:
    title: str
    authors: list[str] = field(default_factory=list)
    asin: str | None = None
    language: str = "english"


def inside(path: Path, library: Path) -> bool:
    """Check the path as supplied, including links in parent folders."""
    if not path.is_relative_to(library):
        return False
    relative = path.relative_to(library)
    return ".." not in relative.parts and Path(os.path.realpath(path)) == library.resolve() / relative


def media_input(path: Path) -> list[str]:
    """Give FFmpeg one local recording. A playlist can name other files or URLs."""
    formats = "aac,ac3,aiff,asf,eac3,flac,matroska,mov,mp3,ogg,w64,wav"
    return ["-protocol_whitelist", "file", "-format_whitelist", formats, "-i", str(path.absolute())]


def probe(path: Path) -> Audio | None:
    """Length, format, tags and chapters of a file, or None when FFmpeg cannot read it."""
    if path.is_symlink() or not path.is_file():
        return None
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
         "stream=codec_name,channels,bit_rate:format=duration,format_name,bit_rate:format_tags:chapter=start_time:chapter_tags=title",
         "-of", "json", *media_input(path)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
    if result.returncode:
        return None
    try:
        data = json.loads(result.stdout)
        stream = data["streams"][0]
        length = float(data["format"]["duration"])
    except (ValueError, KeyError, IndexError):
        return None
    return Audio(
        length=length, tracks=len(data["streams"]),
        container=data["format"].get("format_name", ""),
        codec=stream.get("codec_name", ""),
        bitrate=int(stream.get("bit_rate") or data["format"].get("bit_rate") or 0),
        channels=int(stream.get("channels") or 1),
        tags={key.lower(): str(value) for key, value in (data["format"].get("tags") or {}).items()},
        chapters=[(float(chapter["start_time"]), (chapter.get("tags") or {}).get("title", ""))
                  for chapter in data.get("chapters", [])])


def books(library: Path) -> dict[str, os.stat_result]:
    """Every audio file that is a whole book: alone in its folder, or directly in the library."""
    holding: dict[Path, list[Path]] = {}
    for name, folders, files in os.walk(library):
        folder = Path(name)
        if ".ignore" in files:
            folders.clear()
            continue
        folders[:] = [item for item in folders if not item.startswith(".")]
        audio = [folder / item for item in files if not item.startswith(".") and Path(item).suffix.lower() in AUDIO]
        if audio:
            holding[folder] = audio
    # Media servers read a folder and everything below it as one book.
    above = {parent for folder in holding for parent in folder.parents}
    result = {}
    for folder, audio in holding.items():
        whole = len(audio) == 1 and not DISC.fullmatch(folder.name) and folder not in above and not any(
            parent in holding for parent in folder.parents if parent != library)
        for path in audio if folder == library or whole else []:
            try:
                details = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(details.st_mode):
                result[str(path.relative_to(library))] = details
    return result


def _sidecar(path: Path, limit: int = 4 << 20) -> bytes:
    """Ignore links, pipes and oversized files supplied beside a book."""
    try:
        with open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
            if stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                data = file.read(limit + 1)
                if len(data) <= limit:
                    return data
    except OSError:
        pass
    return b""


def cover(folder: Path) -> bytes | None:
    for name in COVERS:
        picture = _sidecar(folder / name, 32 << 20)
        if picture[:3] in (b"\xff\xd8\xff", b"\x89PN"):
            return picture
    return None


def _from_audiobookshelf(folder: Path) -> Book | None:
    """Audiobookshelf writes metadata.json into every book folder."""
    try:
        data = json.loads(_sidecar(folder / "metadata.json"))
    except (RecursionError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("title"):
        return None
    return Book(str(data["title"]), [str(name) for name in data.get("authors") or []],
                _asin(data.get("asin")), _language(data.get("language")))


def _from_opf(folder: Path) -> Book | None:
    """Calibre, Readarr and others write an .opf file."""
    space = "{http://purl.org/dc/elements/1.1/}"
    for path in sorted(folder.glob("*.opf")):
        try:
            root = ET.fromstring(_sidecar(path).decode("utf-8"))
        except (ET.ParseError, UnicodeDecodeError):
            continue
        title = root.findtext(f".//{space}title")
        if title:
            codes = [_asin(item.text) for item in root.iter(f"{space}identifier")]
            return Book(title, [item.text for item in root.iter(f"{space}creator") if item.text],
                        next((code for code in codes if code), None), _language(root.findtext(f".//{space}language")))
    return None


def _from_tags(tags: dict[str, str]) -> Book | None:
    title = tags.get("album") or tags.get("title")
    author = tags.get("album_artist") or tags.get("artist") or tags.get("composer")
    if not title or not author:
        return None
    return Book(title, [author], _asin(tags.get("asin") or tags.get("audible_asin")))


def _from_path(path: Path, library: Path) -> Book:
    """Names such as "Author/Series/Vol. 2 - 2011 - Title (Fantasy)", "Author - Title" or just "Title"."""
    place = path.relative_to(library)
    name = place.parent.name or place.stem
    name = re.sub(r"\s*[(\[{][^)\]}]*[)\]}]", "", name).strip() or name
    parts = [part.strip() for part in re.split(r"\s+-\s+", name) if part.strip()]
    parts = [part for part in parts if not re.fullmatch(r"(19|20)\d\d|(book|vol|volume)\.?\s*\d+", part, re.I)] or [name]
    if len(place.parts) > 2:
        return Book(parts[-1], [place.parts[0]])
    return Book(parts[-1], parts[:-1][:1])


def _language(value) -> str:
    """"English", "eng" and "en-US" are all "english"."""
    code = re.split(r"[^a-z]", str(value or "en").strip().lower())[0]
    return next((name for name, codes in LANGUAGES.items() if code in codes), code)


def _asin(value) -> str | None:
    value = str(value or "").strip().upper()
    return value if re.fullmatch(r"B0[0-9A-Z]{8}|\d{9}[\dX]", value) else None


def identify(path: Path, library: Path, tags: dict[str, str]) -> Book:
    """The best description of a book: the media server's, then the file's own tags, then its name."""
    in_folder = path.parent != library
    return (in_folder and (_from_audiobookshelf(path.parent) or _from_opf(path.parent))
            or _from_tags(tags) or _from_path(path, library))
