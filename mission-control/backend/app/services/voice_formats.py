"""Voice messages from chat apps -> WAV for Whisper.

Telegram sends Opus audio in an Ogg file. macOS decodes Opus itself, but its
converter (afconvert) wants it in a CAF file, so the packets are moved from
Ogg to CAF unchanged and afconvert writes the WAV. Nothing has to be
installed. Where afconvert is missing or fails, ffmpeg is used if present.
"""
import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

RATE = 48000            # Opus always runs on a 48 kHz clock
TIMEOUT = 120


def ogg_packets(data):
    """The packets of the first stream in an Ogg file."""
    packets, part, pos, serial = [], b"", 0, None
    while pos + 27 <= len(data):
        if data[pos:pos + 4] != b"OggS":
            raise ValueError("damaged voice message")
        stream = data[pos + 14:pos + 18]
        count = data[pos + 26]
        sizes = data[pos + 27:pos + 27 + count]
        pos += 27 + count
        serial = stream if serial is None else serial
        for size in sizes:
            if stream == serial:
                part += data[pos:pos + size]
                if size < 255:
                    packets.append(part)
                    part = b""
            pos += size
    if pos > len(data):
        raise ValueError("incomplete voice message")
    return packets


def packet_frames(packet):
    """Length of one Opus packet in 48 kHz samples (RFC 6716, section 3.1)."""
    config, code = packet[0] >> 3, packet[0] & 3
    if config < 12:
        frame = (480, 960, 1920, 2880)[config & 3]
    elif config < 16:
        frame = (480, 960)[config & 1]
    else:
        frame = (120, 240, 480, 960)[config & 3]
    if code == 3:
        if len(packet) < 2:
            raise ValueError("damaged voice message")
        return frame * (packet[1] & 63)
    return frame * (1 if code == 0 else 2)


def _varint(n):
    out = [n & 127]
    while n > 127:
        n >>= 7
        out.append((n & 127) | 128)
    return bytes(reversed(out))


def ogg_to_caf(data):
    packets = ogg_packets(data)
    if not packets or packets[0][:8] != b"OpusHead" or len(packets[0]) < 19:
        raise ValueError("this voice message is not Opus audio")
    channels = packets[0][9]
    skip = struct.unpack("<H", packets[0][10:12])[0]
    audio = [p for p in packets[2:] if p]       # after OpusHead and OpusTags
    if not audio:
        raise ValueError("the voice message is empty")
    frames = [packet_frames(p) for p in audio]
    fixed = frames[0] if len(set(frames)) == 1 else 0
    table = b"".join(_varint(len(p)) + (b"" if fixed else _varint(n)) for p, n in zip(audio, frames))
    chunks = (
        (b"desc", struct.pack(">d4sIIIII", RATE, b"opus", 0, 0, fixed, channels, 0)),
        (b"pakt", struct.pack(">qqii", len(audio), max(0, sum(frames) - skip), skip, 0) + table),
        (b"data", struct.pack(">I", 0) + b"".join(audio)),
    )
    return b"caff" + struct.pack(">HH", 1, 0) + b"".join(
        name + struct.pack(">q", len(body)) + body for name, body in chunks)


def _program(name):
    # the background service starts with a short PATH
    return shutil.which(name) or next((p for p in (f"/usr/bin/{name}", f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}")
                                       if os.path.exists(p)), None)


def ogg_to_wav(data):
    """-> 16 kHz mono 16-bit WAV. ValueError with a clear text when it cannot be read."""
    caf = ogg_to_caf(data)
    afconvert, ffmpeg = _program("afconvert"), _program("ffmpeg")
    error = "no audio converter found on this computer"
    with tempfile.TemporaryDirectory(prefix="laios-voice-") as d:
        source, out = Path(d) / "in.caf", Path(d) / "out.wav"
        source.write_bytes(caf)
        commands = []
        if afconvert:
            commands.append([afconvert, "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(source), str(out)])
        if ffmpeg:
            commands.append([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(source), "-ar", "16000", "-ac", "1",
                             "-c:a", "pcm_s16le", str(out)])
        for cmd in commands:
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=TIMEOUT)
            except (OSError, subprocess.SubprocessError) as exc:
                error = type(exc).__name__
                continue
            if p.returncode == 0 and out.is_file() and out.stat().st_size > 44:
                return out.read_bytes()
            error = (p.stderr or p.stdout).strip()[-200:] or f"{Path(cmd[0]).name} failed"
    raise ValueError(f"could not decode the voice message: {error}")
