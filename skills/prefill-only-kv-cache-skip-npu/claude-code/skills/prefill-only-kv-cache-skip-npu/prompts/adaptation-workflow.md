# Effective prompts for the prefill-only KV-cache-skip NPU adaptation

Prompts that worked well when driving the adaptation with an AI coding
agent on a real Atlas A3 host (CANN 9.2.1 / torch_npu 2.8.0.post4). Keep
them close to this shape; they encode the order that avoids rework.

## 1. Locate the exact dispatch point before writing any code

```
In the Ascend SGLang tree, find where AscendAttnBackend.forward_extend
decides between attention paths. Show the surrounding code and the exact
line numbers for: (a) where prefill_only_skip_kv_cache would need to
dispatch, (b) how the FA backend's fa_skip_kv_cache branch dispatches for
comparison, (c) every place a KV-pool class is constructed for NPU.
Do not modify anything yet.
```

Why: the pool-construction call site is not where a reader expects it
(it is in the configurator, behind a platform dispatch), and patching the
wrong copy of a mirrored file wastes a full rebuild cycle.

## 2. Demand precedent reuse over new operator calls

```
Before proposing a new attention operator invocation, list every existing
call site in this file that runs attention over raw (unpaged) K/V and
which op/layout each uses. Prefer mirroring an in-repo precedent.
```

Why: the GLM-4.7-Flash branch already had a working raw-K/V TND call with
correct mask/scale/cu_seqlens semantics; mirroring it removed an entire
class of shape/layout bugs.

## 3. Force startup-time failure analysis

```
For each combination the issue asks to reject (MLA, FP8 KV cache, context
parallel, chunked prefill), tell me at which layer it currently fails:
startup validation, backend init, or first request. Anything that fails on
the first request must be lifted to a startup error; say which file and
line each guard goes in.
```

Why: two of the four were already covered by the upstream validator and
two were not; without this accounting you either duplicate checks or miss
them.

## 4. Verification with explicit metric provenance

```
Verify on device: (1) flag-on vs flag-off embedding parity per prompt
(cosine and max abs diff), (2) the scheduler's "avail mem=" value after
pool allocation for both configs, (3) constant-pace RPS=45 60 s windows,
3 runs each, counting completed requests. Print the raw numbers, do not
summarize.
```

Why: asking for the raw numbers (not a verdict) makes the result
auditable and matches the upstream PR's metric format.

## 5. Negative-path acceptance

```
Also verify the acceptance log line exists: the flag-on startup log must
contain "KV Cache skipped (no-op pool)" with a physical K/V size in KB.
If it is missing, first check the log level filter before assuming the
code path is broken.
```

Why: the placeholder evidence is an acceptance criterion, and it is easy
to lose to an INFO-level filter (the offline `Engine` examples often set
`log_level="warning"`).
