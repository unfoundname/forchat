"""Validate the WebM/Opus envelope produced by the desktop MediaRecorder."""
from __future__ import annotations

from collections.abc import Callable, Iterator

# Matroska element IDs, including the boundaries of streaming (unknown-size) clusters.
_HEADER, _SEGMENT = 0x1A45DFA3, 0x18538067
_TRACKS, _CLUSTER = 0x1654AE6B, 0x1F43B675
_SEGMENT_CHILDREN = {_TRACKS, _CLUSTER, 0x114D9B74, 0x1549A966, 0x1C53BB6B,
                     0x1941A469, 0x1043A770, 0x1254C367}
_INVALID = "录音不是完整的 WebM/Opus 音频"
_ReadElement = Callable[[memoryview, int], tuple[int, int, int | None]]


def _vint(data: memoryview, offset: int, *, identifier: bool = False) -> tuple[int, int]:
    if offset >= len(data) or not data[offset]:
        raise ValueError(_INVALID)
    width = 9 - data[offset].bit_length()
    end = offset + width
    if end > len(data) or (identifier and width > 4):
        raise ValueError(_INVALID)
    raw = int.from_bytes(data[offset:end], "big")
    return (raw if identifier else raw ^ (1 << (7 * width))), end


def _element(data: memoryview, pos: int) -> tuple[int, int, int | None]:
    tag, size_pos = _vint(data, pos, identifier=True)
    size, start = _vint(data, size_pos)
    if size == (1 << (7 * (start - size_pos))) - 1:
        return tag, start, None
    end = start + size
    if end > len(data):
        raise ValueError(_INVALID)
    return tag, start, end


def _children(data: memoryview, read: _ReadElement) -> Iterator[tuple[int, memoryview]]:
    pos = 0
    while pos < len(data):
        tag, start, end = read(data, pos)
        if end is None:
            raise ValueError(_INVALID)
        yield tag, data[start:end]
        pos = end


def _audio_track(tracks: memoryview, read: _ReadElement) -> int:
    number = 0
    for tag, entry in _children(tracks, read):
        if tag != 0xAE:  # TrackEntry
            continue
        if number or len(entry) > 65536:
            raise ValueError(_INVALID)
        fields = {}
        for key, value in _children(entry, read):
            if key in (0xD7, 0x83, 0x86, 0x63A2, 0xE1):
                if key in fields:
                    raise ValueError(_INVALID)
                fields[key] = value
            if key == 0xE0:  # Video settings inside an audio track
                raise ValueError(_INVALID)
        number_data = fields.get(0xD7, b"")
        private = fields.get(0x63A2, b"")
        if (fields.get(0x83) != b"\x02" or fields.get(0x86) != b"A_OPUS"
                or not fields.get(0xE1) or not 1 <= len(number_data) <= 8
                or len(private) < 19 or private[:8] != b"OpusHead"
                or private[8] != 1 or private[9] == 0):
            raise ValueError(_INVALID)
        number = int.from_bytes(number_data, "big")
        if not number:
            raise ValueError(_INVALID)
    if not number:
        raise ValueError(_INVALID)
    return number


def _check_block(block: memoryview, expected_track: int) -> None:
    track, index = _vint(block, 0)
    # Chromium emits an individual Opus packet after the timestamp and flags.
    if track != expected_track or index + 4 >= len(block) or block[index + 2] & 0x06:
        raise ValueError(_INVALID)
    packet = block[index + 3:]
    # RFC 6716 limits each compressed frame to 1275 bytes. The common one-
    # and two-frame layouts contain no extra padding or size table.
    code = packet[0] & 3
    if code == 0 and len(packet) - 1 > 1275:
        raise ValueError(_INVALID)
    if code == 1 and (len(packet) - 1 > 2550 or (len(packet) - 1) % 2):
        raise ValueError(_INVALID)
    if code == 2:
        size = packet[1]
        header = 2
        if size >= 252:
            if len(packet) < 3:
                raise ValueError(_INVALID)
            size += 4 * packet[2]
            header = 3
        if not 0 <= len(packet) - header - size <= 1275:
            raise ValueError(_INVALID)
    if code == 3 and not 1 <= (packet[1] & 0x3F) <= 48:
        raise ValueError(_INVALID)


def _cluster(data: memoryview, start: int, end: int | None, track: int,
             read: _ReadElement) -> tuple[int, bool]:
    pos = start
    present = False
    cluster = data[:end]
    while pos < len(cluster):
        tag, body, stop = read(cluster, pos)
        if tag in _SEGMENT_CHILDREN:
            if end is None:
                break
            raise ValueError(_INVALID)
        if tag in (_HEADER, _SEGMENT):
            raise ValueError(_INVALID)
        if stop is None:
            raise ValueError(_INVALID)
        if tag == 0xA3:  # SimpleBlock
            _check_block(cluster[body:stop], track)
            present = True
        elif tag == 0xA0:  # BlockGroup
            for key, block in _children(cluster[body:stop], read):
                if key == 0xA1:
                    _check_block(block, track)
                    present = True
        pos = stop
    return pos, present


def verify_recording(content: bytes) -> None:
    # Limit traversal of pathological files composed of millions of empty tags.
    # Normal Chromium recordings have roughly one element per 20–60ms of audio.
    elements = 0

    def read(data: memoryview, pos: int) -> tuple[int, int, int | None]:
        nonlocal elements
        elements += 1
        if elements > 250_000:
            raise ValueError(_INVALID)
        return _element(data, pos)

    data = memoryview(content)
    tag, start, end = read(data, 0)
    if tag != _HEADER or end is None or end - start > 4096:
        raise ValueError(_INVALID)
    doc_types = [value for key, value in _children(data[start:end], read) if key == 0x4282]
    if doc_types != [b"webm"]:
        raise ValueError(_INVALID)
    tag, pos, end = read(data, end)
    if tag != _SEGMENT or (end is not None and end != len(data)):
        raise ValueError(_INVALID)
    track = 0
    recorded = False
    while pos < len(data):
        tag, start, end = read(data, pos)
        if tag == _CLUSTER:
            if not track:
                raise ValueError(_INVALID)
            pos, has_audio = _cluster(data, start, end, track, read)
            recorded |= has_audio
        else:
            if end is None or tag in (_HEADER, _SEGMENT):
                raise ValueError(_INVALID)
            if tag == _TRACKS:
                if track:
                    raise ValueError(_INVALID)
                track = _audio_track(data[start:end], read)
            pos = end
    if not recorded:
        raise ValueError(_INVALID)
