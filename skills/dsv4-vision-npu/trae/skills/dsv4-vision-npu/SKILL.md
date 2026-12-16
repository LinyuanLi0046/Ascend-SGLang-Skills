---
name: dsv4-vision-npu
description: Adapt DeepSeek-V4-Flash-Vision-Exp to SGLang on Ascend NPU. Use when changing vision_n_layers, image_token_id 129264, NPU bicubic preprocess, packed ViT attention, vision MoE top-k, TBO, image_pad weight skipping, or the 8x910B3 launch flags.
---

# DeepSeek-V4-Flash-Vision on Ascend NPU

Use this skill when porting or reviewing `deepseek-ai/DeepSeek-V4-Flash-Vision-Exp` in SGLang for Ascend. The draft is verified by CPU and mock unit tests. Physical 8x910B3 / Atlas 800T A3 MMMU accuracy and throughput numbers are not available. Do not invent them.

Longer checks live in `references/pitfalls-and-verification.md` next to the Claude Code copy of this skill.

## Config defaults

- Text-only `deepseek_v4` configs omit the vision fields. `_DeepseekV4ConfigAlias` defaults `vision_n_layers` to `0` and `image_token_id` to `129264`.
- `has_deepseek_v4_vision` is true only for `model_type` `deepseek_v4` or `deepseek_v41` with `vision_n_layers > 0`. `0`, `None`, negatives, other model types, and a missing attribute are text-only.
- `language_model_only=True` forces `_has_dsv4_vision` false and `_engram_image_token_id` to `None`, and `ModelConfig` clears the multimodal flags.
- With `vision_n_layers=32`, `ModelConfig` sets `is_multimodal` and `is_image_understandable_model`.
- Prompt hash ids `>= 1_000_000` remap to `image_token_id`, or `129264` when that field is omitted or `None`. An explicit id, including `0`, is kept. Reject a request that passes both `input_embeds` and image inputs.

## Image preprocess

- Match Pillow BICUBIC: separable antialiased Keys cubic with `a=-0.5`. The unfiltered `a=-0.75` kernel does not match `F.interpolate(..., antialias=True)`.
- Build the 1D bicubic taps on CPU and copy them to the image device once. Do not call `.item()` on the NPU tensor; that syncs the device.
- Resize width, then height. Round and clamp each pass to uint8. Pad with 127. Output is bfloat16 `(n_vit_h * n_vit_w, 3, patch, patch)`.
- `materialize_image_gpu` calls `materialize_image_npu` when `pixels.device.type == "npu"`. CPU pixels stay on `F.interpolate`.
- Reject non-`(3, H, W)` pixels, non-positive canvas or resize sizes, bool or float plan fields, negative offsets, sizes not divisible by `patch_size`, and a resize window that leaves the canvas.
- `DeepseekV41ImageProcessor` uses `image_token_id`, or `129264` when the field is omitted or `None`. `keep_mm_features_on_device` targets `"npu"` when `is_npu()` or `server_args.device == "npu"`, otherwise `"cuda"`.

## Packed vision attention

- `VisionAscendAttention` reads `forward_metadata.actual_seq_lengths_cpu`. Packing must publish that list from CPU `cu_seqlens` so the four (or N) blocks do not call `cu_seqlens.to("cpu")`.
- `VisionSdpaAttention` ignores `forward_metadata` and splits with `cu_seqlens` only when `flatten_batch=True`. The DSV4 vision `Attention` must set `flatten_batch=True` and pass both `cu_seqlens` and `forward_metadata`.
- `forward_packed([p1, p2, p3], grids)` must match the three single-image forwards. Changing `p2` must not change outputs 0 or 2.
- `get_image_feature` uses `self.vision(...)` for one image or when `forward_packed` is missing, and `forward_packed` once for several images when the method exists. An empty item list returns `[]`.

## MoE, graphs, and weights

- NPU vision all-to-all allows `none`, `deepep`, `ascend_ops`, and `ascend_fuseep`. It rejects `megamoe` and `mooncake`. CUDA allows `none` and `megamoe`.
- `DeepseekV4Model._can_run_tbo` returns false when `late_layer_vl_routing` is set. The TBO layer loop does not forward `input_ids_global`.
- `use_vision_topk` selects `e_score_correction_bias_vl` on `image_token_id` (default `129264` when the field is omitted or `None`) and `e_score_correction_bias` on text. Empty logits return `empty_topk_output`. `input_ids` shorter than the logits raise `ValueError`.
- `postprocess_cp_output` uses `torch.npu.current_stream()` on NPU and `torch.cuda.current_stream()` otherwise.
- Prefill CUDA-graph replay copies `prepared_ids` when `is_dsv41_model` or `has_dsv4_vision`. A runner that lacks `has_dsv4_vision` must stay safe via `getattr`.
- With `self.vision is None`, skip `vision.*`, `aligner.*`, `image_*`, and `.gate.e_score_correction_bias_vl`. With a tower, still skip the unused `image_pad` tensor.

## Launch flags

Recommended draft command for 8x910B3 / Atlas 800T A3. Hardware accuracy and tokens/s are pending:

```bash
python3 -m sglang.launch_server \
    --model-path /root/.cache/modelscope/hub/models/deepseek-ai/DeepSeek-V4-Flash-Vision-Exp \
    --device npu \
    --attention-backend dsv4 \
    --moe-a2a-backend deepep --deepep-mode auto \
    --tp-size 8 --attn-dp-size 8 \
    --trust-remote-code \
    --enable-multimodal \
    --quantization modelslim \
    --dtype bfloat16
```

## Tests

- CPU: `test/registered/unit/npu/models/test_npu_deepseek_v4_vision.py` (`register_cpu_ci`, suite `base-a-test-cpu`).
- Nightly NPU smoke, no hardcoded metrics: `test/registered/npu/vlm_models/test_npu_deepseek_v4_flash_vision.py` (`register_npu_ci`, suite `full-test-8-npu-a3`). Set `SGLANG_TEST_MODEL` and `SGLANG_TEST_BASE_URL` when the server is already up.
