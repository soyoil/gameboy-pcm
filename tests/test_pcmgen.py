from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from pcmgen import (
    MAX_PCM_BANKS,
    ROM_BANK_BYTES,
    SAMPLE_RATE,
    SILENCE_BYTE,
    SILENCE_NIBBLE,
    convert_samples,
    pack_nibbles,
    quantize_to_nibbles,
    read_with_pyav,
    read_wav,
    render_metadata,
)


def test_quantization_uses_full_input_range() -> None:
    samples = np.array([-1.0, -0.5, 0.0, 0.5, 1.0], dtype=np.float64)

    assert quantize_to_nibbles(samples).tolist() == [0, 4, 8, 12, 15]


def test_stereo_wav_is_mixed_to_mono(tmp_path: Path) -> None:
    path = tmp_path / "stereo.wav"
    frames = np.array(
        ((32767, -32768), (16384, 16384)),
        dtype="<i2",
    )
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(2)
        writer.setsampwidth(2)
        writer.setframerate(44100)
        writer.writeframes(frames.tobytes())

    wav = read_wav(path, "mix")

    assert wav.channels == 2
    assert wav.sample_rate == 44100
    assert wav.samples[0] == pytest.approx(-1 / 65536)
    assert wav.samples[1] == pytest.approx(0.5)

    decoded = read_with_pyav(path, "mix")

    assert decoded.channels == 2
    assert decoded.sample_rate == 44100
    assert decoded.samples.size == 2
    assert decoded.samples[0] == pytest.approx(-1 / 65536)
    assert decoded.samples[1] == pytest.approx(0.5)


def test_pack_nibbles_is_high_nibble_first_and_pads_with_silence() -> None:
    packed = pack_nibbles(np.array([1, 2, 3], dtype=np.uint8))

    assert len(packed) == 16
    assert packed[:2] == bytes((0x12, 0x38))
    assert packed[2:] == bytes((SILENCE_BYTE,)) * 14


def test_one_wave_block_metadata() -> None:
    samples = np.zeros(32, dtype=np.float64)

    pcm = convert_samples(samples, SAMPLE_RATE, gain=1.0)

    assert pcm.logical_samples == 32
    assert pcm.packed == bytes((SILENCE_BYTE,)) * 16
    assert pcm.bank_count == 1
    assert pcm.last_bank_bytes == 16
    assert pcm.end_address == 0x4010


@pytest.mark.parametrize(
    ("sample_count", "expected_banks", "expected_last_bytes"),
    (
        (1, 1, 16),
        (ROM_BANK_BYTES * 2, 1, ROM_BANK_BYTES),
        (ROM_BANK_BYTES * 2 + 1, 2, 16),
    ),
)
def test_bank_boundaries(
    sample_count: int,
    expected_banks: int,
    expected_last_bytes: int,
) -> None:
    samples = np.zeros(sample_count, dtype=np.float64)

    pcm = convert_samples(samples, SAMPLE_RATE, gain=1.0)

    assert pcm.bank_count == expected_banks
    assert pcm.last_bank_bytes == expected_last_bytes


def test_metadata_contains_rgbds_filename_and_end_constants() -> None:
    pcm = convert_samples(np.zeros(33, dtype=np.float64), SAMPLE_RATE, gain=1.0)

    path = Path("build/pcm.bin")
    metadata = render_metadata(pcm, path)

    assert f'DEF PCM_DATA_FILE EQUS "\\"{path.as_posix()}\\""' in metadata
    assert "DEF PCM_DATA_SIZE EQU $20" in metadata
    assert "DEF PCM_END_ADDRESS EQU $4020" in metadata


def test_empty_stream_is_rejected() -> None:
    with pytest.raises(ValueError, match="no output samples"):
        convert_samples(np.array([], dtype=np.float64), SAMPLE_RATE, gain=1.0)


def test_mbc5_capacity_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    import pcmgen

    monkeypatch.setattr(pcmgen, "ROM_BANK_BYTES", 16)
    monkeypatch.setattr(pcmgen, "MAX_PCM_BANKS", 1)
    samples = np.full(65, SILENCE_NIBBLE / 8, dtype=np.float64)

    with pytest.raises(ValueError, match="MBC5"):
        pcmgen.convert_samples(samples, SAMPLE_RATE, gain=1.0)

    assert MAX_PCM_BANKS == 0x1FF
