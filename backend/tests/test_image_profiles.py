import pytest

from app.settings import set_setting
from tests.test_images import comfy, wait_job  # noqa: F401
from tests.test_story import new_adv


def test_custom_preview_survives_retry_and_uses_smaller_canvas(client, comfy):
    adv = new_adv(client, opening="A harbor.")
    client.portal.call(set_setting, "image_steps", 25)
    url = f"/api/adventures/{adv}/images"
    response = client.post(url, json={"kind": "custom", "prompt": "A brass lantern", "profile": "fast_preview", "size": "portrait"})
    assert response.status_code == 200, response.text
    job = response.json()
    assert (job["width"], job["height"], job.get("steps")) == (416, 608, 12)
    assert wait_job(client, adv, job["id"])["status"] == "done"
    assert comfy.renders[-1][1:] == (416, 608)
    client.portal.call(set_setting, "image_steps", 35)
    try:
        retry = client.post(f"/api/images/{job['id']}/retry").json()
        assert (retry["width"], retry["height"], retry["steps"]) == (416, 608, 12)
        assert wait_job(client, adv, retry["id"])["status"] == "done"
        assert retry["seed"] != job["seed"]
    finally:
        client.portal.call(set_setting, "image_steps", 25)


@pytest.mark.parametrize(("profile", "size", "expected"), [
    (None, None, (1216, 832, 25)),
    ("auto", None, (1216, 832, 25)),
    ("standard", "square", (1024, 1024, 25)),
    ("character_portrait", None, (832, 1216, 25)),
    ("story_scene", None, (1216, 832, 25)),
    ("high_quality", "square", (1024, 1024, 33)),
])
def test_profiles_share_model_and_respect_explicit_shape(client, comfy, profile, size, expected):
    adv = new_adv(client, opening="A harbor.")
    client.portal.call(set_setting, "image_steps", 25)
    body = {"kind": "custom", "prompt": "A brass lantern"}
    if profile is not None:
        body["profile"] = profile
    if size is not None:
        body["size"] = size
    response = client.post(f"/api/adventures/{adv}/images", json=body)
    assert response.status_code == 200, response.text
    job = response.json()
    assert (job["width"], job["height"], job.get("steps")) == expected
    assert wait_job(client, adv, job["id"])["status"] == "done"


def test_unknown_profile_rejected_before_enqueuing(client):
    adv = new_adv(client, opening="A harbor.")
    url = f"/api/adventures/{adv}/images"
    assert client.post(url, json={"kind": "custom", "prompt": "Lantern", "profile": "premium"}).status_code == 422
    assert client.get(url).json() == []


def test_catalog_names_default_and_reuse(client):
    response = client.get("/api/images/profiles")
    assert response.status_code == 200
    catalog = response.json()
    assert catalog["model"] == "qwen-image-2.1"
    assert catalog["recommended"] == {"custom": "standard", "portrait": "character_portrait", "scene": "story_scene"}
    assert {row["id"] for row in catalog["profiles"]} == {"fast_preview", "standard", "character_portrait", "story_scene", "high_quality"}
