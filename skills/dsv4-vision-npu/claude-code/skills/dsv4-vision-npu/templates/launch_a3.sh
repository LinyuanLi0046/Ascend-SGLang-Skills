#!/usr/bin/env bash
# Recommended 8x Ascend A3 launch for DeepSeek-V4-Flash-Vision-Exp.
set -euo pipefail

export HCCL_OP_EXPANSION_MODE=AIV
export PYTORCH_NPU_ALLOC_CONF=expandable_segments:True
export STREAMS_PER_DEVICE=32
export GLOO_SOCKET_IFNAME="${GLOO_SOCKET_IFNAME:-lo}"
export HCCL_SOCKET_IFNAME="${HCCL_SOCKET_IFNAME:-lo}"
export SGLANG_SET_CPU_AFFINITY=1
export INF_NAN_MODE_FORCE_DISABLE=1
export HCCL_BUFFSIZE=400
export DEEPEP_HCCL_BUFFSIZE=1800
export DEEPEP_NORMAL_COMBINE_ENABLE_LONG_SEQ=1
export DEEPEP_NORMAL_LONG_SEQ_ROUND=16
export DEEPEP_NORMAL_LONG_SEQ_PER_ROUND_TOKENS=2048
export SGLANG_DEEPEP_NUM_MAX_DISPATCH_TOKENS_PER_RANK=150

export SGLANG_OPT_FUSE_WQA_WKV=0
export SGLANG_OPT_BF16_FP32_GEMM_ALGO=torch
export SGLANG_OPT_USE_FUSED_HASH_TOPK=False
export SGLANG_OPT_USE_TILELANG_MHC_PRE=False
export SGLANG_OPT_DEEPGEMM_HC_PRENORM=False
export SGLANG_OPT_USE_TILELANG_MHC_POST=False
export SGLANG_OPT_FP8_WO_A_GEMM=False

source /usr/local/Ascend/ascend-toolkit/latest/set_env.sh
if [[ -f /usr/local/Ascend/nnal/atb/set_env.sh ]]; then
  source /usr/local/Ascend/nnal/atb/set_env.sh
fi
if [[ -f /usr/local/memfabric_hybrid/set_env.sh ]]; then
  source /usr/local/memfabric_hybrid/set_env.sh
fi

export MODEL_PATH="${MODEL_PATH:-${DEEPSEEK_V4_FLASH_VISION_EXP_MODEL_PATH:-/models/DeepSeek-V4-Flash-Vision-Exp}}"

python3 -m sglang.launch_server \
  --model-path "$MODEL_PATH" \
  --served-model-name dsv4-flash-vision \
  --host 0.0.0.0 \
  --port 30000 \
  --device npu \
  --trust-remote-code \
  --attention-backend dsv4 \
  --tp-size 8 \
  --attn-dp-size 8 \
  --enable-dp-lm-head \
  --page-size 128 \
  --moe-a2a-backend deepep \
  --deepep-mode auto \
  --mem-fraction-static 0.83 \
  --max-running-requests 200 \
  --max-prefill-tokens 131072 \
  --chunked-prefill-size 131072 \
  --kv-cache-dtype auto \
  --reasoning-parser deepseek-v4 \
  --enable-metrics \
  --cuda-graph-bs-decode 1 2 4 8 16 25 \
  "$@"
