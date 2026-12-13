"""检查 02：文件头魔数判定（读前 12 字节，不看扩展名）。"""
from __future__ import annotations

import sys

from _harness import TXT_CONTENT, Check, aac_bytes, m4a_bytes, mp3_bytes, wav_bytes

from app.audio_format import HEADER_BYTES, UnsupportedFormatError, detect_format, validate_format


def main() -> int:
    c = Check("02_check_magic_bytes")
    c.note(f"HEADER_BYTES={HEADER_BYTES}")
    cases = [
        (wav_bytes(), "wav", "RIFF....WAVE"),
        (mp3_bytes(), "mp3", "ID3 标签"),
        (b"\xFF\xFB\x90\x00" + b"\x00" * 32, "mp3", "MPEG 帧同步字"),
        (aac_bytes(), "aac", "ADTS 同步字"),
        (m4a_bytes(), "m4a", "偏移 4 的 ftyp"),
    ]
    for data, expected, why in cases:
        got = detect_format(data[:HEADER_BYTES])
        c.check(got == expected, f"{why}: 判定={got} 期望={expected}")

    c.check(detect_format(TXT_CONTENT[:HEADER_BYTES]) is None, "txt 内容无法识别为音频")
    c.check(detect_format(b"ab") is None, "不足 12 字节无法识别")

    try:
        validate_format(TXT_CONTENT[:HEADER_BYTES], "fake.mp3")
        c.check(False, "txt 改名 mp3 应被拒绝")
    except UnsupportedFormatError as exc:
        c.check(True, f"txt 改名 mp3 被拒绝: {exc.reason}")

    c.check(validate_format(wav_bytes()[:HEADER_BYTES], "note.txt") == "wav", "扩展名不参与判定（wav 头 + .txt 仍通过）")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
