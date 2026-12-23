"""Structural checks use a real Chromium MediaRecorder output (440 Hz oscillator)."""
from pathlib import Path

import pytest

from forchat.session_audio import verify_recording


_MEDIA = (Path(__file__).parent / "fixtures" / "recording-opus.webm").read_bytes()
_SEGMENT = bytes.fromhex("18538067")
_CLUSTER = bytes.fromhex("1f43b675")
_UNBOUNDED = bytes.fromhex("01ffffffffffffff")


def _streaming(data):
    # SeekHead contains the same IDs as index entries. Patch the actual elements.
    for element in (_SEGMENT, _CLUSTER):
        size_offset = data.rindex(element) + len(element)
        assert data[size_offset] == 1
        data = data[:size_offset] + _UNBOUNDED + data[size_offset + 8:]
    return data


def test_accept_original_and_streaming_webm():
    verify_recording(_MEDIA)
    verify_recording(_streaming(_MEDIA))


@pytest.mark.parametrize("data", [
    b"",
    b"webmOpusHead\x01\x01" + b"not a recording",
    _MEDIA.replace(b"webm", b"fake"),
    _MEDIA.replace(b"A_OPUS", b"V_FAKE"),
    _MEDIA.replace(b"OpusHead", b"FakeHead"),
    _MEDIA.replace(bytes.fromhex("838102"), bytes.fromhex("838101")),  # Video TrackType
    _MEDIA[:-1],                      # Known length exceeding file size
    _streaming(_MEDIA)[:_MEDIA.rindex(_CLUSTER)],  # Track without samples
    _streaming(_MEDIA)[:_MEDIA.rindex(_CLUSTER) + 21],  # Incomplete first block
    _streaming(_MEDIA) + _MEDIA,      # Another EBML stream beyond the recording
])
def test_reject_invalid_recording(data):
    with pytest.raises(ValueError):
        verify_recording(data)
