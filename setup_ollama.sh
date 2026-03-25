#!/usr/bin/env bash
# One-time setup: install Ollama and pull the LLM used by the music bot parser.
# Requires curl. Run once before starting bot.py for the first time.
set -euo pipefail

# ----- Install Ollama -------------------------------------------------------
if command -v ollama &>/dev/null; then
    echo "Ollama already installed: $(ollama --version)"
else
    echo "Installing Ollama..."
    curl -fsSL https://ollama.com/install.sh | sh
    echo "Ollama installed."
fi

# ----- Pull the model -------------------------------------------------------
# qwen2.5:3b  ~1.9 GB VRAM — strong instruction following, fits under 3 GB
# phi3:mini   ~2.3 GB VRAM — alternative if qwen2.5:3b is unavailable
MODEL="${1:-qwen2.5:3b}"
echo "Pulling model: $MODEL"
ollama pull "$MODEL"
echo "Model ready: $MODEL"

# ----- Verify Ollama service ------------------------------------------------
echo ""
echo "Ollama runs as a systemd service (ollama.service)."
echo "Check status with:  systemctl status ollama"
echo "Test inference with: ollama run $MODEL 'hello'"
echo ""
echo "Setup complete. You can now start the bot with:"
echo "  python bot.py"
