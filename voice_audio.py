import struct


def valid_voice_wav(data: bytes) -> bool:
    if not 44 < len(data) <= 44 + 120 * 32000 or len(data) % 2:
        return False
    return struct.unpack_from('<4sI8sIHHIIHH4sI', data) == (
        b'RIFF', len(data) - 8, b'WAVEfmt ', 16, 1, 1, 16000, 32000, 2, 16, b'data', len(data) - 44,
    )
