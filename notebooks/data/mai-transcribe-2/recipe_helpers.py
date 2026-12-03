"""Audio preparation and transcript excerpts for the notebook."""

import tempfile
import wave
from pathlib import Path

import av


def prepare_recording(source_file):
    """Convert a recording to temporary mono 16-kHz PCM WAV."""
    files = tempfile.TemporaryDirectory(prefix="mai-recipe-")
    audio = Path(files.name) / f"{Path(source_file).stem}.wav"
    try:
        with av.open(str(source_file)) as source, wave.open(str(audio), "wb") as target:
            target.setnchannels(1)
            target.setsampwidth(2)
            target.setframerate(16_000)
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16_000)
            for frame in source.decode(audio=0):
                for output in resampler.resample(frame):
                    target.writeframes(output.to_ndarray().tobytes())
            for output in resampler.resample(None):
                target.writeframes(output.to_ndarray().tobytes())
    except Exception:
        files.cleanup()
        raise
    return files, audio


def excerpt(text, words=8):
    """Keep printed transcript lines short."""
    tokens = text.split()
    return " ".join(tokens[:words]) + (" ..." if len(tokens) > words else "")
