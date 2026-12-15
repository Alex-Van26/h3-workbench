#!/bin/sh
# 直启 ComfyUI（绕过损坏的 Comfy Desktop 应用包）
# 使用 Desktop 的 instance-model-paths.yaml，保持共享 models / output / input 不变
set -e
INSTALL="$HOME/ComfyUI-Installs/ComfyUI/ComfyUI"
CFG_DIR="$HOME/Library/Application Support/Comfy Desktop/instance-model-paths"
CFG=$(ls -t "$CFG_DIR"/*.yaml 2>/dev/null | head -1)
[ -n "$CFG" ] || { echo "找不到 instance-model-paths yaml"; exit 1; }
echo "ComfyUI 直启 · http://127.0.0.1:8188"
echo "model paths: $CFG"
cd "$INSTALL"
exec .venv/bin/python main.py --listen 127.0.0.1 --port 8188 \
  --extra-model-paths-config "$CFG" \
  --output-directory "$HOME/ComfyUI-Shared/output" \
  --input-directory "$HOME/ComfyUI-Shared/input"
