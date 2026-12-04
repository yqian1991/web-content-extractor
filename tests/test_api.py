import os

from fastapi.testclient import TestClient

os.environ["API_TOKEN"] = "test-token-that-is-long-enough-for-tests-123456"

from app import app

client = TestClient(app)
AUTH = {"Authorization": f"Bearer {os.environ['API_TOKEN']}"}


def test_health_is_public():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_extracts_html_with_all_three_libraries():
    response = client.post(
        "/v1/html2text",
        headers=AUTH,
        json={
            "html": "<html><head><title>Sample Page</title></head>"
            "<body><h1>Hello</h1><p>Readable content.</p></body></html>"
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["source"] == "html"
    assert data["title"] == "Sample Page"
    assert set(data["results"]) == {"inscriptis", "html2text", "trafilatura"}
    assert "Hello" in data["results"]["inscriptis"]
    assert "Readable content" in data["results"]["html2text"]


def test_protected_endpoint_rejects_missing_token():
    response = client.post("/v1/html2text", json={"html": "<p>hello</p>"})
    assert response.status_code == 401


def test_request_requires_exactly_one_source():
    response = client.post(
        "/v1/html2text",
        headers=AUTH,
        json={"html": "<p>hello</p>", "url": "https://example.com"},
    )
    assert response.status_code == 422


def test_rejects_private_network_url_before_fetching():
    response = client.post(
        "/v1/html2text",
        headers=AUTH,
        json={"url": "http://127.0.0.1/"},
    )
    assert response.status_code == 400
