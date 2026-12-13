"""音频格式校验：只读文件头前 12 字节（magic bytes）判定，不看扩展名。

合同要求：读前 12 字节魔数判定 mp3 / m4a / wav / aac；m4a 按偏移 4 的 ftyp 判定。
扩展名仅用于日志与提示，**不参与判定**，因此把 txt 改名成 mp3 也会被拒绝。
"""
from __future__ import annotations

ALLOWED_FORMATS = frozenset({"m4a", "mp3", "wav", "aac"})
HEADER_BYTES = 12


class UnsupportedFormatError(Exception):
    """文件头无法识别为允许的音频格式。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def detect_format(head: bytes) -> str | None:
    """根据文件头（前 12 字节）返回格式名；无法识别返回 None。

    - wav：偏移 0 为 RIFF 且偏移 8 为 WAVE
    - m4a：偏移 4 为 ftyp（ISO BMFF 容器）
    - mp3：ID3 标签，或 MPEG 音频帧同步字（layer 位非 00）
    - aac：ADTS 同步字 0xFFF 且 layer 位为 00
    """
    if len(head) < HEADER_BYTES:
        return None
    if head[0:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[4:8] == b"ftyp":
        return "m4a"
    if head[0:3] == b"ID3":
        return "mp3"
    if head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        # ADTS AAC 的 layer 位为 00；MPEG 音频帧的 layer 位非 00
        return "aac" if (head[1] & 0x06) == 0x00 else "mp3"
    return None


def validate_format(head: bytes, filename: str | None = None) -> str:
    """只按文件头判定格式并返回格式名。

    `filename` 仅用于错误提示，**不参与判定**（合同：不看扩展名）。
    """
    detected = detect_format(head[:HEADER_BYTES])
    if detected is None:
        hint = f"（文件名 {filename}）" if filename else ""
        raise UnsupportedFormatError(
            f"文件头前 {HEADER_BYTES} 字节无法识别为 m4a/mp3/wav/aac{hint}"
        )
    return detected
