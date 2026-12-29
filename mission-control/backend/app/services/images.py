"""Pictures in chats (Ask AI and Hub).

An uploaded picture is stored on this Mac (data/images/<id>.<ext>, 0600,
id = part of its SHA-256) and the message keeps a small marker:

    <image id="..." name="photo.jpg"/>

so the conversation history stays text. Right before a request goes out,
markers become "[Image n: name]" tags (safe from secret masking) and then
real pictures in the format each engine understands:

- OpenAI-compatible engines (Splash, Ollama, LM Studio, OpenAI, xAI,
  OpenRouter, Gemini API...): image_url parts with a data: URL;
- Anthropic API: image blocks;
- Claude Code: stream-json input with image blocks;
- Codex: --image files.

Antigravity takes only text when run without a window, and
custom CLIs take one text prompt, so they refuse pictures with a clear
message. Pictures are never masked: whatever is in them is sent as is.
"""
import base64
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.core.config import DATA_DIR

IMAGE_DIR = DATA_DIR / "images"
MAX_BYTES = 20 * 1024 * 1024
MAX_EDGE = 2048          # longer side after resizing (when sips is there)
MAX_PER_REQUEST = 8
MIME_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
EXT_MIME = {v: k for k, v in MIME_EXT.items()}

MARK_RE = re.compile(r'<image id="([a-f0-9]{32})" name="([^"<>\n]{0,120})"\s*/>')
TAG_RE = re.compile(r"\[Image (\d{1,2}): [^\]\n]{0,120}\]")

NO_IMAGES = {
    "antigravity": "Antigravity CLI takes only text when it runs in the background",
    "grok": "Grok Build takes only text here",
}
VISION_HINT = re.compile(
    r"(vl|vision|llava|bakllava|moondream|pixtral|gemma-?3|gemma-?4|qwen2\.5-?vl|qwen3-?vl|"
    r"minicpm-?v|internvl|smolvlm|idefics|molmo|llama-?3\.2-?\d+b-?vision|llama-?4|mistral-small-3|"
    r"gpt-4o|gpt-4\.1|gpt-5|o3|o4|claude|grok-[2-9]|gemini)", re.I)


class ImageError(Exception):
    pass


def sniff(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftyphevc", b"ftypheim"):
        return "image/heic"
    return None


def is_image(name, data):
    return sniff(data) is not None or Path(name or "").suffix.lower() in (
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif")


def _sips():
    s = shutil.which("sips") or "/usr/bin/sips"
    return s if os.path.exists(s) else None


def _convert(data, mime):
    """HEIC -> JPEG and very large pictures -> MAX_EDGE, with macOS sips.
    Without sips (Linux) the picture is kept as it is (HEIC is refused)."""
    sips = _sips()
    if sips is None:
        if mime == "image/heic":
            raise ImageError("HEIC photos can be converted only on a Mac. Send a JPEG or PNG.")
        return data, mime
    if mime == "image/gif":
        return data, mime
    with tempfile.TemporaryDirectory(prefix="laios-img-") as tmp:
        src = Path(tmp) / ("in." + ("heic" if mime == "image/heic" else MIME_EXT.get(mime, "img")))
        src.write_bytes(data)
        out_mime = "image/jpeg" if mime in ("image/heic", "image/jpeg") else mime
        dst = Path(tmp) / ("out." + MIME_EXT[out_mime])
        args = [sips]
        try:
            info = subprocess.run([sips, "-g", "pixelWidth", "-g", "pixelHeight", str(src)],
                                  capture_output=True, text=True, timeout=15).stdout
            edge = max(int(x) for x in re.findall(r"pixel(?:Width|Height):\s*(\d+)", info))
        except (OSError, subprocess.SubprocessError, ValueError):
            edge = 0
        if edge > MAX_EDGE:
            args += ["-Z", str(MAX_EDGE)]
        elif mime != "image/heic":
            return data, mime
        if out_mime == "image/jpeg":
            args += ["-s", "format", "jpeg", "-s", "formatOptions", "85"]
        try:
            subprocess.run(args + [str(src), "--out", str(dst)], capture_output=True, timeout=30, check=True)
            out = dst.read_bytes()
        except (OSError, subprocess.SubprocessError):
            if mime == "image/heic":
                raise ImageError("Could not convert the HEIC photo. Send a JPEG or PNG.")
            return data, mime
    return (out, out_mime) if out and len(out) < len(data) or mime == "image/heic" else (data, mime)


def store(name, data):
    """-> {"id", "name", "mime", "bytes", "marker"}"""
    if len(data) > MAX_BYTES:
        raise ImageError("Picture too large (max 20 MB)")
    mime = sniff(data)
    if mime is None:
        raise ImageError("Not a picture this app can read (PNG, JPEG, GIF, WebP or HEIC)")
    data, mime = _convert(data, mime)
    digest = hashlib.sha256(data).hexdigest()[:32]
    IMAGE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = IMAGE_DIR / f"{digest}.{MIME_EXT[mime]}"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    clean = re.sub(r'["<>\n]', "", name or "picture")[:120] or "picture"
    return {"id": digest, "name": clean, "mime": mime, "bytes": len(data),
            "marker": f'<image id="{digest}" name="{clean}"/>'}


def path_of(image_id):
    if not re.fullmatch(r"[a-f0-9]{32}", image_id or ""):
        return None
    for ext in EXT_MIME:
        p = IMAGE_DIR / f"{image_id}.{ext}"
        if p.exists():
            return p
    return None


def load(image_id):
    p = path_of(image_id)
    if p is None:
        raise ImageError("A picture of this conversation is missing on this Mac")
    return EXT_MIME[p.suffix[1:]], p.read_bytes()


def has_images(messages):
    return any(m.get("role") == "user" and isinstance(m.get("content"), str) and MARK_RE.search(m["content"])
               for m in messages)


def detach(messages):
    """Markers -> "[Image n: name]" tags. -> (messages, {n: image id}).
    Only the newest MAX_PER_REQUEST pictures are kept as pictures."""
    table, out = {}, []
    found = []
    for m in messages:
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            found += [x.group(1) for x in MARK_RE.finditer(m["content"])]
    keep = set(found[-MAX_PER_REQUEST:])
    counter = [0]

    def repl(x):
        if x.group(1) not in keep:
            return f"[Image: {x.group(2)} (not sent again)]"
        counter[0] += 1
        table[counter[0]] = x.group(1)
        return f"[Image {counter[0]}: {x.group(2)}]"
    for m in messages:
        if m.get("role") == "user" and isinstance(m.get("content"), str) and MARK_RE.search(m["content"]):
            m = {**m, "content": MARK_RE.sub(repl, m["content"])}
        out.append(m)
    return out, table


def plain(text):
    """Markers -> readable text, for engines that get no pictures."""
    return MARK_RE.sub(lambda x: f"[Image: {x.group(2)}]", text or "")


def _data_url(image_id):
    mime, data = load(image_id)
    return mime, base64.b64encode(data).decode()


def attach_openai(messages, table):
    """User messages with tags -> OpenAI content parts with the pictures."""
    if not table:
        return messages
    out = []
    for m in messages:
        content = m.get("content")
        if m.get("role") == "user" and isinstance(content, str) and TAG_RE.search(content):
            parts = [{"type": "text", "text": content}]
            for x in TAG_RE.finditer(content):
                iid = table.get(int(x.group(1)))
                if iid:
                    mime, b64 = _data_url(iid)
                    parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
            m = {**m, "content": parts}
        out.append(m)
    return out


def to_anthropic(content):
    """OpenAI content (text or parts) -> Anthropic content blocks."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    blocks = []
    for p in content or []:
        if p.get("type") == "text":
            blocks.append({"type": "text", "text": p.get("text", "")})
        elif p.get("type") == "image_url":
            url = (p.get("image_url") or {}).get("url", "")
            m = re.match(r"data:(image/[a-z]+);base64,(.*)$", url, re.S)
            if m:
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": m.group(1),
                                                           "data": m.group(2)}})
    return blocks


def pictures(table):
    """-> [(mime, bytes)] in tag order, for the CLIs."""
    return [load(table[n]) for n in sorted(table)]


def capability(provider_id, model=None, conn=None):
    """-> ("yes" | "maybe" | "no", reason)."""
    if provider_id in NO_IMAGES:
        return "no", NO_IMAGES[provider_id]
    if provider_id in ("claude_code", "codex"):
        return "yes", ""
    if provider_id == "splash":
        return ("yes", "") if model and VISION_HINT.search(model) else (
            "maybe", "works only if the loaded model can see pictures")
    if conn is not None:
        kind = conn.get("type")
        if kind == "cli":
            return "no", "custom CLIs take only a text prompt"
        m = model or conn.get("default_model") or ""
        if kind in ("anthropic", "openai", "gemini", "xai", "openrouter") or VISION_HINT.search(m):
            return "yes", ""
        return "maybe", "works only if the model can see pictures (for example Qwen2.5-VL, Gemma 3, LLaVA)"
    return "maybe", ""


def refuse_text(name, reason):
    return (f"{name} cannot see pictures ({reason}). Pick Claude Code, Codex, a cloud API "
            "or a local vision model, or send the question without the picture.")
