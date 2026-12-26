"""Parse media codec strings and resolution labels from URLs or metadata."""

from __future__ import annotations

import dataclasses
import re
from fractions import Fraction
from typing import Any

VIDEO_CODECS = (
    "av1",
    "avc1",
    "avc2",
    "avc3",
    "avc4",
    "dvh1",
    "dvhe",
    "h263",
    "h264",
    "hevc",
    "hevc1",
    "hevc2",
    "hev1",
    "hev2",
    "hvc1",
    "hvc2",
    "mp4v",
    "theora",
    "vp8",
    "vp9",
    "vp10",
)
AUDIO_CODECS = (
    "aac",
    "ac-3",
    "ac-4",
    "dtsc",
    "dtse",
    "dtsh",
    "dtsl",
    "eac3",
    "ec-3",
    "flac",
    "mp3",
    "mp4a",
    "opus",
    "vorbis",
)
SUBTITLE_CODECS = ("stpp", "wvtt")


@dataclasses.dataclass(slots=True, frozen=True)
class Codecs:
    video: str | None = None
    audio: str | None = None
    subs: str | None = None
    hdr: str | None = None

    @staticmethod
    def split(codecs: str):
        for codec in map(str.strip, codecs.strip().strip(",").split(",")):
            if codec:
                yield re.sub(r"^([^.]+)", lambda match: match.group(1).lower(), codec)

    @staticmethod
    def normalize(codec: str) -> str:
        return re.sub(r"0+(?=\d)", "", codec)

    @staticmethod
    def pretty_name(codec: str) -> str:
        name = Codecs.normalize(codec).partition(".")[0]
        for prefix in ("hevc1", "hev1", "hvc1", "hevc", "hev", "hvc"):
            if name.startswith(prefix):
                return name.replace(prefix, "hevc")
        return name

    @staticmethod
    def _parse_hdr(parts: list[str]) -> str | None:
        if (len(parts) >= 4 and parts[0] == "av1" and parts[3] == "10") or (
            len(parts) >= 2 and parts[0] == "vp9" and parts[1] == "2"
        ):
            return "HDR10"
        if parts and parts[0] in {"dvh1", "dvhe"}:
            return "DV"
        return None

    @staticmethod
    def parse(codecs: str) -> Codecs:
        codecs = codecs.strip()
        if not codecs:
            return Codecs()
        video = audio = subs = hdr = None
        codec_tuple = tuple(Codecs.split(codecs))
        for codec in codec_tuple:
            parts = Codecs.normalize(codec).split(".")
            name = parts[0]
            if name in AUDIO_CODECS:
                audio = audio or codec
            elif name in VIDEO_CODECS:
                if not video:
                    video = codec
                    hdr = Codecs._parse_hdr(parts)
            elif name in SUBTITLE_CODECS:
                subs = subs or codec
        if video or audio or subs:
            return Codecs(video, audio, subs, hdr)
        if len(codec_tuple) == 2:
            return Codecs(*codec_tuple)
        return Codecs()


@dataclasses.dataclass(slots=True, frozen=True)
class Resolution:
    width: int
    height: int

    @property
    def name(self) -> str:
        if 7600 < self.width < 8200:
            return "8K"
        if 3800 < self.width < 4100:
            return "4K"
        return f"{self.height}p"

    @property
    def aspect_ratio(self) -> Fraction:
        return Fraction(self.width, self.height)

    @staticmethod
    def from_height(height: int) -> Resolution:
        return Resolution(round(height * 16 / 9), height)

    @classmethod
    def parse(cls, value: Any) -> Resolution:
        if value is None:
            raise ValueError("Unable to parse resolution from None")
        if isinstance(value, int):
            return cls.from_height(value)
        text = str(value)
        if text.rstrip("pPiI").isdecimal():
            return cls.from_height(int(text.rstrip("pPiI")))
        match = re.search(r"(?P<width>\d+)[xX,](?P<height>\d+)", text)
        if match:
            return cls(int(match.group("width")), int(match.group("height")))
        match = re.search(r"(?<![a-zA-Z0-9])(\d+)[pPiI](?![a-zA-Z0-9])", text)
        if match:
            return cls.from_height(int(match.group(1)))
        match = re.search(r"\b([248])[kK]\b", text)
        if match:
            heights = {"2": 1440, "4": 2160, "8": 4320}
            return cls.from_height(heights[match.group(1)])
        raise ValueError(f"Unable to parse resolution from {value}")


def guess_extension(content_type: str | None) -> str:
    """Return a file extension for a MIME type without the leading dot."""
    import mimetypes

    if not content_type:
        return ""
    mime = content_type.partition(";")[0].strip().lower()
    mime = {"image/jpg": "image/jpeg"}.get(mime, mime)
    extension = mimetypes.guess_extension(mime)
    return extension.lstrip(".") if extension else ""
