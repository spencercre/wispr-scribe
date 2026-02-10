Write-Host "Installing dependencies..."
pip install PyAudioWPatch faster-whisper

$fallback = "$env:USERPROFILE\Documents\WispScribe"
if (-not (Test-Path $fallback)) {
    New-Item -ItemType Directory -Path $fallback -Force | Out-Null
}

Write-Host "Downloading Whisper model (base)..."
python -c "from faster_whisper import WhisperModel; WhisperModel('base', device='cpu', compute_type='int8')"

$scriptPath = "$env:USERPROFILE\Documents\wisp_scribe.py"
Copy-Item -Path "G:\My Drive\Fred-Bridge\ingest\wisp_scribe.py" -Destination $scriptPath -Force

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

Start-ScheduledTask -TaskName "WispScribe"

Write-Host "Setup complete! WispScribe is now running."
Write-Host "Logs: G:\My Drive\Fred-Bridge\ingest\wispscribe.log"
