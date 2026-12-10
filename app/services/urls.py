from urllib.parse import urlsplit


def external_url(value, *, allow_whitespace=False):
    """Return an absolute HTTP(S) URL, or an empty string."""
    url = str(value).strip() if value is not None else ""
    if not allow_whitespace and any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        return ""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    return url if parsed.scheme in {"http", "https"} and parsed.netloc else ""
