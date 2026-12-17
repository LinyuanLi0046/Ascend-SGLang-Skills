---
name: prefill-only-kv-cache-skip-npu
description: Adapt and verify --prefill-only-disable-kv-cache for Ascend NPU embedding workloads in SGLang.
---

# Ascend prefill-only KV cache skip

Use this workflow when adapting an embedding-only SGLang server to skip the physical KV cache on Ascend NPU. The verified host for this change was Huawei Ascend 910B2C with CANN 9.2.1 and torch_npu 2.10.0.post7.

## Preconditions

- Run a plain MHA embedding model with `--is-embedding`.
- Set `--chunked-prefill-size=-1` and `--disable-radix-cache`.
- Use `--attention-backend=ascend` with no context parallelism or HiSparse.
- Keep KV storage non-FP4 and non-FP8.
- Reject MLA, DSA, MiniMax sparse, SWA, hybrid Mamba, and hybrid-linear models during startup.

## Workflow

1. Read the argument validator, pool-family validator, NPU MHA pool builder, and `AscendAttnBackend.forward_extend` before editing. The NPU builder must select `NoOpMHATokenToKVPool` under the resolved schedule flag.
2. Check the no-op pool on NPU. CANN 9.2.1 rejects `torch.cat` for `uint64` tensors, so the no-op pointer tables use `int64` on NPU. Construct `NPUPagedTokenToKVPoolAllocator` with the placeholder pool and confirm the allocator initializes.
3. Dispatch before every KV write or read. The direct path consumes the current raw Q/K/V tensors, validates MHA, self-attention, non-SWA, non-sparse, and non-CP conditions, slices graph-padding tokens, and pads the result with zeros.
4. Prefer raw TND `fused_infer_attention_score` on supported BF16 shapes. Keep `torch_npu.npu_prompt_flash_attention` as a raw-TND fallback and use per-sequence `F.scaled_dot_product_attention` for unsupported shapes, dtypes, slopes, sinks, and CPU-stub tests.
5. Run the NPU attention unit tests, server-argument validation tests, registered embedding E2E, and a sustained HTTP throughput run. Compare free HBM while each server is live.

## Operator selection on CANN 9.2.1

The local 910B2C probe used packed sequence lengths `[20, 17, 35, 23]`, 16 query heads, 4 KV heads, BF16, and head dimension 64.

| Path | Mean operator time | Correctness result |
| --- | ---: | --- |
| Raw TND `fused_infer_attention_score` | 0.093 ms | Max absolute difference 0 against the SDPA fallback in the probe |
| Raw TND `npu_prompt_flash_attention` | 0.432–0.492 ms | Max absolute difference 0 against the SDPA fallback in the probe |
| Per-sequence SDPA fallback | 0.784–0.866 ms | Reference path |

`npu_prompt_flash_attention` supports BF16 TND and GQA on this host. Causal TND requires `sparse_mode=3` and the CANN mask shape of 2048×2048. Bidirectional encoder attention uses `sparse_mode=0` with `atten_mask=None`. FP16 TND is rejected by this CANN build, so it uses SDPA. The raw-TND fused-infer path measured 8.5–9.3× the SDPA fallback speed in this microbenchmark.

For SDPA with ALiBi slopes or attention sinks, CANN requires the additive mask dtype to match the query dtype. The fallback promotes Q/K/V and the mask to FP32 for that optional-bias path, then writes output back in the activation dtype.

## Reproduction commands

```bash
MODEL_PATH=/path/to/Qwen3-Embedding-0.6B
python -m sglang.launch_server \
  --model-path "$MODEL_PATH" \
  --attention-backend ascend \
  --is-embedding \
  --chunked-prefill-size=-1 \
  --disable-radix-cache \
  --prefill-only-disable-kv-cache
```

```bash
SGLANG_PREFILL_ONLY_TEST_MODEL_PATH="$MODEL_PATH" \
  pytest -s -v test/registered/npu/test_npu_prefill_only_disable_kv_cache.py
python ./benchmark_prefill_only.py
```

## Effective prompts

- “Adapt the Ascend MHA pool builder so `--prefill-only-disable-kv-cache` selects a no-op pool, keeps allocator capacity, and rejects unsupported model families before allocation.”
- “Implement raw packed-TND Q/K/V attention before any KV pool access. Preserve causal and encoder-only semantics, GQA, padded graph tails, and a portable SDPA fallback.”
- “On the 910B2C, compare flag-off and flag-on `/v1/embeddings` outputs for variable-length requests. Report min cosine, max absolute difference, top-1 retrieval match, live free HBM, and three 60-second throughput runs.”

## Observed result on the verified host

With Qwen3-Embedding-0.6B and default `--mem-fraction-static` (resolved to `0.594`), free HBM after server startup measured 23.64 GB flag-off and 58.26 GB flag-on. The regular pool allocated 17.25 GB each for K and V. The no-op pool reported `(0, 0)` from `get_kv_size_bytes()` and logged a 14,336 KB placeholder. Three sustained 60-second runs averaged 547.85 items/s flag-off and 537.80 items/s flag-on. Embedding parity measured minimum cosine 0.99999988, maximum absolute difference 0, and matching top-1 retrieval.

The separate high-concurrency E2E smoke run measured 475.42 items/s flag-off and 530.21 items/s flag-on. Treat the longer three-run benchmark as the throughput result for documentation and release notes.

## Verification checklist

- Confirm the server log contains `KV Cache skipped (no-op pool). Logical #tokens: ...`.
- Confirm no-op `get_kv_size_bytes()` returns `(0, 0)` and NPU pointer tables use `int64`.
- Confirm `NPUPagedTokenToKVPoolAllocator` constructs on the no-op pool.
- Confirm the attention unit test exercises raw TND fused-infer, prompt flash attention, SDPA fallback, causal and bidirectional modes, GQA, variable lengths, padded tails, slopes, and sinks.
- Confirm startup rejects missing embedding mode, chunked prefill, missing radix disable, context parallelism, HiSparse, FP8/FP4, MLA/DSA, MiniMax sparse, SWA, and hybrid Mamba.
- Confirm flag-off and flag-on embeddings meet the configured parity threshold and the top-1 retrieval match.
- Record free HBM and three 60-second throughput samples for each flag setting.
- Run `scripts/lint/check_registered_tests.py`, `ruff check`, `ruff format --check`, and `git diff --check`.
