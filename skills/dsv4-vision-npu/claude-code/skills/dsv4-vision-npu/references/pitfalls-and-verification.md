# Pitfalls and verification

Draft adaptation of DeepSeek-V4-Flash-Vision-Exp on Ascend NPU. Every item below is a behavior the CPU/mock tests lock in. None of the commands print or require a fabricated MMMU score or throughput number.

## Pitfalls that already broke a naive port

1. **Config defaults.** Flash-Vision-Exp sets `vision_n_layers` (32) and omits `image_token_id`. A text-only alias that leaves both unset makes `ModelConfig` stay text-only, and Engram/MoE never see token `129264`. Default `vision_n_layers=0` and `image_token_id=129264` on `_DeepseekV4ConfigAlias`. An explicit `image_token_id=None` is the same as an omitted field and must fall back to `129264`; an explicit id, including `0`, is kept. `language_model_only=True` must still disable the tower.

2. **Bicubic kernel.** Pillow `BICUBIC` and `F.interpolate(..., antialias=True)` use a separable antialiased Keys cubic with `a=-0.5`, width resized before height, each pass rounded and clamped to uint8, pad value 127. A stock cubic with `a=-0.75` disagrees with the GPU reference by more than the `0.015` bfloat16 tolerance used in the unit test. Identity resize must be exact (`max_abs == 0`). Build the 1D taps on CPU and copy them to the image device once. `ksize` must not come from `.item()` on an NPU tensor.

3. **Cross-image attention on the SDPA fallback.** `VisionSdpaAttention` splits a packed sequence only when `flatten_batch=True` and `cu_seqlens` is passed. `VisionAscendAttention` and the GPU backends prefer `forward_metadata` and, on NPU, `actual_seq_lengths_cpu`, which keeps the per-block path at zero `cu_seqlens.to("cpu")` copies. Pass both arguments. A packed forward of images with lengths 4, 6, and 8 must match three single-image forwards, and editing the middle image must leave outputs 0 and 2 unchanged. A length-1 image stays shaped `(1, vision_dim)`: `.squeeze(0)` drops the batch axis and must not collapse the token axis. Ascend metadata for that image is `actual_seq_lengths=[1]`, and a pack of lengths 1 and 3 is `[1, 4]`.

4. **Zero-D2H packed TND.** `pack_dsv4_vision_inputs` returns CPU int32 `cu_seqlens` shaped `[0, len0, len0+len1, ...]` and `actual_seq_lengths_cpu == cu_seqlens[1:].tolist()`. Ascend FIA is called with `input_layout="TND"` and those cumulative ends. Reject empty batches, length mismatches, bool/float/non-positive grids such as `(0, 4)` and `(-2, -2)`, token-count mismatches, and mixed devices before the shape product is trusted (`True` is an `Integral` but is not a plan int).

5. **Vision MoE and TBO.** `_v41_vision_a2a_supported` on NPU accepts `none`, `deepep`, `ascend_ops`, and `ascend_fuseep`, and rejects `megamoe` and `mooncake`. CUDA accepts `none` and `megamoe`. `vision_topk` applies `e_score_correction_bias_vl` on `image_token_id` (default `129264` when omitted or `None`) and the text bias elsewhere. `DeepseekV4Model._can_run_tbo` returns false when `late_layer_vl_routing` is set, because the TBO loop does not forward `input_ids_global`.

6. **Checkpoint tensors.** A text-only load (`self.vision is None`) must skip `vision.*`, `aligner.*`, `image_*`, and `.gate.e_score_correction_bias_vl`. A vision load still skips the unused `image_pad` tensor and must copy `vision.*`, `aligner.*`, `image_start`, `image_end`, and `image_newline` onto the live parameters. Do not drop real tower weights in that second case.

7. **CP stream and graph replay.** `postprocess_cp_output` must take `torch.npu.current_stream()` when `_is_npu` is true. Prefill graph replay copies `prepared_ids` only when `is_dsv41_model` or `getattr(self, "has_dsv4_vision", False)`. A runner built with `__new__` that never set the attribute must not raise and must not copy.

## CPU unit test

From the SGLang repo, with the unit-test virtualenv and the vendored extra deps:

```bash
PYTHONDONTWRITEBYTECODE=1 \
PYTHONPATH="$REPO/python:$ARTIFACTS/extra_deps" \
"$VENV/bin/pytest" -v test/registered/unit/npu/models/test_npu_deepseek_v4_vision.py
```

Lint the new Python files with default Ruff and `ruff format --check`. On already-edited sources, limit Ruff to `F401,F821,F823,UP037`. Do not run `ruff check --fix` on those existing files.

The suite must stay on CPU. Patch `torch_npu` and `_is_npu` inside the test and restore them with `unittest.mock.patch` / `addCleanup`. Do not insert modules into `sys.modules` at import time.

## Hardware smoke (no metrics)

On a physical 8x910B3 / Atlas 800T A3 node:

```bash
python3 -m sglang.launch_server \
    --model-path "${SGLANG_TEST_MODEL:-/root/.cache/modelscope/hub/models/deepseek-ai/DeepSeek-V4-Flash-Vision-Exp}" \
    --device npu \
    --attention-backend dsv4 \
    --moe-a2a-backend deepep --deepep-mode auto \
    --tp-size 8 --attn-dp-size 8 \
    --trust-remote-code \
    --enable-multimodal \
    --quantization modelslim \
    --dtype bfloat16
```

Point the nightly test at that server, or let the test launch it:

```bash
export SGLANG_TEST_BASE_URL=http://127.0.0.1:30000
export SGLANG_TEST_MODEL=/root/.cache/modelscope/hub/models/deepseek-ai/DeepSeek-V4-Flash-Vision-Exp
python3 -m pytest -v test/registered/npu/vlm_models/test_npu_deepseek_v4_flash_vision.py
```

The test covers one image, several images plus a long text prefix, and concurrent requests that change the text so image embeddings can be reused. It asserts color words in the reply. It does not assert MMMU accuracy or tokens/s.

Record MMMU and performance only after that hardware run. Leave the support-matrix row as `experimental` and the tutorial status as pending until then.
