"""Ogg Opus voice messages (Telegram) -> CAF -> WAV."""
import io
import shutil
import struct
import subprocess
import wave

import pytest

from app.services import voice_formats as vf


def page(packets, serial=1):
    lacing = b"".join(b"\xff" * (len(p) // 255) + bytes([len(p) % 255]) for p in packets)
    return (b"OggS\0\0" + struct.pack("<qIIIB", 0, serial, 0, 0, len(lacing)) + lacing + b"".join(packets))


HEAD = b"OpusHead\x01\x01" + struct.pack("<HIhB", 312, 48000, 0, 0)


def test_packets_move_unchanged():
    audio = [bytes([15 << 3]) + b"a" * 300, bytes([15 << 3]) + b"b" * 254, bytes([15 << 3])]   # 20 ms each
    data = page([HEAD]) + page([b"OpusTags"]) + page([b"other stream"], serial=2) + page(audio)
    assert vf.ogg_packets(data) == [HEAD, b"OpusTags", *audio]
    caf = vf.ogg_to_caf(data)
    assert caf[:4] == b"caff" and caf.endswith(b"".join(audio))
    assert struct.unpack(">qqii", caf[caf.index(b"pakt") + 12:][:24]) == (3, 3 * 960 - 312, 312, 0)


@pytest.mark.parametrize("data", [b"RIFF" + b"x" * 60, page([b"\x01vorbis"]), page([HEAD]) + page([b"OpusTags"]),
                                  page([HEAD, b"OpusTags", b"abc"])[:-2]])
def test_other_files_are_refused(data):
    with pytest.raises(ValueError):
        vf.ogg_to_wav(data)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg to make a voice message")
@pytest.mark.parametrize("frame", ["20", "60"])
def test_real_voice_message(frame):
    made = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=440:duration=2", "-c:a", "libopus",
                           "-frame_duration", frame, "-f", "ogg", "-"], capture_output=True)
    if made.returncode:
        pytest.skip("this ffmpeg has no Opus encoder")
    with wave.open(io.BytesIO(vf.ogg_to_wav(made.stdout))) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert abs(w.getnframes() / 16000 - 2) < 0.1
