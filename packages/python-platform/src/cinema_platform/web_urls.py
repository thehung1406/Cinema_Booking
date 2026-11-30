"""URL policy for links, images, and trailer embeds shown by the web app."""

import re
from urllib.parse import parse_qs

from pydantic import AnyHttpUrl


_UNSAFE_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f\\]")
_HTTPS_AUTHORITY = re.compile(r"^https://([^/?#]+)", re.IGNORECASE | re.ASCII)
_YOUTUBE_ID = r"[A-Za-z0-9_-]{11}"
_YOUTUBE_HOSTS = {"www.youtube.com", "www.youtube-nocookie.com"}


def _clean_url(value: str) -> str:
    if not isinstance(value, str) or _UNSAFE_CHARACTERS.search(value):
        raise ValueError("URL chứa ký tự không hợp lệ")
    return value.strip(" ")


def _https_url(value: str) -> AnyHttpUrl:
    authority = _HTTPS_AUTHORITY.match(value)
    if not authority or "@" in authority[1]:
        raise ValueError("URL phải dùng HTTPS và không chứa thông tin đăng nhập")
    return AnyHttpUrl(value)


def validate_web_url(value: str) -> str:
    value = _clean_url(value)
    if not value.startswith("/") or value.startswith("//"):
        _https_url(value)
    return value


def validate_trailer_url(value: str) -> str:
    value = _clean_url(value)
    url = _https_url(value)
    if url.port == 443:
        if url.host in _YOUTUBE_HOSTS and re.fullmatch(rf"/embed/{_YOUTUBE_ID}", url.path or ""):
            return str(url)
        if url.host == "www.youtube.com" and url.path == "/watch":
            ids = parse_qs(url.query or "", keep_blank_values=True).get("v", [])
            if len(ids) == 1 and re.fullmatch(_YOUTUBE_ID, ids[0]):
                return f"https://www.youtube.com/embed/{ids[0]}"
        if url.host == "player.vimeo.com" and re.fullmatch(r"/video/[0-9]+", url.path or ""):
            return str(url)
    raise ValueError("Trailer phải là URL video YouTube hoặc URL nhúng Vimeo hợp lệ")
