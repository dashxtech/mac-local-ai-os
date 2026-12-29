"""Pictures in chats: stored on the Mac, sent in each engine's own format."""
import base64
import json
import struct
import zlib

from tests.test_gateway_persistence import HEADERS, att_client, client, fake, upload  # noqa: F401
from app.providers import cli
from app.providers.http_api import anthropic_body
from app.services import images


def png(w=2, h=2):
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def test_upload_store_and_send_to_local_model(att_client, fake):  # noqa: F811
    r = upload(att_client, "czerwony kwadrat.png", png())
    assert r.status_code == 200, r.text
    pic = r.json()
    assert pic["kind"] == "image" and pic["mime"] == "image/png" and pic["marker"].startswith("<image id=")
    got = att_client.get(f"/api/v1/ai/attachments/images/{pic['id']}", headers=HEADERS)
    assert got.status_code == 200 and got.content == png()
    assert att_client.get("/api/v1/ai/attachments/images/../../etc", headers=HEADERS).status_code == 404
    r = att_client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "splash", "stream": True, "web": False,
        "messages": [{"role": "user", "content": "Jaki to kolor?\n\n" + pic["marker"]}]})
    assert r.status_code == 200, r.text
    user = fake.requests[-1]["messages"][-1]
    assert isinstance(user["content"], list)
    assert user["content"][0]["text"].endswith("[Image 1: czerwony kwadrat.png]")
    url = user["content"][1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,") and base64.b64decode(url.split(",", 1)[1]) == png()


def test_engine_without_pictures_refuses_clearly(client, fake):  # noqa: F811
    pic = images.store("a.png", png())
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "antigravity", "stream": True,
        "messages": [{"role": "user", "content": "co to? " + pic["marker"]}]})
    assert r.status_code == 400 and "cannot see pictures" in r.json()["detail"]


def test_detach_survives_masking_and_formats():
    pic = images.store("x.png", png())
    msgs = [{"role": "user", "content": "first " + pic["marker"]}, {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "again"}]
    out, table = images.detach(msgs)
    assert out[0]["content"] == "first [Image 1: x.png]" and table == {1: pic["id"]}
    parts = images.attach_openai(out, table)
    body = anthropic_body({"model": "m", "messages": [{"role": "system", "content": "s"}, *parts]})
    blocks = body["messages"][0]["content"]
    assert blocks[0]["type"] == "text" and blocks[1]["type"] == "image"
    assert blocks[1]["source"]["media_type"] == "image/png"
    assert images.plain("see " + pic["marker"]) == "see [Image: x.png]"


def test_cli_picture_formats(tmp_path):
    pics = [("image/png", png())]
    cmd, stdin = cli.claude_code.with_images(["claude", "-p"], "hi", pics, str(tmp_path), "Describe [Image 1: x]", "sys")
    assert cmd[-2:] == ["--input-format", "stream-json"]
    line = json.loads(stdin)
    assert line["type"] == "user" and line["message"]["content"][1]["source"]["data"] == base64.b64encode(png()).decode()
    cmd, stdin = cli.codex.with_images(["codex", "exec", "-"], "p", pics, str(tmp_path), "p", "s")
    assert cmd[-1] == "-" and cmd[-2].startswith("--image=") and (tmp_path / "image-1.png").read_bytes() == png()
    try:
        cli.antigravity.with_images([], "", pics, str(tmp_path), "", "")
        raise AssertionError
    except cli.CliError as exc:
        assert "cannot see pictures" in str(exc)


def test_capabilities():
    assert images.capability("claude_code")[0] == "yes"
    assert images.capability("antigravity")[0] == "no"
    assert images.capability("splash", "mlx-community/Qwen2.5-VL-7B")[0] == "yes"
    assert images.capability("splash", "Qwen3-32B")[0] == "maybe"
    assert images.capability("conn:x", "llama3", {"type": "ollama"})[0] == "maybe"
    assert images.capability("conn:x", "gemma3:27b", {"type": "ollama"})[0] == "yes"
    assert images.capability("conn:x", None, {"type": "cli"})[0] == "no"
