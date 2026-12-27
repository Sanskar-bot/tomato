from fastapi.testclient import TestClient

from app.main import app


def test_health_and_error_shape():
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        body = client.get("/nope").json()
        assert body["error"]["code"] == "HTTP_404"
        assert body["error"]["request_id"]
