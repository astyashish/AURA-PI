#!/bin/bash
# Download everything AURA needs to run offline. Internet is needed only for this.
# Re-running skips what is already there.
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
PY=venv/bin/python; [ -x "$PY" ] || PY=python3
FAILED=0
mkdir -p models/voices models/whisper

VOSK=vosk-model-small-en-us-0.15
if [ ! -d "models/$VOSK" ]; then
    echo "Speech recognition (Vosk, 40 MB)..."
    { wget -q "https://alphacephei.com/vosk/models/$VOSK.zip" -O "models/$VOSK.zip" \
        && unzip -q "models/$VOSK.zip" -d models; } || { echo "  ✗ Vosk download failed"; FAILED=1; }
    rm -f "models/$VOSK.zip"
fi

echo "Accurate transcription (Whisper base.en, 140 MB)..."
"$PY" -c "from faster_whisper import WhisperModel
WhisperModel('base.en', device='cpu', compute_type='int8', download_root='models/whisper')" \
    2>/dev/null || { echo "  ✗ Whisper not available — AURA will use Vosk only"; FAILED=1; }

VOICE=en_US-lessac-medium.onnx
BASE=https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium
if [ ! -s "models/voices/$VOICE" ] || [ ! -s "models/voices/$VOICE.json" ]; then
    echo "Voice (Piper, 60 MB)..."
    { wget -q "$BASE/$VOICE" -O "models/voices/$VOICE" \
        && wget -q "$BASE/$VOICE.json" -O "models/voices/$VOICE.json"; } \
        || { rm -f "models/voices/$VOICE"; echo "  ✗ Voice download failed — espeak-ng will be used"; FAILED=1; }
fi

if command -v ollama >/dev/null; then
    curl -sf http://localhost:11434/api/tags >/dev/null \
        || { (ollama serve >/tmp/ollama.log 2>&1 &); sleep 5; }
    for m in qwen2.5:3b qwen2.5:0.5b "$@"; do
        echo "Language model $m..."
        ollama pull "$m" || { echo "  ✗ $m failed"; FAILED=1; }
    done
else
    echo "✗ Ollama is not installed: curl -fsSL https://ollama.com/install.sh | sh"; FAILED=1
fi
[ "$FAILED" = 0 ] && echo "✓ All models ready — AURA now works without internet"
exit $FAILED
