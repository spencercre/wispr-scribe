#!/usr/bin/env python3
"""WispScribe: Windows loopback audio capture + Whisper transcription to WebVTT."""

from __future__ import annotations

import audioop
import datetime as dt
import logging
import os
import tempfile
import time
import wave
from dataclasses import dataclass
from typing import Optional

# ----------------------------- Configuration ------------------------------ #
OUTPUT_DIR = r"G:\My Drive\Fred-Bridge\ingest"
FALLBACK_OUTPUT_DIR = r"C:\Users\Spencer.Stewart\Documents\WispScribe"
WHISPER_MODEL = "base"          # tiny, base, small, medium, large-v3
SILENCE_THRESHOLD = 500         # RMS amplitude below which audio is "silent"
SILENCE_TIMEOUT = 180           # Seconds of continuous silence before stopping
MIN_DURATION = 120              # Minimum recording duration in seconds
SAMPLE_RATE = 16000             # Whisper expects 16kHz mono audio
CHANNELS = 1
SAMPLE_WIDTH = 2                # 16-bit PCM
CHUNK_FRAMES = 1024
RETRY_SECONDS = 30


def select_output_dir() -> str:
    """Pick primary output dir when available, otherwise fallback."""
    for candidate in (OUTPUT_DIR, FALLBACK_OUTPUT_DIR):
        try:
            os.makedirs(candidate, exist_ok=True)
            test_path = os.path.join(candidate, ".wispscribe_write_test")
            with open(test_path, "w", encoding="utf-8") as f:
                f.write("ok")
            os.remove(test_path)
            return candidate
        except OSError:
            continue
    return os.getcwd()


ACTIVE_OUTPUT_DIR = select_output_dir()
LOG_FILE = os.path.join(ACTIVE_OUTPUT_DIR, "wispscribe.log")

logging.basicConfig(
    filename=LOG_FILE,
    filemode="a",
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)


@dataclass
class RecorderState:
    temp_wav_path: str
    started_at: dt.datetime
    last_non_silent_time: float
    frames_written: int = 0


def format_vtt_timestamp(seconds: float) -> str:
    ms_total = int(round(max(0.0, seconds) * 1000))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def write_vtt(segments, vtt_path: str) -> int:
    words = 0
    with open(vtt_path, "w", encoding="utf-8") as f:
        f.write("WEBVTT\n\n")
        for seg in segments:
            text = (seg.text or "").strip()
            if not text:
                continue
            words += len(text.split())
            f.write(f"{format_vtt_timestamp(seg.start)} --> {format_vtt_timestamp(seg.end)}\n")
            f.write(f"{text}\n\n")
    return words


def init_models():
    from faster_whisper import WhisperModel

    logging.info("Loading faster-whisper model: %s", WHISPER_MODEL)
    return WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")


def find_loopback_device(pyaudio_module, p):
    wasapi_info = p.get_host_api_info_by_type(pyaudio_module.paWASAPI)
    default_speakers = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
    default_name = default_speakers["name"]

    for i in range(p.get_device_count()):
        d = p.get_device_info_by_index(i)
        name = str(d.get("name", ""))
        if name.startswith(default_name) and d.get("maxInputChannels", 0) > 0 and "loopback" in name.lower():
            return d

    for i in range(p.get_device_count()):
        d = p.get_device_info_by_index(i)
        name = str(d.get("name", ""))
        if d.get("maxInputChannels", 0) > 0 and "loopback" in name.lower():
            return d

    return None


def create_recording_file(directory: str):
    tmp = tempfile.NamedTemporaryFile(prefix="wispscribe-", suffix=".wav", dir=directory, delete=False)
    tmp.close()
    wf = wave.open(tmp.name, "wb")
    wf.setnchannels(CHANNELS)
    wf.setsampwidth(SAMPLE_WIDTH)
    wf.setframerate(SAMPLE_RATE)
    return tmp.name, wf


def convert_to_mono_16k(raw_bytes: bytes, in_channels: int, in_rate: int, rate_state):
    if in_channels >= 2:
        raw_bytes = audioop.tomono(raw_bytes, SAMPLE_WIDTH, 0.5, 0.5)
    converted, rate_state = audioop.ratecv(raw_bytes, SAMPLE_WIDTH, 1, in_rate, SAMPLE_RATE, rate_state)
    return converted, rate_state


def run() -> None:
    try:
        import pyaudiowpatch as pyaudio
    except Exception as exc:
        logging.exception("Failed to import pyaudiowpatch: %s", exc)
        raise

    logging.info("WispScribe started")
    if ACTIVE_OUTPUT_DIR != OUTPUT_DIR:
        logging.warning("Output directory unavailable: %s. Falling back to %s", OUTPUT_DIR, ACTIVE_OUTPUT_DIR)

    whisper_model = None

    while True:
        p = None
        stream = None
        wav_handle = None
        rec_state: Optional[RecorderState] = None
        rate_state = None

        try:
            p = pyaudio.PyAudio()
            loopback = find_loopback_device(pyaudio, p)
            if not loopback:
                logging.error("Loopback device not found; retrying in %ss", RETRY_SECONDS)
                time.sleep(RETRY_SECONDS)
                continue

            in_rate = int(loopback.get("defaultSampleRate", 48000))
            in_channels = max(1, min(int(loopback.get("maxInputChannels", 2)), 2))
            logging.info("Loopback device: %s", loopback.get("name"))

            stream = p.open(
                format=pyaudio.paInt16,
                channels=in_channels,
                rate=in_rate,
                input=True,
                frames_per_buffer=CHUNK_FRAMES,
                input_device_index=loopback["index"],
            )

            while True:
                chunk = stream.read(CHUNK_FRAMES, exception_on_overflow=False)
                mono_16k, rate_state = convert_to_mono_16k(chunk, in_channels, in_rate, rate_state)
                rms = audioop.rms(mono_16k, SAMPLE_WIDTH) if mono_16k else 0
                now = time.time()

                if rec_state is None:
                    if rms > SILENCE_THRESHOLD:
                        temp_path, wav_handle = create_recording_file(ACTIVE_OUTPUT_DIR)
                        rec_state = RecorderState(
                            temp_wav_path=temp_path,
                            started_at=dt.datetime.now(),
                            last_non_silent_time=now,
                        )
                        logging.info("Recording started (audio detected)")
                        wav_handle.writeframes(mono_16k)
                        rec_state.frames_written += len(mono_16k) // SAMPLE_WIDTH
                else:
                    wav_handle.writeframes(mono_16k)
                    rec_state.frames_written += len(mono_16k) // SAMPLE_WIDTH

                    if rms > SILENCE_THRESHOLD:
                        rec_state.last_non_silent_time = now

                    if now - rec_state.last_non_silent_time >= SILENCE_TIMEOUT:
                        duration = rec_state.frames_written / float(SAMPLE_RATE)
                        wav_handle.close()
                        wav_handle = None
                        logging.info("Recording stopped (%.1f min, silence timeout)", duration / 60.0)

                        if duration < MIN_DURATION:
                            os.remove(rec_state.temp_wav_path)
                            logging.info("Discarded short clip (%.1fs < %ss)", duration, MIN_DURATION)
                            rec_state = None
                            continue

                        if whisper_model is None:
                            whisper_model = init_models()

                        timestamp = rec_state.started_at.strftime("%Y-%m-%d-%H%M%S")
                        vtt_path = os.path.join(ACTIVE_OUTPUT_DIR, f"WispScribe-{timestamp}.vtt")

                        try:
                            segments, _info = whisper_model.transcribe(rec_state.temp_wav_path, beam_size=5)
                            word_count = write_vtt(segments, vtt_path)
                            logging.info(
                                "Transcription complete: %s (%s words)",
                                os.path.basename(vtt_path),
                                word_count,
                            )
                            os.remove(rec_state.temp_wav_path)
                            logging.info("Temp WAV deleted")
                        except Exception as exc:
                            logging.exception(
                                "Transcription failed for %s. WAV retained. Error: %s",
                                rec_state.temp_wav_path,
                                exc,
                            )

                        rec_state = None

        except Exception as exc:
            logging.exception("Main loop error: %s", exc)
            time.sleep(3)
        finally:
            try:
                if wav_handle is not None:
                    wav_handle.close()
            except Exception:
                pass
            try:
                if stream is not None:
                    stream.stop_stream()
                    stream.close()
            except Exception:
                pass
            try:
                if p is not None:
                    p.terminate()
            except Exception:
                pass


def main() -> None:
    run()


if __name__ == "__main__":
    main()
