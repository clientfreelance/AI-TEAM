"""SSRF-safe page fetching that honours robots.txt. Returned text is untrusted data."""
import html
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from .integrations import base

AGENT = "DionaResearchBot/1.0"


def check_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.port not in (None, 80, 443):
        raise ValueError("only public http(s) URLs are allowed")
    for info in socket.getaddrinfo(parsed.hostname, None):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError("refusing to fetch a private or internal address")
    return url


def _get(url: str):
    with base.client() as c:
        for _ in range(4):
            check_url(url)
            with c.stream("GET", url, headers={"User-Agent": AGENT}) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers["location"])
                    continue
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > 1_000_000:
                        break
                return r.status_code, body.decode(r.encoding or "utf-8", errors="replace")
    raise ValueError("too many redirects")


def fetch_text(url: str) -> str:
    parsed = urlparse(check_url(url))
    status, robots = _get(f"{parsed.scheme}://{parsed.netloc}/robots.txt")
    if status == 200:
        parser = RobotFileParser()
        parser.parse(robots.splitlines())
        if not parser.can_fetch(AGENT, url):
            raise ValueError("the site's robots.txt does not allow fetching this page")
    status, page = _get(url)
    if status >= 400:
        raise ValueError(f"page returned {status}")
    mails = sorted(set(re.findall(r"mailto:([^\"'?>\s]+)", page)))[:5]
    page = re.sub(r"(?is)<(script|style|svg|noscript)[^>]*>.*?</\1>", " ", page)
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page))).strip()[:8000]
    return text + (f"\nPublic mail links: {', '.join(mails)}" if mails else "")
