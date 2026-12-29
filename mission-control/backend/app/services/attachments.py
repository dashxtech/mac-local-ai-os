"""162J: attachments for Ask AI.

The browser posts the raw file bytes; the backend extracts text and
returns it. The UI then adds the text to the prompt inside an
<attachment> block, so it is saved with the conversation, scanned by the
secret detector and sent to whichever provider is selected.

PDF: pypdf if installed, otherwise Apple PDFKit via tools/pdf-text.swift
(compiled binary tools/pdf-text if present, else `swift` interpreter).
Pictures are stored on this Mac by app/services/images.py and sent to
engines that can see them.
"""
import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Request

from app.services.model_operations import authorize

router = APIRouter(
    prefix="/api/v1/ai/attachments",
    tags=["attachments"],
    dependencies=[Depends(authorize)],
)

MAX_BYTES = 25 * 1024 * 1024
MAX_TEXT_CHARS = 400_000
TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"

TEXT_SUFFIXES = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml",
    ".xml", ".html", ".htm", ".log", ".conf", ".cfg", ".ini", ".toml",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".sh", ".zsh", ".bash", ".swift",
    ".go", ".rs", ".java", ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php",
    ".sql", ".css", ".scss", ".tf", ".hcl", ".env.example", ".ps1", ".bat",
}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic"}


def safe_name(name):
    name = Path(name or "file").name.strip() or "file"
    return name[:200]


def decode_text(data):
    if b"\x00" in data[:4096]:
        raise HTTPException(415, "Binary file is not supported")
    for encoding in ("utf-8", "utf-16", "cp1250", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise HTTPException(415, "Unknown text encoding")


def pdf_with_pypdf(path):
    try:
        from pypdf import PdfReader  # optional dependency
    except ImportError:
        return None
    reader = PdfReader(str(path))
    parts = []
    for i, page in enumerate(reader.pages, start=1):
        parts.append(f"\n--- page {i} ---\n" + (page.extract_text() or ""))
    return "".join(parts)


async def pdf_with_pdfkit(path):
    compiled = TOOLS_DIR / "pdf-text"
    if compiled.exists() and os.access(compiled, os.X_OK):
        cmd = [str(compiled), str(path)]
    else:
        swift = shutil.which("swift") or "/usr/bin/swift"
        if not Path(swift).exists():
            raise HTTPException(
                501, "PDF support needs pypdf or the Swift toolchain")
        cmd = [swift, str(TOOLS_DIR / "pdf-text.swift"), str(path)]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
    except TimeoutError:
        proc.kill()
        raise HTTPException(504, "PDF extraction timed out")
    if proc.returncode != 0:
        raise HTTPException(
            422, "PDF extraction failed: "
            + err.decode(errors="replace").strip()[-200:])
    return out.decode(errors="replace")


async def extract(name, data, limit=MAX_TEXT_CHARS):
    suffix = Path(name).suffix.lower()

    if suffix in IMAGE_SUFFIXES:
        raise HTTPException(
            415, "Images need a vision model; not supported by the "
            "current local model yet")

    if suffix == ".pdf" or data[:5] == b"%PDF-":
        with tempfile.TemporaryDirectory(prefix="local-ai-att-") as tmp:
            path = Path(tmp) / "file.pdf"
            path.write_bytes(data)
            text = await asyncio.to_thread(pdf_with_pypdf, path)
            if text is None:
                text = await pdf_with_pdfkit(path)
        kind = "pdf"
    elif suffix in TEXT_SUFFIXES or not suffix:
        text = decode_text(data)
        kind = "text"
    else:
        # Unknown extension: accept if it decodes as text.
        text = decode_text(data)
        kind = "text"

    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise HTTPException(422, "No text found in the file")

    truncated = len(text) > limit
    if truncated:
        text = text[:limit]

    return {
        "name": name,
        "kind": kind,
        "chars": len(text),
        "truncated": truncated,
        "text": text,
    }


@router.post("/extract")
async def extract_attachment(request: Request):
    name = safe_name(unquote(request.headers.get("x-filename") or ""))
    length = int(request.headers.get("content-length") or 0)
    if length > MAX_BYTES:
        raise HTTPException(413, "File too large (max 25 MB)")

    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "File too large (max 25 MB)")

    if not data:
        raise HTTPException(422, "Empty file")

    from app.services import images
    if images.is_image(name, bytes(data[:16])):
        try:
            out = await asyncio.to_thread(images.store, name, bytes(data))
        except images.ImageError as exc:
            raise HTTPException(415, str(exc))
        return {**out, "kind": "image"}

    return await extract(name, bytes(data))


@router.get("/images/{image_id}")
async def get_image(image_id: str):
    """A picture from a conversation (thumbnails in the chat)."""
    from fastapi.responses import FileResponse
    from app.services import images
    p = images.path_of(image_id)
    if p is None:
        raise HTTPException(404, "Picture not found")
    return FileResponse(p, media_type=images.EXT_MIME[p.suffix[1:]],
                        headers={"Cache-Control": "private, max-age=86400"})
