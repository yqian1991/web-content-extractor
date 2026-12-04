from __future__ import annotations

import hmac
import html as html_lib
import ipaddress
import os
import socket
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

import html2text
import requests
import trafilatura
from bs4 import BeautifulSoup
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from inscriptis import get_text
from selectolax.lexbor import LexborHTMLParser
from pydantic import BaseModel, ConfigDict, Field, model_validator


APP_VERSION = "1.0.0"
FETCH_TIMEOUT = float(os.getenv("FETCH_TIMEOUT_SECONDS", "20"))
MAX_HTML_BYTES = int(os.getenv("MAX_HTML_BYTES", str(2 * 1024 * 1024)))
MAX_FETCH_BYTES = int(os.getenv("MAX_FETCH_BYTES", str(5 * 1024 * 1024)))
MAX_REQUEST_BYTES = int(os.getenv("MAX_REQUEST_BYTES", str(3 * 1024 * 1024)))
MAX_REDIRECTS = int(os.getenv("MAX_REDIRECTS", "5"))
MAX_URL_LENGTH = 4096
USER_AGENT = "WebContentExtractor/1.0 (+https://github.com/yqian1991/web-content-extractor)"


app = FastAPI(
    title="Web Content Extractor",
    description="Extract page text using Inscriptis, html2text, Trafilatura, and Selectolax.",
    version=APP_VERSION,
)


class ExtractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    html: str | None = Field(default=None, description="Raw HTML source.")
    url: str | None = Field(default=None, max_length=MAX_URL_LENGTH, description="HTTP(S) page URL to fetch.")

    @model_validator(mode="after")
    def exactly_one_source(self) -> "ExtractRequest":
        has_html = self.html is not None
        has_url = self.url is not None
        if has_html == has_url:
            raise ValueError("Provide exactly one of 'html' or 'url'.")
        return self


def require_api_token(authorization: str | None = Header(default=None)) -> None:
    expected = os.getenv("API_TOKEN", "")
    if len(expected) < 32:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API_TOKEN is not configured. Set a random secret of at least 32 characters.",
        )

    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid Bearer token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )


@app.middleware("http")
async def limit_request_size(request: Request, call_next: Any):
    # Check Content-Length without consuming the ASGI request stream. Reading and
    # replaying request.stream() here can cause FastAPI to see an empty body and
    # return 422 "Field required" for otherwise valid JSON requests.
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_REQUEST_BYTES:
                return _json_error(413, "Request body is too large.")
        except ValueError:
            return _json_error(400, "Invalid Content-Length header.")

    return await call_next(request)

def _json_error(code: int, message: str):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=code, content={"detail": message})


def _validate_public_http_url(raw_url: str) -> str:
    if len(raw_url) > MAX_URL_LENGTH:
        raise HTTPException(status_code=400, detail="URL is too long.")

    try:
        parsed = urlsplit(raw_url.strip())
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid URL.")

    if scheme not in {"http", "https"} or not hostname:
        raise HTTPException(status_code=400, detail="Only absolute HTTP and HTTPS URLs are allowed.")
    if parsed.username is not None or parsed.password is not None:
        raise HTTPException(status_code=400, detail="URLs containing credentials are not allowed.")
    if port is not None and port not in ({80} if scheme == "http" else {443}):
        raise HTTPException(status_code=400, detail="Only standard HTTP/HTTPS ports are allowed.")

    hostname = hostname.rstrip(".").encode("idna").decode("ascii")
    if hostname.lower() == "localhost" or hostname.lower().endswith(".localhost"):
        raise HTTPException(status_code=400, detail="Local network destinations are not allowed.")

    try:
        literal_ip = ipaddress.ip_address(hostname.strip("[]"))
        addresses = [literal_ip]
    except ValueError:
        try:
            answers = socket.getaddrinfo(hostname, port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
            addresses = list({ipaddress.ip_address(item[4][0]) for item in answers})
        except socket.gaierror:
            raise HTTPException(status_code=400, detail="The URL hostname could not be resolved.")

    if not addresses or any(not address.is_global for address in addresses):
        raise HTTPException(status_code=400, detail="The URL resolves to a non-public network destination.")

    # Drop fragments and normalize the hostname while preserving the requested path/query.
    host_for_url = f"[{hostname}]" if ":" in hostname else hostname
    netloc = host_for_url
    if port is not None:
        netloc = f"{host_for_url}:{port}"
    return parsed._replace(scheme=scheme, netloc=netloc, fragment="").geturl()


def fetch_html(start_url: str) -> tuple[str, str]:
    current_url = _validate_public_http_url(start_url)
    session = requests.Session()
    session.trust_env = False
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
    }

    try:
        for redirect_count in range(MAX_REDIRECTS + 1):
            # Validate each redirect target before making the next request.
            current_url = _validate_public_http_url(current_url)
            try:
                response = session.get(
                    current_url,
                    headers=headers,
                    timeout=(5, FETCH_TIMEOUT),
                    allow_redirects=False,
                    stream=True,
                )
            except requests.RequestException as exc:
                raise HTTPException(status_code=502, detail=f"Unable to fetch URL: {exc.__class__.__name__}.")

            if response.is_redirect or response.is_permanent_redirect:
                location = response.headers.get("Location")
                response.close()
                if not location:
                    raise HTTPException(status_code=502, detail="The remote server returned an invalid redirect.")
                if redirect_count >= MAX_REDIRECTS:
                    raise HTTPException(status_code=502, detail="The page exceeded the redirect limit.")
                current_url = urljoin(current_url, location)
                continue

            if response.status_code >= 400:
                code = response.status_code
                response.close()
                raise HTTPException(status_code=502, detail=f"The remote server returned HTTP {code}.")

            content_type = response.headers.get("Content-Type", "").lower()
            if content_type and not any(kind in content_type for kind in ("text/html", "application/xhtml+xml", "text/plain")):
                response.close()
                raise HTTPException(status_code=415, detail="The URL did not return an HTML or text response.")

            declared_length = response.headers.get("Content-Length")
            if declared_length:
                try:
                    if int(declared_length) > MAX_FETCH_BYTES:
                        response.close()
                        raise HTTPException(status_code=413, detail="The fetched page is too large.")
                except ValueError:
                    pass

            chunks: list[bytes] = []
            total = 0
            try:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_FETCH_BYTES:
                        raise HTTPException(status_code=413, detail="The fetched page is too large.")
                    chunks.append(chunk)
                encoding = response.encoding or "utf-8"
                body = b"".join(chunks).decode(encoding, errors="replace")
                final_url = response.url
            except requests.RequestException:
                raise HTTPException(status_code=502, detail="The remote response could not be read.")
            finally:
                response.close()

            return body, final_url

        raise HTTPException(status_code=502, detail="Unable to fetch the page.")
    finally:
        session.close()


def extract_content(source_html: str) -> dict[str, Any]:
    durations_ms: dict[str, float] = {}

    def measure(name: str, operation: Any) -> Any:
        started = time.perf_counter()
        value = operation()
        durations_ms[name] = round((time.perf_counter() - started) * 1000, 3)
        return value

    try:
        soup = BeautifulSoup(source_html, "html.parser")
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        title = html_lib.unescape(title)

        inscriptis_text = measure("inscriptis", lambda: get_text(source_html) or "")

        def extract_html2text() -> str:
            converter = html2text.HTML2Text()
            converter.body_width = 0
            converter.ignore_images = False
            converter.ignore_links = False
            return converter.handle(source_html).strip()

        html2text_text = measure("html2text", extract_html2text)

        def extract_selectolax() -> str:
            parser = LexborHTMLParser(source_html)
            for node in parser.css("script, style, noscript, template"):
                node.decompose()
            root = parser.body or parser.root
            return root.text(strip=True) if root else ""

        selectolax_text = measure("selectolax", extract_selectolax)

        trafilatura_text = measure(
            "trafilatura",
            lambda: trafilatura.extract(
                source_html,
                include_comments=False,
                include_tables=True,
                favor_precision=False,
                output_format="txt",
            ) or "",
        )

        return {
            "title": title,
            "results": {
                "inscriptis": inscriptis_text.strip(),
                "html2text": html2text_text,
                "trafilatura": trafilatura_text.strip(),
                "selectolax": selectolax_text.strip(),
            },
            "durations_ms": durations_ms,
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Content extraction failed: {exc.__class__.__name__}.")


@app.get("/")
def root():
    return {
        "service": "web-content-extractor",
        "version": APP_VERSION,
        "docs": "/docs",
        "health": "/health",
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "web-content-extractor",
        "version": APP_VERSION,
        "auth_configured": len(os.getenv("API_TOKEN", "")) >= 32,
    }


@app.post("/v1/html2text", dependencies=[Depends(require_api_token)])
def html_to_text(payload: ExtractRequest):
    if payload.html is not None:
        source_html = payload.html
        source = "html"
        final_url = None
        if len(source_html.encode("utf-8")) > MAX_HTML_BYTES:
            raise HTTPException(status_code=413, detail="Supplied HTML is too large.")
    else:
        source_html, final_url = fetch_html(payload.url or "")
        source = "url"

    extracted = extract_content(source_html)
    return {
        "source": source,
        "url": final_url,
        "title": extracted["title"],
        "results": extracted["results"],
        "durations_ms": extracted["durations_ms"],
    }
