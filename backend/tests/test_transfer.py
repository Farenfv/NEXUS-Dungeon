import io
import json
import zipfile

from app import cards
from app.transfer import _break_cycles

from .test_cards import _png_with, _v2


def _play(client, adv_id, *actions):
    for a in actions:
        with client.stream("POST", f"/api/adventures/{adv_id}/actions", json={"action_type": "do", "content": a}) as s:
            for _ in s.iter_lines():
                pass
    client.wait_memory()


def _setup(client):
    adv = client.post("/api/adventures", json={"title": "Export <Test> & Co", "mode": "adventure",
                                               "opening": "You wake in a <cellar>.", "description": "Desc"}).json()
    aid = adv["id"]
    client.patch(f"/api/adventures/{aid}", json={"authors_note": "Keep it moody", "temperature": 1.1})
    client.post(f"/api/adventures/{aid}/characters/import", files={"file": ("m.png", _png_with({"chara": _v2()}), "image/png")})
    client.post(f"/api/adventures/{aid}/world", json={"name": "Cellar", "kind": "location", "content": "Damp.",
                                                      "keywords": "cellar"})
    _play(client, aid, "look around", "open the door")
    client.post(f"/api/adventures/{aid}/retry")  # creates a branch
    client.wait_memory()
    return aid


def test_archive_roundtrip(client, fake):
    aid = _setup(client)
    src_story = client.get(f"/api/adventures/{aid}/story").json()
    r = client.get(f"/api/adventures/{aid}/export?format=archive")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert "adventure.json" in names and any(n.startswith("images/") for n in names)
    bundle = json.loads(zf.read("adventure.json"))
    assert bundle["format"] == "nexus-adventure" and len(bundle["messages"]) >= 5

    r2 = client.post("/api/adventures/import", files={"file": ("x.nexus.zip", r.content, "application/zip")})
    assert r2.status_code == 200, r2.text
    new = r2.json()
    assert new["id"] != aid and new["title"] == "Export <Test> & Co (imported)"
    assert new["authors_note"] == "Keep it moody" and new["temperature"] == 1.1
    story = client.get(f"/api/adventures/{new['id']}/story").json()
    assert [n["content"] for n in story["path"]] == [n["content"] for n in src_story["path"]]
    # Branches survive: the retried reply still has a sibling.
    assert len(story["path"][-1]["sibling_ids"]) == 2
    chars = client.get(f"/api/adventures/{new['id']}/characters").json()
    assert chars[0]["name"] == "Maren" and chars[0]["portrait_id"]
    assert client.get(f"/api/images/{chars[0]['portrait_id']}/file").status_code == 200
    world = {w["name"] for w in client.get(f"/api/adventures/{new['id']}/world").json()}
    assert {"Cellar", "The Lamp", "Weather"} <= world
    mem = client.get(f"/api/adventures/{new['id']}/memory").json()
    assert mem["state"] is not None  # state snapshot carried over

    # The import is independent: deleting the original leaves it intact.
    client.delete(f"/api/adventures/{aid}")
    assert client.get(f"/api/adventures/{new['id']}/story").status_code == 200


def test_json_export_import_and_readable_formats(client, fake):
    aid = _setup(client)
    j = client.get(f"/api/adventures/{aid}/export?format=json")
    assert j.status_code == 200
    new = client.post("/api/adventures/import", files={"file": ("a.json", j.content, "application/json")}).json()
    assert client.get(f"/api/adventures/{new['id']}/characters").json()[0]["portrait_id"] is None  # no image files in JSON

    md = client.get(f"/api/adventures/{aid}/export?format=markdown")
    assert md.status_code == 200 and md.text.startswith("# Export <Test> & Co")
    assert "> You look around" in md.text and "You wake in a <cellar>." in md.text

    h = client.get(f"/api/adventures/{aid}/export?format=html")
    assert h.status_code == 200
    assert "<title>Export &lt;Test&gt; &amp; Co</title>" in h.text
    assert "You wake in a &lt;cellar&gt;." in h.text and "<cellar>" not in h.text
    assert client.get(f"/api/adventures/{aid}/export?format=docx").status_code == 400


def test_import_rejects_bad_files_and_ignores_unsafe_paths(client):
    bad = [
        (b"not a zip or json", 400),
        (json.dumps({"format": "something-else"}).encode(), 400),
        (json.dumps({"format": "nexus-adventure", "format_version": 99, "adventure": {}}).encode(), 400),
        (json.dumps({"format": "nexus-adventure", "adventure": {"mode": "evil"}}).encode(), 400),
    ]
    for content, code in bad:
        r = client.post("/api/adventures/import", files={"file": ("x", content, "application/octet-stream")})
        assert r.status_code == code, (content[:30], r.text)

    # Zip with path-traversal names and a cyclic message tree.
    buf = io.BytesIO()
    bundle = {"format": "nexus-adventure", "adventure": {"title": "Evil"}, "messages": [
        {"id": "a", "parent_id": "b", "role": "ai", "content": "A"},
        {"id": "b", "parent_id": "a", "role": "ai", "content": "B"},
    ], "images": [{"id": "11111111-1111-1111-1111-111111111111", "file": "../../evil.png"}]}
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("adventure.json", json.dumps(bundle))
        zf.writestr("../../evil.png", cards.placeholder_png("e", 2, 2))
        zf.writestr("images/../../../evil2.png", cards.placeholder_png("e", 2, 2))
    r = client.post("/api/adventures/import", files={"file": ("e.zip", buf.getvalue(), "application/zip")})
    assert r.status_code == 200, r.text
    story = client.get(f"/api/adventures/{r.json()['id']}/story").json()
    assert story["path"] and len(story["path"]) <= 2
    assert client.get(f"/api/adventures/{r.json()['id']}/images").json() == []


def test_break_cycles():
    parent = {"a": "b", "b": "c", "c": "a", "d": None, "e": "d"}
    _break_cycles(parent)
    for start in parent:
        seen, cur = set(), start
        while cur is not None:
            assert cur not in seen
            seen.add(cur)
            cur = parent[cur]
