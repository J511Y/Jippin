import re

from fastapi.testclient import TestClient

from review_local import editor
from test_mask_draft import source_bytes
from work import digest


def test_editor_private_geometry_only():
    raw = source_bytes()

    def read(img):
        if img.size == (600, 500):
            return [{"text": "PRIVATE 1200", "box": [90, 90, 150, 113]}]
        return []

    origin = "http://127.0.0.1:8042"
    with TestClient(editor(8042, read), base_url=origin) as c:
        assert c.get("/", headers={"Host": "other"}).status_code == 403
        page = c.get("/")
        assert page.status_code == 200
        assert page.headers["Cache-Control"] == "no-store"
        assert "connect-src 'self'" in page.text
        key = re.search("const localKey = '([0-9a-f]+)'", page.text)[1]
        headers = {"Origin": origin, "Content-Type": "image/jpeg"}
        assert c.post("/detect", headers=headers, content=raw).status_code == 403
        headers["X-Local-Key"] = key
        assert (
            c.post(
                "/detect", headers={**headers, "Origin": "null"}, content=raw
            ).status_code
            == 403
        )
        assert c.post("/detect", headers=headers, content=b"broken").status_code == 422
        response = c.post("/detect", headers=headers, content=raw)
        assert response.status_code == 200 and "PRIVATE" not in response.text
        assert response.json() == {
            "source_sha256": digest(raw),
            "size": [600, 500],
            "crop": [0, 0, 600, 500],
            "masks": [[87, 87, 153, 116]],
            "pending": [[90, 90, 150, 113]],
        }
