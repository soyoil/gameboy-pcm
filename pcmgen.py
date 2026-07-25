from __future__ import annotations

import argparse
import math
import sys
import wave
from dataclasses import dataclass
from math import gcd
from pathlib import Path
from typing import Sequence

import av
import numpy as np
from scipy.signal import resample_poly


SAMPLE_RATE = 8192
WAVE_SAMPLES = 32
ROM_BANK_BYTES = 0x4000
MAX_PCM_BANKS = 0x1FF
MAX_PCM_SAMPLES = MAX_PCM_BANKS * ROM_BANK_BYTES * 2
SILENCE_NIBBLE = 8
SILENCE_BYTE = (SILENCE_NIBBLE << 4) | SILENCE_NIBBLE


@dataclass(frozen=True)
class AudioData:
    samples: np.ndarray
    sample_rate: int
    channels: int


@dataclass(frozen=True)
class PcmData:
    packed: bytes
    preview_samples: np.ndarray
    logical_samples: int
    bank_count: int
    last_bank_bytes: int

    @property
    def padded_samples(self) -> int:
        return len(self.packed) * 2

    @property
    def end_address(self) -> int:
        return 0x4000 + self.last_bank_bytes


def _decode_pcm_frames(raw: bytes, sample_width: int) -> np.ndarray:
    if sample_width == 1:
        return (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0

    if sample_width == 2:
        return np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0

    if sample_width == 3:
        octets = np.frombuffer(raw, dtype=np.uint8)
        if len(octets) % 3:
            raise ValueError("24-bit WAV data has an incomplete sample")
        octets = octets.reshape(-1, 3).astype(np.int32)
        values = octets[:, 0] | (octets[:, 1] << 8) | (octets[:, 2] << 16)
        values = np.where(values & 0x800000, values - 0x1000000, values)
        return values.astype(np.float64) / 8388608.0

    if sample_width == 4:
        return np.frombuffer(raw, dtype="<i4").astype(np.float64) / 2147483648.0

    raise ValueError(
        f"unsupported WAV sample width: {sample_width * 8} bits "
        "(8, 16, 24, and 32-bit integer PCM are supported)"
    )


def read_wav(path: Path, channel_mode: str) -> AudioData:
    try:
        with wave.open(str(path), "rb") as reader:
            if reader.getcomptype() != "NONE":
                raise ValueError("compressed WAV files are not supported")

            channels = reader.getnchannels()
            if channels not in (1, 2):
                raise ValueError(
                    f"unsupported channel count: {channels} (mono or stereo is required)"
                )

            sample_rate = reader.getframerate()
            sample_width = reader.getsampwidth()
            frame_count = reader.getnframes()
            if sample_rate <= 0:
                raise ValueError("input sampling rate must be positive")
            expected_samples = (
                frame_count * SAMPLE_RATE + sample_rate - 1
            ) // sample_rate
            if expected_samples > MAX_PCM_SAMPLES:
                max_seconds = MAX_PCM_SAMPLES / SAMPLE_RATE
                raise ValueError(
                    f"input is too long for MBC5 "
                    f"(maximum duration is {max_seconds:.3f} seconds)"
                )
            raw = reader.readframes(frame_count)
    except wave.Error as exc:
        raise ValueError(f"invalid WAV file: {exc}") from exc

    decoded = _decode_pcm_frames(raw, sample_width)
    if decoded.size != frame_count * channels:
        raise ValueError("WAV data is shorter than its header declares")
    if frame_count == 0:
        raise ValueError("input WAV contains no samples")

    frames = decoded.reshape(frame_count, channels)
    if channels == 1:
        mono = frames[:, 0]
    elif channel_mode == "left":
        mono = frames[:, 0]
    elif channel_mode == "right":
        mono = frames[:, 1]
    else:
        mono = frames.mean(axis=1)

    return AudioData(
        samples=np.ascontiguousarray(mono, dtype=np.float64),
        sample_rate=sample_rate,
        channels=channels,
    )


def read_with_pyav(path: Path, channel_mode: str) -> AudioData:
    chunks: list[np.ndarray] = []
    source_rate: int | None = None
    source_channels: int | None = None
    resampler: av.AudioResampler | None = None
    decoded_samples = 0

    def append_frame(frame: av.AudioFrame) -> None:
        nonlocal decoded_samples

        array = frame.to_ndarray()
        if array.ndim != 2 or array.shape[0] not in (1, 2):
            raise ValueError(
                f"unexpected decoded audio shape: {array.shape}"
            )

        if channel_mode == "mix" and array.shape[0] == 2:
            mono = array.mean(axis=0)
        elif channel_mode == "right" and array.shape[0] == 2:
            mono = array[1]
        else:
            mono = array[0]
        chunk = np.asarray(mono, dtype=np.float64)
        decoded_samples += chunk.size
        if source_rate is not None:
            expected_samples = (
                decoded_samples * SAMPLE_RATE + source_rate - 1
            ) // source_rate
            if expected_samples > MAX_PCM_SAMPLES:
                max_seconds = MAX_PCM_SAMPLES / SAMPLE_RATE
                raise ValueError(
                    f"input is too long for MBC5 "
                    f"(maximum duration is {max_seconds:.3f} seconds)"
                )
        chunks.append(chunk)

    try:
        with av.open(str(path), mode="r") as container:
            if not container.streams.audio:
                raise ValueError("input contains no audio stream")

            stream = container.streams.audio[0]
            stream.thread_type = "AUTO"
            for frame in container.decode(stream):
                if source_rate is None:
                    source_rate = frame.sample_rate
                    source_channels = len(frame.layout.channels)
                    if source_rate <= 0:
                        raise ValueError("decoded sampling rate must be positive")

                    target_layout = "mono" if source_channels == 1 else "stereo"
                    resampler = av.AudioResampler(
                        format="fltp",
                        layout=target_layout,
                        rate=source_rate,
                    )

                if resampler is None:
                    raise ValueError("failed to initialize the audio resampler")
                for converted in resampler.resample(frame):
                    append_frame(converted)

            if resampler is not None:
                for converted in resampler.resample(None):
                    append_frame(converted)
    except av.error.FFmpegError as exc:
        raise ValueError(f"could not decode audio: {exc}") from exc

    if source_rate is None or source_channels is None or not chunks:
        raise ValueError("input contains no decodable audio samples")

    return AudioData(
        samples=np.ascontiguousarray(np.concatenate(chunks), dtype=np.float64),
        sample_rate=source_rate,
        channels=source_channels,
    )


def read_audio(path: Path, channel_mode: str) -> AudioData:
    if path.suffix.lower() in (".wav", ".wave"):
        return read_wav(path, channel_mode)
    return read_with_pyav(path, channel_mode)


def resample(samples: np.ndarray, input_rate: int) -> np.ndarray:
    if input_rate <= 0:
        raise ValueError("input sampling rate must be positive")
    if input_rate == SAMPLE_RATE:
        return samples.copy()

    divisor = gcd(input_rate, SAMPLE_RATE)
    up = SAMPLE_RATE // divisor
    down = input_rate // divisor
    return np.asarray(resample_poly(samples, up, down), dtype=np.float64)


def quantize_to_nibbles(samples: np.ndarray, gain: float = 1.0) -> np.ndarray:
    if not math.isfinite(gain) or gain <= 0:
        raise ValueError("gain must be a positive finite number")

    amplified = np.clip(samples * gain, -1.0, 1.0)
    signed = np.clip(np.rint(amplified * 8.0), -8, 7).astype(np.int16)
    return (signed + SILENCE_NIBBLE).astype(np.uint8)


def pack_nibbles(nibbles: np.ndarray) -> bytes:
    source = np.asarray(nibbles)
    if source.ndim != 1:
        raise ValueError("nibbles must be a one-dimensional array")
    if source.size == 0:
        raise ValueError("cannot pack an empty sample stream")
    if not np.issubdtype(source.dtype, np.integer):
        raise ValueError("sample values must be integers")
    if np.any(source < 0) or np.any(source > 0x0F):
        raise ValueError("sample values must fit in four bits")
    values = source.astype(np.uint8)

    padding = (-values.size) % WAVE_SAMPLES
    if padding:
        values = np.pad(
            values,
            (0, padding),
            mode="constant",
            constant_values=SILENCE_NIBBLE,
        )

    packed = (values[0::2] << 4) | values[1::2]
    return packed.tobytes()


def convert_samples(samples: np.ndarray, input_rate: int, gain: float) -> PcmData:
    converted = resample(samples, input_rate)
    if converted.size == 0:
        raise ValueError("resampling produced no output samples")

    nibbles = quantize_to_nibbles(converted, gain)
    packed = pack_nibbles(nibbles)
    bank_count = math.ceil(len(packed) / ROM_BANK_BYTES)
    if bank_count > MAX_PCM_BANKS:
        max_seconds = MAX_PCM_SAMPLES / SAMPLE_RATE
        raise ValueError(
            f"PCM needs {bank_count} banks, but MBC5 has only "
            f"{MAX_PCM_BANKS} data banks available "
            f"(maximum duration is {max_seconds:.3f} seconds)"
        )

    preview = ((nibbles.astype(np.int16) - SILENCE_NIBBLE) << 12).astype("<i2")
    last_bank_bytes = ((len(packed) - 1) % ROM_BANK_BYTES) + 1
    return PcmData(
        packed=packed,
        preview_samples=preview,
        logical_samples=int(nibbles.size),
        bank_count=bank_count,
        last_bank_bytes=last_bank_bytes,
    )


def _rgbds_string_literal(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def render_metadata(pcm: PcmData, pcm_path: Path) -> str:
    quoted_path = _rgbds_string_literal(pcm_path.as_posix())
    equs_path = _rgbds_string_literal(quoted_path)
    return "\n".join(
        (
            "; Generated by pcmgen.py. Do not edit.",
            f"DEF PCM_DATA_FILE EQUS {equs_path}",
            f"DEF PCM_SAMPLE_RATE EQU {SAMPLE_RATE}",
            f"DEF PCM_LOGICAL_SAMPLES EQU {pcm.logical_samples}",
            f"DEF PCM_PADDED_SAMPLES EQU {pcm.padded_samples}",
            f"DEF PCM_DATA_SIZE EQU ${len(pcm.packed):X}",
            f"DEF PCM_BANK_COUNT EQU {pcm.bank_count}",
            f"DEF PCM_LAST_BANK EQU {pcm.bank_count}",
            f"DEF PCM_LAST_BANK_BYTES EQU ${pcm.last_bank_bytes:X}",
            f"DEF PCM_END_ADDRESS EQU ${pcm.end_address:X}",
            "",
        )
    )


def write_preview(
    path: Path,
    samples: np.ndarray,
    sample_rate: int = SAMPLE_RATE,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(np.asarray(samples, dtype="<i2").tobytes())


def write_decoded_wav(path: Path, audio: AudioData) -> None:
    samples = np.clip(np.rint(audio.samples * 32768.0), -32768, 32767)
    write_preview(path, samples.astype("<i2"), audio.sample_rate)


def positive_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Convert an audio file to packed 4-bit, 8192 Hz Game Boy "
            "wave-channel data."
        )
    )
    parser.add_argument("input", type=Path, help="input audio file")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("build/pcm.bin"),
        help="packed PCM output (default: build/pcm.bin)",
    )
    parser.add_argument(
        "--metadata",
        type=Path,
        default=Path("build/pcm.inc"),
        help="generated RGBDS metadata (default: build/pcm.inc)",
    )
    parser.add_argument(
        "--preview",
        type=Path,
        help="optional 16-bit WAV containing the resampled and quantized audio",
    )
    parser.add_argument(
        "--decoded-wav",
        type=Path,
        help="optional PCM16 WAV saved before Game Boy resampling and quantization",
    )
    parser.add_argument(
        "--channel",
        choices=("mix", "left", "right"),
        default="mix",
        help="stereo downmix mode (default: mix)",
    )
    parser.add_argument(
        "--gain",
        type=positive_float,
        default=1.0,
        help="linear gain before 4-bit quantization (default: 1.0)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    output_paths = [
        path
        for path in (
            args.output,
            args.metadata,
            args.preview,
            args.decoded_wav,
        )
        if path is not None
    ]
    if len({path.resolve() for path in output_paths}) != len(output_paths):
        parser.error("all output paths must be different")

    try:
        audio = read_audio(args.input, args.channel)
        pcm = convert_samples(audio.samples, audio.sample_rate, args.gain)

        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.metadata.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(pcm.packed)
        args.metadata.write_text(
            render_metadata(pcm, args.output),
            encoding="utf-8",
        )
        if args.preview is not None:
            write_preview(args.preview, pcm.preview_samples)
        if args.decoded_wav is not None:
            write_decoded_wav(args.decoded_wav, audio)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    input_duration = audio.samples.size / audio.sample_rate
    output_duration = pcm.logical_samples / SAMPLE_RATE
    print(f"input:            {args.input}")
    print(
        f"source:           {audio.sample_rate} Hz, {audio.channels} channel(s), "
        f"{input_duration:.3f} s"
    )
    print(f"PCM output:       {args.output}")
    print(f"metadata:         {args.metadata}")
    if args.preview is not None:
        print(f"preview:          {args.preview}")
    if args.decoded_wav is not None:
        print(f"decoded WAV:      {args.decoded_wav}")
    print(
        f"converted:        {SAMPLE_RATE} Hz, {pcm.logical_samples} samples, "
        f"{output_duration:.3f} s"
    )
    print(
        f"packed:           {len(pcm.packed)} bytes "
        f"({pcm.padded_samples - pcm.logical_samples} padded samples)"
    )
    print(
        f"ROM placement:    {pcm.bank_count} bank(s), "
        f"${pcm.last_bank_bytes:04X} bytes in final bank"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
