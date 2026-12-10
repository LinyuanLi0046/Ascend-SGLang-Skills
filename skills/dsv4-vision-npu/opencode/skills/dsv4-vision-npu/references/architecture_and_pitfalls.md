# DSv4-Flash Vision on 8x910B3 — Architecture Notes & Empirical Pitfalls

All items verified on real 8x Ascend 910B3 (A2) with the eval harness
(`scripts/eval_dsv4_flash_vision_8x910b3.py`, modes r0/opt1/opt2/opt3).

## 1. transformers 5.27.0 config construction

- `PretrainedConfig` in transformers 5.x strips dataclass-style `default_factory`
  fields and passes leftovers through `__post_init__(self, **kwargs)`.
- Construct `DeepSeekV4Config(**config_json)` DIRECTLY from the model's `config.json`.
  Do NOT hand-fill missing defaults as a workaround — the class handles them; manual
  filling masks real topology bugs and breaks `has_dsv4_vision`.
- `has_dsv4_vision(cfg)` requires `model_type in ("deepseek_v4", "deepseek_v41")`,
  `vision_n_layers > 0` (=32 for this model), and not `language_model_only`.

## 2. Lazy `has_dsv4_vision` import in `hf_transformers/processor.py`

Importing NPU kernel-backed modules at processor import time triggers premature
`sgl_kernel_npu` loading before the shim/backend is ready. Keep the
`has_dsv4_vision` import lazy (inside the function). For CPU-only eval, stub via
`sglang.test.ascend.test_ascend_utils.maybe_stub_modules("sgl_kernel_npu", modules=...)`
BEFORE any `sglang.srt.configs` / `models` import; norm shim returns
`(npu_rms_norm(x, w, eps)[0],)` and add-norm `(res[0], None, res[-1])`.

## 3. `dsv4` vs `dsv41` DeepSeekRecipe image URL preservation

- Only the `dsv41` chat encoding spec preserves image URLs. Verify
  `resolve_chat_encoding_spec(hf_config=cfg, tokenizer=tok) == "dsv41"`.
- API: `DeepSeekRecipe.encode(body, *, task=None, effort_budget=None, image_urls=None)
  -> list[int]`. There is NO `.render()`. Pass `image_urls=[]` and check it is filled
  (len 1 per image) and that ids contain image token `129264`.

## 4. Opt-1 on-device NPU preprocessing

- Enable with `SGLANG_NPU_DSV4_ON_DEVICE_PREPROCESS=1`.
- `prepare_image_npu(img, vit_args)` returns a 4-tuple `(pix, plan, lh, lw)`;
  `materialize_image_npu(pix.to("npu:0"), plan)` produces patches.
- Measured (Opt-3): **4.75x end-to-end** (25.08 ms -> 5.62 ms), **59.98x on-device compute** (0.42 ms) speedup vs CPU PIL.
- Tolerance: PIL resizes through uint8 intermediates while the NPU path does
  continuous fp32 bicubic before the bf16 cast → up to ~2 uint8 steps in [-1, 1]
  (0.0156–0.0159 on uniform RGB noise). Gate atol <= 0.02 (strict 1.5-ULP bound
  0.01171875 recorded separately as `preprocess_strict_1_5_ulp_ok`);
  cosine >= 0.999999 (harness gate >= 0.9995).

## 5. `ViT.forward_packed` TND & VisionSdpaAttention traps

- `forward_packed(patches, grids)` takes CONCATENATED patches plus per-image
  `(n_h, n_w)` grids; it builds `cu_seqlens` internally. Measured 4-heterogeneous-image
  speedup **3.75x** ViT-only (325.18 ms -> 86.76 ms; **3.54x** ViT+Aligner E2E).
- Never concatenate heterogeneous images into one `n_h=sum, n_w=max` forward — grids
  differ; use per-image sequential calls or `forward_packed`.
- `VisionSdpaAttention` with `flatten_batch=True` REQUIRES matching `cu_seqlens`
  metadata; wrong metadata silently mixes tokens across images.
- Peak multi-image memory scales with total packed tokens (e.g. 4170 tokens for the
  4-image mix) — size headroom for the packed activation, not the largest single image.
- Packed-vs-sequential bf16 cosine over 32 layers is ~0.9984 (GEMM tiling + TND
  accumulation noise). Gate bf16 >= 0.995; matched fp32 (NPU sdpa) >= 0.9999.

## 6. MoE routing, prefill graph, ModelSlim

- `DeepseekV2MoE.forward_deepep(..., use_vision_topk=True)` and `op_select_experts`
  (auto-enabled when `gate.e_score_correction_bias_vl` exists and not hash MoE) call
  `vision_topk(self, router_logits, input_ids)`. Image rows (`input_ids == 129264`)
  use `bias_vl`, text rows use the normal bias. CPU vs NPU mismatch = 0 across seeds —
  but bias tensors must live on the SAME device as logits (`torch.where` at
  vl_routing.py:97 crashes otherwise).
- When mocking MoE for tests, mock ONLY boilerplate (`gate`, `experts`,
  `shared_experts`, `_forward_shared_experts`, `forward_batch`) and run the REAL
  methods; `topk_config` must be a real `TopKConfig` (properties like
  `num_shared_topk_slots` and fields like `fused_shared_experts_scaling_factor` are
  read by `_post_process_topk_ids`).
- `prefill_cuda_graph_runner.is_dsv41_model = model_type == "deepseek_v41" or
  has_dsv4_vision(hf_cfg)` — gates copying live `input_ids` into the static graph
  buffer on replay (vision bias routing needs them).
- `modelslim.npu_wrapper_rmsnorm_init`: `force_native=True` MUST keep `bias is None`
  (ViT fp32 native RMSNorm); the quantized path adds a zero bias Parameter for
  w8a8_int8. Verified both branches.
- `torch.npu.NPUGraph()` + `with torch.npu.graph(g):` capture/replay on static buffers:
  replay vs eager max diff = 0.0. If NPUGraph is missing, record an error — never fake.
- Chunked prefill parity: chunk1 attending to cached chunk0 K/V needs an explicit
  prefix causal mask `torch.tril(ones(T1, T0+T1, bool), diagonal=T0)`; omitting it
  makes chunk1 bidirectional and diverges from the full causal pass.

## 7. Real 32L ViT evaluation checklist

1. `init_distributed_environment(world_size=1, rank=0, backend="gloo")` +
   `initialize_model_parallel(backend="gloo")` under
   `override_server_args(device="cpu", mm_attention_backend="sdpa")`.
2. Load `vision.*` / `aligner.*` from `model-00001-of-00048.safetensors` through
   `remap_weight_name_to_dpsk_hf_format`, `strict=True`, casting each tensor to the
   target parameter's constructed dtype (fp32 RMSNorm survives).
3. Build bf16 models under `torch.set_default_dtype(torch.bfloat16)` (try/finally
   restore) and `.to(device)` WITHOUT `dtype=` — mirrors ModelRunner init.
4. NPU bf16 runs under `mm_attention_backend="ascend_attn"`
   (`npu_fused_infer_attention_score` needs bf16/fp16); NPU fp32 under `"sdpa"`.
5. Gates: matched fp32 `rel_l2 <= 0.005` (measured ~5e-6) & `cosine >= 0.9999`;
   5-seed bf16 mean `vit_cosine >= 0.995` (measured 0.997665, min 0.995826),
   `aligner_cosine >= 0.998` (measured 0.998965). Mixed bf16-vs-fp32 cosine
   (~0.9940) is logged as `vit_bf16_vs_fp32_*`, never gated at same-dtype thresholds.
