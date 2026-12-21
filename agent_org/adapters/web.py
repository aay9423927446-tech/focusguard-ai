"""Public web search/fetch with size, timeout, redirect, and SSRF checks."""

import json
import os
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from ipaddress import ip_address

from ..secrets import redact_secrets


class WebAccessError(RuntimeError):
    pass


def validate_public_url(url: str, resolver=socket.getaddrinfo) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise WebAccessError("Only absolute HTTP(S) URLs are allowed")
    if parsed.username or parsed.password:
        raise WebAccessError("URLs with embedded credentials are denied")
    query_values = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    if redact_secrets(url) != url or any(re.search(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", value) for _, value in query_values):
        raise WebAccessError("URLs containing credentials or personal email addresses are denied")
    host = parsed.hostname.rstrip(".").casefold()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise WebAccessError("Local and internal hosts are denied")
    try:
        addresses = {ip_address(result[4][0]) for result in resolver(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise WebAccessError("Could not resolve public host") from exc
    if not addresses or any(not address.is_global for address in addresses):
        raise WebAccessError("Private, local, and non-public network addresses are denied")
    return urllib.parse.urlunparse(parsed._replace(fragment=""))


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, resolver=socket.getaddrinfo):
        super().__init__()
        self.resolver = resolver

    def redirect_request(self, request, response, code, message, headers, new_url):
        safe_url = validate_public_url(new_url, self.resolver)
        return super().redirect_request(request, response, code, message, headers, safe_url)


def secure_opener(resolver=socket.getaddrinfo):
    paths = ssl.get_default_verify_paths()
    cafile = paths.cafile if paths.cafile and os.path.isfile(paths.cafile) else None
    if not cafile:
        for candidate in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"):
            if os.path.isfile(candidate):
                cafile = candidate
                break
    context = ssl.create_default_context(cafile=cafile)
    return urllib.request.build_opener(SafeRedirectHandler(resolver), urllib.request.HTTPSHandler(context=context))


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag.casefold() in {"script", "style", "noscript", "svg"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag.casefold() in {"script", "style", "noscript", "svg"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


class WebFetcher:
    def __init__(self, timeout=12, max_bytes=200_000, opener=None, resolver=socket.getaddrinfo):
        self.timeout = float(timeout)
        self.max_bytes = int(max_bytes)
        self.resolver = resolver
        self.opener = opener or secure_opener(resolver)

    def fetch(self, url: str) -> dict:
        safe_url = validate_public_url(url, self.resolver)
        request = urllib.request.Request(safe_url, headers={"User-Agent": "ProjectResearchAgent/1.0", "Accept": "text/html,text/plain,application/json"})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                content_type = response.headers.get("Content-Type", "")
                body = response.read(self.max_bytes + 1)
                final_url = validate_public_url(response.geturl(), self.resolver)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise WebAccessError(f"Web fetch failed: {type(exc).__name__}") from exc
        if len(body) > self.max_bytes:
            body = body[:self.max_bytes]
            truncated = True
        else:
            truncated = False
        text = body.decode("utf-8", errors="replace")
        if "html" in content_type.casefold() or "<html" in text[:1000].casefold():
            parser = _VisibleText()
            parser.feed(text)
            text = "\n".join(parser.parts)
        text = redact_secrets(text)
        return {"url": final_url, "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "content_type": content_type[:120], "text": text, "truncated": truncated}


class BraveSearch:
    ENDPOINT = "https://api.search.brave.com/res/v1/web/search"

    def __init__(self, api_key: str, timeout=12, max_results=5, opener=None):
        if not api_key:
            raise ValueError("Brave Search API key is required")
        self.api_key = api_key
        self.timeout = float(timeout)
        self.max_results = max(1, min(int(max_results), 10))
        self.opener = opener or secure_opener()

    def search(self, query: str) -> dict:
        query = query.strip()
        if not query or len(query) > 500:
            raise ValueError("Search query must contain 1 to 500 characters")
        if redact_secrets(query) != query or re.search(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", query):
            raise ValueError("Search queries must not contain credentials or personal email addresses")
        url = self.ENDPOINT + "?" + urllib.parse.urlencode({"q": query, "count": self.max_results})
        request = urllib.request.Request(url, headers={"Accept": "application/json", "X-Subscription-Token": self.api_key})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                payload = json.loads(response.read(1_000_001).decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise WebAccessError(f"Search provider returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise WebAccessError(f"Web search failed: {type(exc).__name__}") from exc
        results = payload.get("web", {}).get("results", [])[:self.max_results]
        return {"query": query, "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "results": [{"title": redact_secrets(item.get("title", "")[:300]), "url": item.get("url", ""),
                             "snippet": redact_secrets(item.get("description", "")[:1000])} for item in results]}
