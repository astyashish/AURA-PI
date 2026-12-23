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

SHERPA=https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models
if [ ! -s models/silero_vad.onnx ]; then
    echo "Speech detector (0.6 MB)..."
    wget -q "$SHERPA/silero_vad.onnx" -O models/silero_vad.onnx \
        || { rm -f models/silero_vad.onnx; echo "  ✗ Speech detector download failed"; FAILED=1; }
fi

# The accurate one. Boards with little memory keep Whisper: the language model needs the rest.
RAM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 8000)
PARAKEET=sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8
if [ "$RAM_MB" -lt 3500 ]; then
    echo "Less than 4 GB of memory: using Whisper for speech recognition"
elif [ ! -s models/parakeet/encoder.int8.onnx ]; then
    echo "Accurate speech recognition (Parakeet, 480 MB, continues if interrupted)..."
    TMP=models/parakeet.part; TGZ=models/parakeet.tar.bz2
    if ! wget -c -q --show-progress --timeout=30 --tries=20 "$SHERPA/$PARAKEET.tar.bz2" -O "$TGZ"; then
        echo "  ✗ Parakeet download failed — run this script again to continue it"; FAILED=1
    elif rm -rf "$TMP" && mkdir -p "$TMP" && tar -xjf "$TGZ" -C "$TMP" --strip-components=1 \
            && rm -rf models/parakeet "$TMP/test_wavs" && mv "$TMP" models/parakeet; then
        rm -f "$TGZ"
    else
        rm -rf "$TMP" "$TGZ"
        echo "  ✗ Parakeet could not be unpacked — run this script again"; FAILED=1
    fi
fi

echo "Lighter speech recognition (Whisper base.en, 140 MB)..."
"$PY" -c "from faster_whisper import WhisperModel
WhisperModel('base.en', device='cpu', compute_type='int8', download_root='models/whisper')" \
    2>/tmp/aura-whisper.log || { echo "  ✗ Whisper not available:"; tail -n 2 /tmp/aura-whisper.log; FAILED=1; }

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
