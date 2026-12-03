"""Helpers of the LTI application."""

from urllib.parse import urlsplit


def url_origin(url):
    """Return the ``scheme://host[:port]`` origin of an http(s) URL, or None."""
    parts = urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}"
