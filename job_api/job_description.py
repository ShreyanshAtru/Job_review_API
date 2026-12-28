"""Small, same-page job-description extractor with basic SSRF protections."""

import asyncio
import ipaddress
import socket
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx


MAX_PAGE_BYTES = 1_000_000
MAX_JOB_TEXT = 24_000


class JobDescriptionError(ValueError):
    pass


class _PageTextParser(HTMLParser):
    _ignored = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignored_depth = 0
        self._title_depth = 0
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._ignored:
            self._ignored_depth += 1
        elif tag == "title":
            self._title_depth += 1
        if tag in {"br", "p", "div", "li", "h1", "h2", "h3", "tr"}:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._ignored and self._ignored_depth:
            self._ignored_depth -= 1
        elif tag == "title" and self._title_depth:
            self._title_depth -= 1
        if tag in {"p", "div", "li", "h1", "h2", "h3", "tr"}:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._title_depth:
            self.title_parts.append(data)
        if not self._ignored_depth:
            clean = " ".join(data.split())
            if clean:
                self.text_parts.append(clean)


async def extract_job_description(url: str) -> tuple[str, str]:
    """Fetch only the submitted page and return its title and readable text.

    Redirects are intentionally not followed; the destination would need its own
    public-address validation before the request could be made safely.
    """
    parsed = urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise JobDescriptionError("Enter a complete http or https job posting URL.")
    if parsed.username or parsed.password:
        raise JobDescriptionError("URLs with embedded credentials are not supported.")
    if len(url) > 2048:
        raise JobDescriptionError("The job URL is too long.")

    host = parsed.hostname.rstrip(".").casefold()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise JobDescriptionError("This URL cannot be fetched. Try pasting the job description instead.")
    await _require_public_host(host, parsed.port or (443 if parsed.scheme == "https" else 80))

    try:
        async with httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(12.0, connect=5.0),
            trust_env=False,
            headers={"User-Agent": "TalentDeskJobDescription/1.0", "Accept": "text/html,text/plain"},
        ) as client:
            async with client.stream("GET", url.strip()) as response:
                if 300 <= response.status_code < 400:
                    raise JobDescriptionError(
                        "This posting redirects to another page. Paste the job description text instead."
                    )
                response.raise_for_status()
                content_type = response.headers.get("content-type", "").casefold()
                if "text/html" not in content_type and "text/plain" not in content_type:
                    raise JobDescriptionError("This URL did not return a readable job-description page.")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_PAGE_BYTES:
                        raise JobDescriptionError("The page is too large to import. Paste the job description text instead.")
    except JobDescriptionError:
        raise
    except httpx.HTTPError as exc:
        raise JobDescriptionError("We could not read that page. Paste the job description text instead.") from exc

    text = bytes(body).decode(response.encoding or "utf-8", errors="replace")
    if "text/html" in content_type:
        parser = _PageTextParser()
        parser.feed(text)
        title = " ".join(" ".join(parser.title_parts).split())[:200]
        text = "\n".join(part for part in parser.text_parts if part.strip())
    else:
        title = ""
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())[:MAX_JOB_TEXT]
    if len(text) < 80:
        raise JobDescriptionError("We found too little job-description text on that page. Paste it here instead.")
    return title, text


async def _require_public_host(host: str, port: int) -> None:
    try:
        literal = ipaddress.ip_address(host)
        addresses = [literal]
    except ValueError:
        try:
            records = await asyncio.get_running_loop().getaddrinfo(
                host, port, type=socket.SOCK_STREAM
            )
        except OSError as exc:
            raise JobDescriptionError("We could not resolve that job URL. Check it or paste the text.") from exc
        addresses = [ipaddress.ip_address(record[4][0]) for record in records]

    if not addresses or any(not address.is_global for address in addresses):
        raise JobDescriptionError("This URL cannot be fetched. Try pasting the job description instead.")
