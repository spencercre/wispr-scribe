# WispScribe — Build Plan for Codex

## Overview
Build a lightweight Python app called **WispScribe** that runs in the background on Windows, captures all system audio via WASAPI loopback, transcribes it using `faster-whisper`, and saves `.vtt` transcript files directly to a Google Drive folder. This eliminates the need to click "Record" or "Transcribe" in Microsoft Teams — it captures everything automatically, regardless of who organized the meeting.

## Target Environment
- **OS:** Windows 10/11 (corporate SITA laptop, no admin access)
- **Python:** 3.14.2 installed at `C:\Python314\python.exe`
- **pip:** 25.3 available
- **Output folder:** `G:\My Drive\Fred-Bridge\ingest\` (Google Drive sync)
- **No admin privileges** — everything must run in user-space

## Dependencies
```
pip install PyAudioWPatch faster-whisper
```
- **PyAudioWPatch** (v0.2.12+) — PyAudio fork with WASAPI loopback support. Allows recording system speaker output (both sides of a call). PyPI: https://pypi.org/project/PyAudioWPatch/
- **faster-whisper** (v1.1+) — CTranslate2-based Whisper implementation. ~10x faster than OpenAI Whisper. PyPI: https://pypi.org/project/faster-whisper/
- **Note:** PyAudioWPatch has wheels for Python 3.7-3.13. For Python 3.14, it may need to be built from source or pinned to a compatible version. If wheel is unavailable, try `pip install PyAudioWPatch --no-build-isolation` or fall back to building PortAudio manually.

## Files to Create

### 1. `G:\My Drive\Fred-Bridge\ingest\wisp_scribe.py` (Main App)

This is a single-file Python script (~200 lines). It must do the following:

#### Configuration (top of file)
```python
OUTPUT_DIR = r"G:\My Drive\Fred-Bridge\ingest"
WHISPER_MODEL = "base"          # Options: tiny, base, small, medium, large-v3
SILENCE_THRESHOLD = 500         # RMS amplitude below which audio is "silent"
SILENCE_TIMEOUT = 180           # Seconds of continuous silence before stopping a recording session
MIN_DURATION = 120              # Minimum recording duration in seconds to trigger transcription (skip short clips)
SAMPLE_RATE = 16000             # Whisper expects 16kHz mono audio
LOG_FILE = os.path.join(OUTPUT_DIR, "wispscribe.log")
```

#### Core Logic

**Step 1: Find WASAPI Loopback Device**
```python
import pyaudiowpatch as pyaudio

p = pyaudio.PyAudio()
wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
default_speakers = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])

# Find the loopback device for the default speakers
# Loopback devices have the same name + " [Loopback]" suffix
for i in range(p.get_device_count()):
    device = p.get_device_info_by_index(i)
    if device["name"].startswith(default_speakers["name"]) and device["maxInputChannels"] > 0:
        if "loopback" in device["name"].lower():
            loopback_device = device
            break
```

**Step 2: Continuous Audio Monitoring Loop**
The main loop should:
1. Open a WASAPI loopback stream on the default speakers
2. Read audio in chunks (e.g., 1024 frames)
3. Calculate RMS of each chunk to detect silence vs. activity
4. **State machine:**
   - `IDLE` → audio above threshold → transition to `RECORDING`, start writing audio to a temp WAV file
   - `RECORDING` → audio above threshold → continue recording, reset silence timer
   - `RECORDING` → audio below threshold → start silence timer
   - `RECORDING` → silence timer exceeds `SILENCE_TIMEOUT` → transition to `IDLE`, close WAV file, trigger transcription
5. The audio must be resampled/converted to 16kHz mono for Whisper (the loopback device may output at 48kHz stereo)

**Step 3: Transcription**
When a recording session ends:
1. Check duration — if less than `MIN_DURATION` seconds, delete the temp WAV and skip (this filters out notification sounds, short YouTube clips, etc.)
2. Load faster-whisper model (lazy-load on first use, keep in memory after):
   ```python
   from faster_whisper import WhisperModel
   model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
   ```
3. Transcribe the audio:
   ```python
   segments, info = model.transcribe(temp_wav_path, beam_size=5)
   ```
4. Convert segments to VTT format

**Step 4: VTT File Generation**
Write a proper WebVTT file:
```
WEBVTT

00:00:00.000 --> 00:00:05.230
Hello everyone, let's get started with today's meeting.

00:00:05.230 --> 00:00:12.450
Thanks for joining. First item on the agenda is the CUPPS deployment.
```

The filename should be: `WispScribe-YYYY-MM-DD-HHMMSS.vtt` using the timestamp when recording started.

Save directly to `G:\My Drive\Fred-Bridge\ingest\`.

**Step 5: Cleanup**
- Delete the temp WAV file after successful transcription
- Log the event: timestamp, duration, output filename, word count

**Step 6: Logging**
Write all events to `wispscribe.log` in the output directory:
```
2026-02-10 14:30:00 - WispScribe started
2026-02-10 14:30:00 - Loopback device: Speakers (Realtek) [Loopback]
2026-02-10 14:35:22 - Recording started (audio detected)
2026-02-10 15:37:45 - Recording stopped (62 min, silence timeout)
2026-02-10 15:38:12 - Transcription complete: WispScribe-2026-02-10-143522.vtt (4,230 words)
2026-02-10 15:38:12 - Temp WAV deleted
```

#### Error Handling
- If loopback device not found → log error, retry every 30 seconds (device may appear after headphones connect)
- If transcription fails → keep the WAV file (don't delete), log the error, continue monitoring
- If output folder unavailable (Google Drive not synced) → fall back to `C:\Users\Spencer.Stewart\Documents\WispScribe\` and log a warning
- Wrap the main loop in try/except so a single error doesn't crash the whole process

#### Audio Format Conversion
WASAPI loopback typically outputs at the device's native rate (often 48kHz stereo float32). Whisper needs 16kHz mono float32. Include a conversion function:
```python
import wave
import numpy as np

def convert_to_whisper_format(input_path, output_path):
    """Convert audio to 16kHz mono WAV for Whisper."""
    # Read the recorded audio
    # Downmix stereo to mono (average channels)
    # Resample from native rate to 16000 Hz
    # Save as 16-bit PCM WAV
```
Use `numpy` for the conversion (already a dependency of faster-whisper). For resampling, use linear interpolation or `scipy.signal.resample` if scipy is available, otherwise simple decimation for 48k→16k (factor of 3).

### 2. `G:\My Drive\Fred-Bridge\ingest\SETUP-WispScribe.ps1` (Setup Script)

PowerShell script that:

```powershell
# 1. Install Python dependencies
Write-Host "Installing dependencies..."
pip install PyAudioWPatch faster-whisper

# 2. Create fallback output directory
$fallback = "$env:USERPROFILE\Documents\WispScribe"
if (-not (Test-Path $fallback)) {
    New-Item -ItemType Directory -Path $fallback -Force
}

# 3. Pre-download the Whisper model (so first run doesn't hang)
Write-Host "Downloading Whisper model (base)..."
python -c "from faster_whisper import WhisperModel; WhisperModel('base', device='cpu', compute_type='int8')"

# 4. Copy script to permanent location
$scriptPath = "$env:USERPROFILE\Documents\wisp_scribe.py"
Copy-Item -Path "G:\My Drive\Fred-Bridge\ingest\wisp_scribe.py" -Destination $scriptPath -Force

# 5. Create Windows Scheduled Task (runs at login, hidden)
$action = New-ScheduledTaskAction -Execute "pythonw.exe" -Argument "`"$scriptPath`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive

Unregister-ScheduledTask -TaskName "WispScribe" -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask `
    -TaskName "WispScribe" `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "WispScribe - Auto-transcribes meeting audio to VTT"

# 6. Start immediately
Start-ScheduledTask -TaskName "WispScribe"

Write-Host "Setup complete! WispScribe is now running."
Write-Host "Logs: G:\My Drive\Fred-Bridge\ingest\wispscribe.log"
```

**Important:** Use `pythonw.exe` (not `python.exe`) so no console window appears.

## Architecture Diagram

```
┌─────────────────────────────────────────────────┐
│               Windows System Audio               │
│  (Teams calls, any audio playing through speakers)│
└─────────────────────┬───────────────────────────┘
                      │ WASAPI Loopback
                      ▼
┌─────────────────────────────────────────────────┐
│              WispScribe (Python)                  │
│                                                   │
│  ┌──────────┐   ┌──────────┐   ┌──────────────┐ │
│  │  Audio    │──▶│ Silence  │──▶│  Record to   │ │
│  │ Capture   │   │ Detect   │   │  temp .wav   │ │
│  └──────────┘   └──────────┘   └──────┬───────┘ │
│                                        │          │
│                          (on silence timeout)     │
│                                        ▼          │
│                               ┌──────────────┐   │
│                               │ faster-whisper│   │
│                               │  transcribe   │   │
│                               └──────┬───────┘   │
│                                      ▼            │
│                               ┌──────────────┐   │
│                               │  Write .vtt   │   │
│                               │  to ingest/   │   │
│                               └──────────────┘   │
└─────────────────────────────────────────────────┘
                      │
                      ▼
┌─────────────────────────────────────────────────┐
│     G:\My Drive\Fred-Bridge\ingest\             │
│     WispScribe-2026-02-10-143522.vtt            │
│                                                   │
│     Fred AI picks up and processes ──▶ meetings/ │
└─────────────────────────────────────────────────┘
```

## State Machine Detail

```
         audio detected
IDLE ────────────────────▶ RECORDING
  ▲                            │
  │   silence > SILENCE_TIMEOUT │
  │◀───────────────────────────┘
  │        │
  │        ▼
  │   duration < MIN_DURATION?
  │   YES → discard WAV, back to IDLE
  │   NO  → transcribe → save .vtt → back to IDLE
```

## Testing Plan

After building, these tests should pass:

### Test 1: Loopback Device Detection
```python
# Run this standalone to verify WASAPI loopback works
python -c "
import pyaudiowpatch as pyaudio
p = pyaudio.PyAudio()
wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
print(f'Default output: {p.get_device_info_by_index(wasapi[\"defaultOutputDevice\"])[\"name\"]}')
for i in range(p.get_device_count()):
    d = p.get_device_info_by_index(i)
    if 'loopback' in d['name'].lower():
        print(f'Loopback: {d[\"name\"]} (channels: {d[\"maxInputChannels\"]}, rate: {d[\"defaultSampleRate\"]})')
"
```
**Expected:** At least one loopback device listed.

### Test 2: Short Audio Capture
1. Start `wisp_scribe.py`
2. Play a 30-second YouTube video with speech
3. Stop the video, wait for silence timeout (set to 10s for testing)
4. Verify: temp WAV created, but discarded (under MIN_DURATION)
5. Check log confirms "Recording discarded (too short)"

### Test 3: Full Transcription Flow
1. Start `wisp_scribe.py` with `MIN_DURATION=10` and `SILENCE_TIMEOUT=15` (for testing)
2. Play a 2-minute YouTube video with clear speech
3. Stop the video, wait 15 seconds
4. Verify: `.vtt` file appears in `G:\My Drive\Fred-Bridge\ingest\`
5. Open the `.vtt` — confirm it has proper WEBVTT format with timestamps and recognizable text
6. Check log for full event trace

### Test 4: Multiple Sessions
1. Play a video for 1 minute → stop → wait for silence timeout → verify .vtt created
2. Play another video for 1 minute → stop → wait → verify second .vtt created
3. Both files should have different timestamps in filenames

### Test 5: Resilience
1. Start the script with Google Drive disconnected (G:\ not mounted)
2. Verify it falls back to `Documents\WispScribe\`
3. Reconnect Google Drive, verify next transcription goes to ingest folder

## Configuration Reference

| Setting | Default | Description |
|---------|---------|-------------|
| `OUTPUT_DIR` | `G:\My Drive\Fred-Bridge\ingest` | Where .vtt files are saved |
| `WHISPER_MODEL` | `base` | Whisper model size (tiny/base/small/medium/large-v3) |
| `SILENCE_THRESHOLD` | 500 | RMS below this = silence |
| `SILENCE_TIMEOUT` | 180 | Seconds of silence before ending a session (3 min) |
| `MIN_DURATION` | 120 | Minimum recording length to transcribe (2 min) |
| `SAMPLE_RATE` | 16000 | Target sample rate for Whisper |
| `LOG_FILE` | `wispscribe.log` | Log file path |

## Known Limitations
1. **Captures ALL system audio** — not just Teams. If you watch a 30-min YouTube video, it will be transcribed too. The `MIN_DURATION` filter helps, but isn't perfect. This is acceptable for the use case.
2. **No speaker diarization** — faster-whisper base model doesn't identify who said what. The VTT will be a flat transcript. Speaker identification could be added later with `pyannote.audio` if needed.
3. **Transcription happens after meeting ends** — not real-time. There's a delay of a few minutes between meeting end and .vtt appearing (transcription time depends on meeting length and model size).
4. **Python 3.14 compatibility** — PyAudioWPatch may not have a pre-built wheel. May need to install from source or use a compatible Python version.

## What This Replaces
- `Teams-Transcript-Watcher.ps1` — no longer needed (we bypass OneDrive entirely)
- `SETUP-Transcript-Watcher.ps1` — replaced by `SETUP-WispScribe.ps1`
- The need to click "Record" or "Transcribe" in Teams — WispScribe captures everything passively
- The OneDrive → Google Drive copy step — writes directly to Google Drive
