#!/usr/bin/env bash
# Launch DeepSeek-V4-Flash-Vision-Exp on 8x Ascend 910B3 (A2) with Opt-1 preprocess,
# then run the full Opt-3 eval harness.
#
# Usage:
#   bash launch_8x910b3.sh /path/to/DeepSeek-V4-Flash-Vision-Exp [/path/to/sglang/python]
set -euo pipefail

MODEL_DIR="${1:?usage: launch_8x910b3.sh MODEL_DIR [SGLANG_PYTHON_DIR]}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SGLANG_PYTHON_DIR="${2:-$(python -c 'import sglang, os; print(os.path.join(os.path.dirname(os.path.dirname(sglang.__file__)), "python"))')}"

export ASCEND_RT_VISIBLE_DEVICES=0,1,2,3,4,5,6,7
export SGLANG_NPU_DSV4_ON_DEVICE_PREPROCESS=1

python -m sglang.launch_server \
    --model-path "$MODEL_DIR" \
    --attention-backend dsv4 \
    --mm-attention-backend ascend_attn \
    --enable-multimodal \
    --tp-size 8 \
    --moe-a2a-backend deepep \
    --host 0.0.0.0 --port 30000 &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true' EXIT

echo "[launch] waiting for server readiness..."
for _ in $(seq 1 120); do
    if curl -sf http://127.0.0.1:30000/health >/dev/null 2>&1; then
        echo "[launch] server ready"
        break
    fi
    sleep 5
done

# Full Opt-3 benchmark: RC1 + preprocess + real 32L ViT/Aligner + routing + graph checks.
python "$SCRIPT_DIR/../scripts/eval_dsv4_flash_vision_8x910b3.py" \
    --sglang-python-dir "$SGLANG_PYTHON_DIR" \
    --model-dir "$MODEL_DIR" \
    --output report_opt3.json \
    --mode opt3