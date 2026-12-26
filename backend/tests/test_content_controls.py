"""General content controls are open; hard safety and input validation remain."""

from app.settings import set_setting


def test_legacy_content_flags_do_not_reenable_gates_or_blurring(client):
    # Simulate an existing install, not just the new default settings.
    for key, value in (("adult_mode", False), ("blur_explicit", True), ("blur_adult_thumbs", True)):
        client.portal.call(set_setting, key, value)
    settings = client.get("/api/settings").json()
    assert settings["adult_mode"] is True
    assert settings["blur_explicit"] is False
    assert settings["blur_adult_thumbs"] is False
    saved = client.put("/api/settings", json={"adult_mode": True})
    assert saved.status_code == 200
    assert saved.json()["adult_mode"] is True
    # Compatibility payloads cannot silently put the old global gates back.
    saved = client.put("/api/settings", json={"adult_mode": False, "blur_explicit": True, "blur_adult_thumbs": True})
    assert saved.status_code == 200
    assert saved.json()["adult_mode"] is True
    assert saved.json()["blur_explicit"] is False
    assert saved.json()["blur_adult_thumbs"] is False


def test_html_export_keeps_adult_flagged_placeholder_images(client):
    import base64
    import io
    import json
    import zipfile

    from app.cards import placeholder_png

    # A non-sensitive placeholder with a legacy flag, not adult image content.
    png = placeholder_png("lantern", 8, 8)
    member = "images/11111111-1111-1111-1111-111111111111.png"
    bundle = {
        "format": "nexus-adventure",
        "adventure": {"title": "Content export regression", "head_id": "opening"},
        "messages": [{"id": "opening", "role": "ai", "content": "A lantern at dawn."}],
        "images": [{"id": "11111111-1111-1111-1111-111111111111", "kind": "scene", "message_id": "opening", "nsfw": True,
                    "prompt": "A lantern", "file": member}],
    }
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("adventure.json", json.dumps(bundle))
        archive.writestr(member, png)
    response = client.post("/api/adventures/import", files={"file": ("fixture.zip", data.getvalue(), "application/zip")})
    assert response.status_code == 200, response.text
    adventure_id = response.json()["id"]
    assert client.get(f"/api/adventures/{adventure_id}/images").json()[0]["nsfw"] is True
    exported = client.get(f"/api/adventures/{adventure_id}/export", params={"format": "html"})
    assert exported.status_code == 200
    assert base64.b64encode(png).decode("ascii") in exported.text
    without_images = client.get(f"/api/adventures/{adventure_id}/export", params={"format": "html", "images": False})
    assert "data:image/png" not in without_images.text
