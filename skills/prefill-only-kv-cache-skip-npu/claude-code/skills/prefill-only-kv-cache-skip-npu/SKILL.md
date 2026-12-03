---
name: prefill-only-kv-cache-skip-npu
description: Adapting --prefill-only-disable-kv-cache to the Ascend NPU attention backend in SGLang. Covers the no-op KV pool wiring, the raw-K/V prefill attention path (fused-infer-attention TND), startup-time rejection of unsupported combinations, and the on-device verification recipe (accuracy parity, free-memory delta, constant-pace throughput). Use when porting a CUDA-attention-only feature to the Ascend backend or when an embedding/prefill-only workload needs the KV pool removed on NPU.
---

# Prefill-only KV-cache skip on the Ascend NPU backend

Adapt `--prefill-only-disable-kv-cache` (upstream sgl-project/sglang#23675) to
`AscendAttnBackend`. The GPU path skips `set_kv_buffer` and runs
`flash_attn_varlen_func` over raw K/V while `NoOpMHATokenToKVPool` replaces
the pool with per-layer placeholders. On NPU none of that worked: the flag
gate rejected the `ascend` backend and `forward_extend` always staged K/V
through the paged pool.

## When to use

- Porting the flag (or any "no pool in prefill" feature) to the Ascend backend.
- Serving embedding models on NPU where every GB of device memory matters.
- Any feature that changes which KV-pool class gets constructed per backend.

## The six touch points

1. **Flag gate** — `handle_prefill_only_disable_kv_cache()`
   (`python/sglang/srt/arg_groups/kv_cache_hook.py`): add `ascend` to the
   accepted prefill backends. The upstream validator already enforces the
   structural preconditions — it rejects the flag unless embedding mode,
   `--chunked-prefill-size=-1` and `--disable-radix-cache` are set, and it
   rejects attn-CP prefill, HiSparse, and quantized `--kv-cache-dtype`
   combinations — so do not re-implement those.
2. **Pool family** — the NPU pool builder
   (`kv_cache_configurator.py`, `_build_ascend_mha_kv_pool`): when the flag
   is on, select the platform-neutral `NoOpMHATokenToKVPool`; only pass the
   NPU-only `modelslim_cache_layout` kwarg to `NPUMHATokenToKVPool` (the
   no-op base class does not take it). Existing guard rails (the
   "expected NoOpMHATokenToKVPool but the runtime pool is ..." RuntimeError) already cover
   pool families the flag cannot serve.
3. **Skip attention path** — add `_forward_extend_no_kv_cache()` to
   `ascend_backend.py` and dispatch from `forward_extend()` when the skip
   mode is active. It must handle causal masking, variable-length batches,
   GQA, and the padded tail; see the operator note below.
4. **Startup guards** — three combinations still boot and then fail on the
   first request, so reject them in `AscendAttnBackend.__init__` with a
   clear `ValueError`: MLA models, a present `modelslim_cache_layout`
   (quantized KV), and `attn_dcp_size > 1`. Fail at startup, not on
   request 1.
5. **Regression surface** — flag-off behavior is untouched by construction:
   every new branch is behind `self.prefill_only_skip_kv_cache`, and the
   pool class only changes when the flag is on.
6. **Flag help text** — `python/sglang/srt/arg_groups/fields/schedule.py`
   documents this flag as "FA prefill backend only"; sync the help string
   with the now-supported surface (FA backends on CUDA, the `ascend`
   backend on NPU, plus the exact preconditions) or reviewers will flag
   the docs/code mismatch.

## Operator selection (why FIA TND, not prompt-flash-attention)

The issue suggests `torch.ops.npu.npu_prompt_flash_attention` or
`F.scaled_dot_product_attention`. We chose the repo's
`fused_infer_attention_score` wrapper (sgl_kernel_npu) with
`input_layout="TND"` over the raw (unpaged) K/V:

- The repo already uses this exact invocation for raw-K/V attention in the
  GLM-4.7-Flash branch of the same file — precedent, tested shapes, known
  op semantics (`sparse_mode=3` causal, `atten_mask` bool, per-sequence
  `actual_seq_lengths`).
- TND layout consumes `cu_seqlens` directly, which handles variable-length
  batches and drops the padded tail by construction (padded rows beyond
  `actual_seq_lengths` are not attended), covering the graph-capture tail
  concern without extra masking math.
- GQA is expressed directly in the op signature (`num_heads` vs
  `num_key_value_heads`).
- A TND-capability gate (`_can_use_tnd`: head dims 128/192/256 or qk 192 /
  v 128) plus a per-sequence causal-mask capacity guard turn unsupported
  shapes into explicit errors instead of silent garbage. The mask guard
  bounds each sequence's length (2048 mask rows by default), not the batch
  total — a batch may exceed 2048 tokens as long as every sequence in it
  stays within the limit.

Verification parity: with the same sgl-kernel-npu impl stack, the skip path
(raw K/V TND) reproduced the full-pool paged path bit-for-bit on embedding
outputs (cosine 1.000000 on three prompts, 1024-dim), so the operator swap
is validated end-to-end, not just unit-level.

## Verification recipe (Atlas A3, CANN 9.2.1, torch_npu 2.8.0.post4)

- **Accuracy**: same prompts through flag-on and flag-off servers; require
  cosine > 0.999 and max |diff| < 1e-4 per embedding.
- **Free device memory**: read the scheduler log field `avail mem=` logged
  after pool allocation — this is the same field the upstream reference
  quotes (46.8 GB vs 135.7 GB on H200). Measured on Atlas A3
  (Qwen3-Embedding-0.6B BF16): 59.27 GB with the flag vs 48.14 GB without
  (11.1 GB freed). The flag-on startup log must also
  contain `KV Cache skipped (no-op pool). ... physical K/V size: ~NN KB
  placeholder`; if you don't see it, check the log level is INFO.
- **Throughput**: constant pace (RPS=45, 1 item/req, 60 s windows, mean of
  3 runs) against `/generate`. On a 0.6B embedding model a single NPU
  device saturates the offered RPS in both configs (45.02 vs 45.02
  items/s in our Atlas A3 runs) — on NPU the measurable
  effect of the flag is memory, not speed, unlike the H200 numbers where
  the server was the bottleneck.
- **Negative tests**: unsupported configs must fail at startup; see
  `test/registered/ascend/test_prefill_only_disable_kv_cache.py`.

## Pitfalls found on real hardware

- `NoOpMHATokenToKVPool` builds pointer tables with `torch.uint64` and
  `torch.cat`s them; NPU `aclnnCat` does not implement `DT_UINT64`
  (aclnn error 161002). Use `int64` — data pointers fit.
- A shared NPU container pip-upgrade silently bumps `torch` and breaks the
  `torch_npu` ABI. Pin `torch==<installed>` before installing anything, or
  verify with `pip list | grep ^torch` right after.
- Overwriting `PYTHONPATH` in a launch script (any `export PYTHONPATH=...`
  that drops the old value) discards the CANN paths injected by
  `set_env.sh`; children then die with `No module named acl`.
  Always append instead: `export PYTHONPATH=new:$PYTHONPATH`.
- sglang's triton wrapper layer registers `"auto"` impls that resolve to
  triton kernels; on NPU-only hosts without a working triton-ascend tool
  chain, make `auto` prefer `torch_native` (falling back to triton when torch_native is not registered) so
  pure-torch paths still run.
- The no-op pool log line is emitted at INFO; an `Engine(log_level=...)`
  or server default that filters INFO hides the placeholder evidence you
  need for acceptance.

## References

- Task issue: Ascend/sglang#1413
- NPU adaptation PR: sgl-project/sglang#54932
- Upstream feature: sgl-project/sglang#23675
- NPU pool builder: `python/sglang/srt/mem_cache/kv_cache_configurator.py`
- Ascend attention backend:
  `python/sglang/srt/hardware_backend/npu/attention/ascend_backend.py`
- Structural validator:
  `python/sglang/srt/arg_groups/kv_cache_hook.py`
  (`validate_prefill_only_disable_kv_cache_args`)
