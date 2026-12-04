# Web Content Extractor

A standalone FastAPI service that fetches web pages (when given a URL) and extracts readable text with three independent libraries:

- **Inscriptis** — converts HTML to text while preserving useful document structure.
- **html2text** — converts HTML to Markdown-like plain text.
- **Trafilatura** — extracts the main article/content text and removes much of the page chrome.
- **Selectolax (Lexbor)** — parses HTML with a fast HTML5 parser and extracts DOM text after removing script, style, noscript, and template elements.

## API

### Health check

`GET /health` — public, does not require authentication.

### Extract content

`POST /v1/html2text` — requires:

```http
Authorization: Bearer YOUR_API_TOKEN
Content-Type: application/json
```

Provide exactly one of `html` or `url`.

**From HTML:**

```json
{
  "html": "<html><head><title>Example</title></head><body><h1>Hello</h1><p>World</p></body></html>"
}
```

**From a URL:**

```json
{
  "url": "https://example.com/article"
}
```

The response includes the source, final URL (when fetched), page title, and all three extraction results:

```json
{
  "source": "url",
  "url": "https://example.com/article",
  "title": "Example article",
  "results": {
    "inscriptis": "...",
    "html2text": "...",
    "trafilatura": "...",
    "selectolax": "..."
  }
}
```

An extractor may return an empty string when it cannot find suitable content.

## Deploy to Railway

1. Create a new Railway project/service from this repository.
2. Railway will detect the root `Dockerfile` and build the container.
3. Add the required environment variable:
   - `API_TOKEN`: a long, random secret (at least 32 characters).
4. Deploy and generate a public domain in Railway's service settings.
5. Check `https://YOUR-DOMAIN/health`.
6. Open `https://YOUR-DOMAIN/docs` to try the API interactively. The extraction endpoint still requires the bearer token.

Do not commit `API_TOKEN` or put it in browser-side JavaScript. Call this service from a trusted server/backend.

## Configuration

| Variable | Default | Description |
|---|---:|---|
| `API_TOKEN` | required for protected endpoint | Bearer token used by `POST /v1/html2text` |
| `PORT` | `8000` | HTTP port; Railway supplies this automatically |
| `FETCH_TIMEOUT_SECONDS` | `20` | Per-request timeout when fetching a URL |
| `MAX_HTML_BYTES` | `2097152` | Maximum supplied HTML size (2 MiB) |
| `MAX_FETCH_BYTES` | `5242880` | Maximum downloaded page size (5 MiB) |
| `MAX_REQUEST_BYTES` | `3145728` | Maximum incoming JSON request size (3 MiB) |
| `MAX_REDIRECTS` | `5` | Maximum HTTP redirects followed |

## URL-fetching safety

URL fetching accepts only HTTP and HTTPS. It rejects credentials in URLs, non-standard ports, localhost, private, loopback, link-local, reserved, and other non-public IP destinations. Redirect destinations are validated separately. Requests do not inherit proxy settings from the process environment. Fetches have timeouts and a response-size cap.

This is defense in depth, not a substitute for network-level egress controls. If deploying in a sensitive environment, also restrict outbound network access at the platform/network layer.

## Tests

Install the development dependencies and run the API tests:

```bash
pip install -r requirements-dev.txt
pytest -q
```

The tests cover the public health check, HTML extraction, bearer-token authentication, request validation, and private-network URL rejection.

## Local development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
uvicorn app:app --host 0.0.0.0 --port 8000
```

Then visit `http://localhost:8000/docs`.

## License

Choose and add a license before distributing this service.
