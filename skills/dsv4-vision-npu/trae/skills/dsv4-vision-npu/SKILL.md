---
name: dsv4-vision-npu
description: Adapt, configure, troubleshoot, and benchmark DeepSeek-V4-Flash-Vision-Exp (model_type="deepseek_v4", vision_n_layers=32, image token 129264) on 8x Ascend 910B3 (A2) and A3 NPUs with SGLang. Invoke when the user asks about DSv4/DSv4.1 vision multimodal serving on Ascend, NPU image preprocessing (Opt-1), ViT packed TND batching / MoE vision routing / prefill NPUGraph (Opt-2/Opt-3), ascend_attn multimodal attention, or running the 8x910B3 vision eval harness.
user-invocable: true
---

# DSv4-Flash Vision on Ascend NPU

Workflow for bringing up and validating `DeepSeek-V4-Flash-Vision-Exp` multimodal inference
on 8x Ascend 910B3 (A2) / A3 with SGLang. All findings below were verified empirically on
real 8x910B3 hardware; see [references/architecture_and_pitfalls.md](references/architecture_and_pitfalls.md)
for the full trap list and numbers.

## Key source files (sglang repo)

- `python/sglang/srt/hardware_backend/npu/dsv4/dsv4_vision.py` — Opt-1 on-device preprocess
  (`prepare_image_npu` -> `(pix, plan, lh, lw)` 4-tuple, `materialize_image_npu(pix_npu, plan)`).
- `python/sglang/srt/models/deepseek_v41_vit.py` — 32-layer `ViT` (`forward_packed(patches, grids)`
  TND packed attention), `Aligner`, `VisionSdpaAttention`.
- `python/sglang/srt/configs/deepseek_v4.py` — `DeepSeekV4Config`, `has_dsv4_vision`.
- `python/sglang/srt/multimodal/dsv41/vl_routing.py` — `vision_topk` (image-token bias routing).
- `python/sglang/srt/models/deepseek_v2.py` — `DeepseekV2MoE.forward_deepep` /
  `op_select_experts` with `use_vision_topk`.
- `python/sglang/srt/model_executor/runner/prefill_cuda_graph_runner.py` — `is_dsv41_model` flag.
- `python/sglang/srt/layers/quantization/modelslim/modelslim.py` — `npu_wrapper_rmsnorm_init`
  (`force_native=True` keeps RMSNorm bias-free fp32).
- `python/sglang/srt/parser/deepseek_recipe_renderer.py` — `DeepSeekRecipe.encode(body, image_urls=...)`.

## Workflow

### Step 1 — Topology & config sanity (RC1)

1. Construct `DeepSeekV4Config(**config_json)` DIRECTLY — do not hand-fill defaults
   (transformers 5.x strips `default_factory`; see pitfalls doc).
2. Assert `has_dsv4_vision(cfg) is True` (`vision_n_layers=32 > 0`, not `language_model_only`).
3. `resolve_chat_encoding_spec(hf_config=cfg, tokenizer=tok) == "dsv41"`; use the `dsv41`
   recipe, NOT `dsv4` (only `dsv41` preserves image URLs).
4. `DeepSeekRecipe.from_hf_tokenizer("dsv41", tok).encode({"messages": ..., "thinking": False},
   image_urls=urls)` must emit image token `129264` and fill `urls` (len 1 per image).

### Step 2 — Launch the server

Use [templates/launch_8x910b3.sh](templates/launch_8x910b3.sh):
`--attention-backend dsv4 --mm-attention-backend ascend_attn --enable-multimodal
--tp-size 8 --moe-a2a-backend deepep` plus `SGLANG_NPU_DSV4_ON_DEVICE_PREPROCESS=1`.
`ascend_attn` (`npu_fused_infer_attention_score`) requires bf16/fp16; NPU `sdpa` runs fp32.

### Step 3 — Benchmark & parity harness

Run `scripts/eval_dsv4_flash_vision_8x910b3.py` (modes: `r0` baseline, `opt1` preprocess,
`opt2` + packed ViT / DeepEP-TBO routing / chunked prefill / NPUGraph, `opt3` full):

```bash
python scripts/eval_dsv4_flash_vision_8x910b3.py \
    --sglang-python-dir /path/to/sglang/python \
    --model-dir /path/to/DeepSeek-V4-Flash-Vision-Exp \
    --output report_opt3.json --mode opt3
```

Phases and gates (exit code 0 = pass):
- RC1 topology; Phase 1 preprocess: atol <= 0.02 (PIL uint8 vs fp32 bicubic ~2 ULP),
  cosine >= 0.9995; expect ~4.75x E2E / ~59.98x device speedup (measured max_abs_diff 0.015625, cosine >= 0.999999).
- Phase 2 real 32L ViT+Aligner from `model-00001-of-00048.safetensors`: matched fp32
  `rel_l2 <= 0.005` & `cosine >= 0.9999`; 5-seed bf16 mean `vit_cosine >= 0.995`,
  `aligner_cosine >= 0.998`; packed bf16 cosine >= 0.995, packed fp32 cosine >= 0.9999,
  packed speedup > 1.0 (~3.75x ViT / ~3.54x ViT+Aligner on 4 heterogeneous images).
- Phase 3 `vision_topk` CPU vs NPU: routing mismatch == 0 across all seeds.
- Phase 4 (opt2/opt3): real `forward_deepep`/`op_select_experts` routing mismatch == 0;
  chunked prefill max diff <= 0.01; NPUGraph replay max diff <= 0.001;
  modelslim `force_native` bias guard OK.

### Step 4 — Troubleshoot

Match the symptom against the pitfalls table in
[references/architecture_and_pitfalls.md](references/architecture_and_pitfalls.md)
(config stripping, premature kernel import, recipe URL loss, dtype drift, TND cu_seqlens,
mock attribute crashes). Re-run the failing phase only via `--mode` to isolate.

## Rules

- Never compare bf16 NPU output against fp32 CPU with a same-dtype gate: 32 layers of
  bf16 accumulation drift (~0.9977 mean cosine) is quantization noise, not a bug.
  Always add a matched-fp32 run (NPU sdpa) for architectural parity.
- Build ViT under `torch.set_default_dtype(torch.bfloat16)` + `.to(device)` WITHOUT a
  blanket `dtype=` cast, so fp32 `RMSNorm(weight_dtype=torch.float32, force_native=True)`
  weights survive (ModelRunner semantics).
- Do not fake passes: missing `torch.npu.NPUGraph` or any failed check must record an
  error and fail the report.
