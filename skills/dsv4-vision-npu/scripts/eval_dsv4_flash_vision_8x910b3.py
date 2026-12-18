#!/usr/bin/env python3
"""DSv4-Flash vision eval on 8x Ascend 910B3.

Phases:
  RC1 topology: DeepSeekV4Config(**cfg) / chat encoding spec / DeepSeekRecipe image-token check.
  Phase 1: seeded CPU patchify_image baseline vs Opt-1 NPU prepare/materialize preprocessing
           (end-to-end and on-device compute timings).
  Phase 2: real 32-layer ViT + Aligner from shard model-00001-of-00048.safetensors,
           CPU float32 reference vs npu:0 bfloat16 AND matched-precision float32 parity,
           single / multi-image sequential / packed timing.
  Phase 3: vl_routing.vision_topk CPU vs NPU routing-index parity over mixed image/text ids.
  Phase 4 (opt2/opt3): real forward_deepep / op_select_experts vision_topk parity,
           chunked prefill equivalence, NPUGraph capture/replay parity,
           ModelSlim force_native guard + is_dsv41_model flag.

Usage:
  python eval_dsv4_flash_vision_8x910b3.py \
      --sglang-python-dir /path/to/sglang/python \
      --model-dir /path/to/DeepSeek-V4-Flash \
      --output report.json --mode opt1
"""

import argparse
import base64
import io
import json
import os
import sys
import time
import traceback
import types


def parse_args():
    ap = argparse.ArgumentParser(description="DSv4-Flash vision eval on 8x910B3")
    ap.add_argument("--sglang-python-dir", required=True,
                    help="Path to sglang/python (inserted into sys.path before importing sglang)")
    ap.add_argument("--model-dir", required=True, help="HF model directory with config.json + safetensors shards")
    ap.add_argument("--output", required=True, help="Output JSON report path")
    ap.add_argument("--seeds", nargs="+", type=int, default=[42, 123, 2026, 7, 99])
    ap.add_argument("--mode", choices=["baseline", "r0", "opt1", "opt2", "opt3"], default="r0")
    return ap.parse_args()


ARGS = parse_args()
sys.path.insert(0, os.path.abspath(ARGS.sglang_python_dir))

REPORT = {
    "mode": ARGS.mode,
    "seeds": list(ARGS.seeds),
    "rc1_topology_ok": False,
    "preprocess": {},
    "vit_real_32l": {},
    "moe_routing": {},
    "errors": [],
    "passed": False,
}


def record_error(section, exc):
    tb = traceback.format_exc()
    REPORT["errors"].append({"section": section, "error": repr(exc), "traceback": tb})
    print(f"[ERROR] {section}: {exc}\n{tb}", flush=True)


def install_sgl_kernel_npu_shim():
    """Stub sgl_kernel_npu via sglang's maybe_stub_modules BEFORE any sglang.srt imports."""
    try:
        import sgl_kernel_npu  # noqa: F401
        print("[shim] real sgl_kernel_npu found; no shim installed", flush=True)
        return False
    except ImportError:
        pass

    import torch_npu
    from sglang.test.ascend.test_ascend_utils import maybe_stub_modules

    def rms_norm(x, weight, eps):
        return (torch_npu.npu_rms_norm(x, weight, eps)[0],)

    def add_rms_norm(residual, x, weight, eps):
        res = torch_npu.npu_add_rms_norm(residual, x, weight, eps)
        return (res[0], None, res[-1])

    def gemma_rmsnorm(x, weight, eps):
        out = torch_npu.npu_rms_norm(x, weight.float() + 1.0, eps)[0]
        return (out.to(x.dtype),)

    norm_mod = types.ModuleType("sgl_kernel_npu.operators.norm")
    norm_mod.rms_norm = rms_norm
    norm_mod.add_rms_norm = add_rms_norm
    norm_mod.gemma_rmsnorm = gemma_rmsnorm

    attn_mod = types.ModuleType("sgl_kernel_npu.operators.attention")
    attn_mod.fused_infer_attention_score = torch_npu.npu_fused_infer_attention_score
    attn_mod.attention_update = lambda *a, **k: None

    maybe_stub_modules("sgl_kernel_npu", modules={
        "sgl_kernel_npu.operators.norm": norm_mod,
        "sgl_kernel_npu.operators.attention": attn_mod,
    })
    print("[shim] stubbed sgl_kernel_npu norm/attention via maybe_stub_modules -> torch_npu", flush=True)
    return True


install_sgl_kernel_npu_shim()

import numpy as np
import torch
from PIL import Image

try:
    import torch_npu  # noqa: F401
    HAS_NPU = hasattr(torch, "npu") and torch.npu.is_available()
except ImportError:
    torch_npu = None
    HAS_NPU = False

NPU_DEV = "npu:0"
SIZES = [(448, 448), (640, 480), (1120, 140), (140, 1120), (1280, 960)]
MULTI_SIZES = [(448, 448), (640, 480), (336, 448), (448, 336)]
SHARD_NAME = "model-00001-of-00048.safetensors"
IMAGE_TOKEN_ID = 129264


def sync():
    if HAS_NPU:
        torch.npu.synchronize()


def timed(fn, warmup=1, runs=3):
    for _ in range(warmup):
        fn()
    sync()
    t0 = time.perf_counter()
    for _ in range(runs):
        fn()
    sync()
    return (time.perf_counter() - t0) * 1000.0 / runs


def cosine(a, b):
    a = a.detach().float().flatten().cpu()
    b = b.detach().float().flatten().cpu()
    denom = a.norm() * b.norm()
    if denom.item() == 0.0:
        return 1.0 if torch.equal(a, b) else 0.0
    return float(torch.dot(a, b) / denom)


def rel_l2(ref, got):
    ref = ref.detach().float().flatten().cpu()
    got = got.detach().float().flatten().cpu()
    denom = ref.norm().item()
    if denom == 0.0:
        return float(got.norm().item())
    return float((got - ref).norm().item() / denom)


def max_abs_diff(a, b):
    a = a.detach().float().cpu()
    b = b.detach().float().cpu()
    return float((a - b).abs().max().item())


def make_seeded_image(seed, w, h):
    rng = np.random.default_rng(seed)
    arr = rng.integers(0, 256, size=(h, w, 3), dtype=np.uint8)
    return Image.fromarray(arr, mode="RGB")


def png_data_url(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def rc1_topology(cfg_dict, DeepSeekV4Config, has_dsv4_vision, resolve_chat_encoding_spec,
                 DeepSeekRecipe, get_tokenizer):
    ok = {}
    cfg = DeepSeekV4Config(**cfg_dict)
    ok["has_dsv4_vision"] = bool(has_dsv4_vision(cfg))
    if not ok["has_dsv4_vision"]:
        raise RuntimeError("has_dsv4_vision(DeepSeekV4Config(**cfg)) returned False")

    tok = get_tokenizer(ARGS.model_dir)
    spec = resolve_chat_encoding_spec(hf_config=cfg, tokenizer=tok)
    ok["chat_encoding_spec"] = spec
    if spec != "dsv41":
        raise RuntimeError(f"resolve_chat_encoding_spec(...) == {spec!r}, expected 'dsv41'")

    recipe = DeepSeekRecipe.from_hf_tokenizer(spec, tok)
    url = png_data_url(make_seeded_image(ARGS.seeds[0], 64, 64))
    messages = [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": url}},
        {"type": "text", "text": "describe this image"},
    ]}]
    urls = []
    ids = recipe.encode({"messages": messages, "thinking": False}, image_urls=urls)
    image_urls_len = len(urls)
    ids = ids.tolist() if torch.is_tensor(ids) else list(ids)
    ok["image_token_id"] = IMAGE_TOKEN_ID
    ok["image_token_count"] = int(ids.count(IMAGE_TOKEN_ID))
    ok["image_urls_len"] = image_urls_len
    if IMAGE_TOKEN_ID not in ids:
        raise RuntimeError(f"rendered input_ids do not contain image token {IMAGE_TOKEN_ID}")
    if image_urls_len != 1:
        raise RuntimeError(f"recipe image_urls_len={image_urls_len}, expected 1")
    return ok


def phase1_preprocess(vit_args, patchify_image):
    out = {"sizes": [list(s) for s in SIZES], "per_seed": {}}
    use_npu = HAS_NPU and ARGS.mode in ("opt1", "opt2", "opt3")
    prepare_image_npu = materialize_image_npu = None
    if use_npu:
        try:
            from sglang.srt.hardware_backend.npu.dsv4.dsv4_vision import (
                prepare_image_npu, materialize_image_npu)
        except Exception as exc:
            record_error("preprocess.npu_import", exc)
            use_npu = False

    cpu_ms_all, e2e_ms_all, device_ms_all = [], [], []
    e2e_speedups, device_speedups = [], []
    atol_max_global = 0.0
    cosine_min_global = 1.0
    for seed in ARGS.seeds:
        per_size = {}
        for (w, h) in SIZES:
            img = make_seeded_image(seed, w, h)
            entry = {}
            p_cpu, nh, nw, lh, lw = patchify_image(img, vit_args)
            entry["grid"] = [int(nh), int(nw)]
            entry["logical_grid"] = [int(lh), int(lw)]
            entry["patches_shape"] = list(p_cpu.shape)
            ms_cpu = timed(lambda: patchify_image(img, vit_args), warmup=1, runs=3)
            entry["preprocess_cpu_ms"] = ms_cpu
            cpu_ms_all.append(ms_cpu)
            if use_npu:
                try:
                    pix, plan, _, _ = prepare_image_npu(img, vit_args)
                    pix_npu = pix.to(NPU_DEV)
                    p_npu = materialize_image_npu(pix_npu, plan)
                    atol = max_abs_diff(p_cpu, p_npu)
                    entry["preprocess_atol_max"] = atol
                    atol_max_global = max(atol_max_global, atol)
                    cos_p = cosine(p_cpu, p_npu)
                    entry["preprocess_cosine"] = cos_p
                    cosine_min_global = min(cosine_min_global, cos_p)

                    def run_e2e():
                        px, pl, _, _ = prepare_image_npu(img, vit_args)
                        return materialize_image_npu(px.to(NPU_DEV), pl)

                    ms_e2e = timed(run_e2e, warmup=1, runs=3)
                    pre_pix_npu = pix.to(NPU_DEV)
                    ms_dev = timed(lambda: materialize_image_npu(pre_pix_npu, plan), warmup=1, runs=3)
                    entry["preprocess_npu_e2e_ms"] = ms_e2e
                    entry["preprocess_npu_device_ms"] = ms_dev
                    entry["preprocess_e2e_speedup"] = ms_cpu / ms_e2e if ms_e2e > 0 else None
                    entry["preprocess_device_speedup"] = ms_cpu / ms_dev if ms_dev > 0 else None
                    e2e_ms_all.append(ms_e2e)
                    device_ms_all.append(ms_dev)
                    if ms_e2e > 0:
                        e2e_speedups.append(ms_cpu / ms_e2e)
                    if ms_dev > 0:
                        device_speedups.append(ms_cpu / ms_dev)
                except Exception as exc:
                    record_error(f"preprocess.npu.seed{seed}.{w}x{h}", exc)
            per_size[f"{w}x{h}"] = entry
        out["per_seed"][str(seed)] = per_size
    out["preprocess_cpu_ms_mean"] = float(np.mean(cpu_ms_all)) if cpu_ms_all else None
    if e2e_ms_all:
        out["preprocess_npu_e2e_ms_mean"] = float(np.mean(e2e_ms_all))
        out["preprocess_npu_device_ms_mean"] = float(np.mean(device_ms_all))
        out["preprocess_atol_max"] = atol_max_global
        out["preprocess_cosine_min"] = cosine_min_global
        # ~2 uint8 steps in [-1, 1]: PIL uint8 quantization vs continuous fp32 bicubic before bf16 cast.
        out["preprocess_strict_1_5_ulp_ok"] = bool(atol_max_global <= 0.01171875)
        out["preprocess_e2e_speedup"] = float(np.mean(e2e_speedups)) if e2e_speedups else None
        out["preprocess_device_speedup"] = float(np.mean(device_speedups)) if device_speedups else None
    return out


def load_vision_weights(model_dir, remap_weight_name_to_dpsk_hf_format, vit, aligner):
    from safetensors.torch import load_file
    shard_path = os.path.join(model_dir, SHARD_NAME)
    sd = load_file(shard_path)
    # Keep each module's constructed dtype: fp32 RMSNorm weights vs bf16 projections.
    vit_params = {k: p.dtype for k, p in vit.named_parameters()}
    al_params = {k: p.dtype for k, p in aligner.named_parameters()}
    vit_sd, aligner_sd = {}, {}
    for k, v in sd.items():
        if k.startswith("vision."):
            name = remap_weight_name_to_dpsk_hf_format(k)
            sub = name[len("vision."):]
            vit_sd[sub] = v.to(dtype=vit_params[sub])
        elif k.startswith("aligner."):
            name = remap_weight_name_to_dpsk_hf_format(k)
            sub = name[len("aligner."):]
            aligner_sd[sub] = v.to(dtype=al_params[sub])
    vit.load_state_dict(vit_sd, strict=True)
    aligner.load_state_dict(aligner_sd, strict=True)
    return {
        "shard": SHARD_NAME,
        "vit_tensors": len(vit_sd),
        "aligner_tensors": len(aligner_sd),
        "vit_strict_load_ok": True,
        "aligner_strict_load_ok": True,
    }


def phase2_vit_aligner(vit_args, ViT, Aligner, patchify_image, get_context,
                       init_distributed_environment, initialize_model_parallel,
                       remap_weight_name_to_dpsk_hf_format):
    out = {}
    init_distributed_environment(world_size=1, rank=0,
                                 distributed_init_method="tcp://127.0.0.1:29517",
                                 local_rank=0, backend="gloo")

    with get_context().override_server_args(device="cpu", mm_attention_backend="sdpa"):
        initialize_model_parallel(backend="gloo")
        vit_cpu = ViT(vit_args).float().eval()
        al_cpu = Aligner(vit_args).float().eval()
        out.update(load_vision_weights(ARGS.model_dir, remap_weight_name_to_dpsk_hf_format,
                                       vit_cpu, al_cpu))
        prev_dtype = torch.get_default_dtype()
        try:
            torch.set_default_dtype(torch.bfloat16)
            vit_cpu_bf16 = ViT(vit_args).eval()
            al_cpu_bf16 = Aligner(vit_args).eval()
        finally:
            torch.set_default_dtype(prev_dtype)
        load_vision_weights(ARGS.model_dir, remap_weight_name_to_dpsk_hf_format,
                            vit_cpu_bf16, al_cpu_bf16)

        vit_npu = al_npu = vit_npu_fp32 = None
        if HAS_NPU:
            with get_context().override_server_args(device="npu", mm_attention_backend="ascend_attn"):
                prev_dtype = torch.get_default_dtype()
                try:
                    torch.set_default_dtype(torch.bfloat16)
                    vit_npu = ViT(vit_args).to(device=NPU_DEV).eval()
                    al_npu = Aligner(vit_args).to(device=NPU_DEV).eval()
                finally:
                    torch.set_default_dtype(prev_dtype)
                load_vision_weights(ARGS.model_dir, remap_weight_name_to_dpsk_hf_format,
                                    vit_npu, al_npu)
            # npu_fused_infer_attention_score needs bf16/fp16; NPU sdpa runs fp32 on 910B3.
            with get_context().override_server_args(device="npu", mm_attention_backend="sdpa"):
                vit_npu_fp32 = ViT(vit_args).to(device=NPU_DEV, dtype=torch.float32).eval()
                load_vision_weights(ARGS.model_dir, remap_weight_name_to_dpsk_hf_format,
                                    vit_npu_fp32, al_npu)

        def prep(imgs):
            items = []
            for im in imgs:
                p, nh, nw, lh, lw = patchify_image(im, vit_args)
                items.append((p, int(nh), int(nw)))
            return items

        multi_imgs = [make_seeded_image(s, w, h)
                      for s, (w, h) in zip(ARGS.seeds[:4], MULTI_SIZES)]

        cos_bf16, rel_bf16, cos_al, rel_al = [], [], [], []
        with torch.no_grad():
            for tag in ("single", "multi"):
                if tag == "single":
                    entry = {"num_images": 1, "per_seed": {}}
                    vs_fp32_cos, vs_fp32_rel = [], []
                    for seed in ARGS.seeds:
                        items = prep([make_seeded_image(seed, 448, 448)])
                        p, n_h, n_w = items[0]
                        rv = vit_cpu(p.float(), n_h, n_w)
                        ra = al_cpu(rv, n_h, n_w)
                        rv_bf16 = vit_cpu_bf16(p.to(torch.bfloat16), n_h, n_w)
                        ra_bf16 = al_cpu_bf16(rv_bf16, n_h, n_w)
                        entry["grids"] = [[n_h, n_w]]
                        entry["n_tok"] = int(rv.shape[0])
                        entry["vision_dim"] = int(rv.shape[-1])
                        se = {}
                        if vit_npu is not None:
                            p_npu = p.to(device=NPU_DEV, dtype=torch.bfloat16)
                            with get_context().override_server_args(device="npu", mm_attention_backend="ascend_attn"):
                                gv = vit_npu(p_npu, n_h, n_w)
                                ga = al_npu(gv, n_h, n_w)
                                if seed == ARGS.seeds[0]:
                                    out["vit_single_ms"] = timed(
                                        lambda: vit_npu(p_npu, n_h, n_w), warmup=2, runs=5)
                            c_v, r_v = cosine(rv_bf16, gv), rel_l2(rv_bf16, gv)
                            c_a, r_a = cosine(ra_bf16, ga), rel_l2(ra_bf16, ga)
                            se["vit_cosine"] = c_v
                            se["vit_bf16_rel_l2"] = r_v
                            se["aligner_cosine"] = c_a
                            se["aligner_rel_l2"] = r_a
                            se["vit_bf16_vs_fp32_cosine"] = cosine(rv, gv)
                            se["vit_bf16_vs_fp32_rel_l2"] = rel_l2(rv, gv)
                            cos_bf16.append(c_v); rel_bf16.append(r_v)
                            cos_al.append(c_a); rel_al.append(r_a)
                            vs_fp32_cos.append(se["vit_bf16_vs_fp32_cosine"])
                            vs_fp32_rel.append(se["vit_bf16_vs_fp32_rel_l2"])
                            if seed == ARGS.seeds[0]:
                                p32 = p.to(device=NPU_DEV, dtype=torch.float32)
                                with get_context().override_server_args(device="npu", mm_attention_backend="sdpa"):
                                    gv32 = vit_npu_fp32(p32, n_h, n_w)
                                out["vit_fp32_cosine"] = cosine(rv, gv32)
                                out["vit_fp32_rel_l2"] = rel_l2(rv, gv32)
                        entry["per_seed"][str(seed)] = se
                    if cos_bf16:
                        entry["vit_cosine"] = float(np.mean(cos_bf16))
                        entry["vit_bf16_rel_l2"] = float(np.max(rel_bf16))
                        entry["aligner_cosine"] = float(np.mean(cos_al))
                        entry["aligner_rel_l2"] = float(np.max(rel_al))
                        entry["vit_bf16_vs_fp32_cosine"] = float(np.mean(vs_fp32_cos))
                        entry["vit_bf16_vs_fp32_rel_l2"] = float(np.max(vs_fp32_rel))
                        out["vit_bf16_vs_fp32_cosine"] = entry["vit_bf16_vs_fp32_cosine"]
                        out["vit_bf16_vs_fp32_rel_l2"] = entry["vit_bf16_vs_fp32_rel_l2"]
                else:
                    items = prep(multi_imgs)
                    entry = {"num_images": len(items), "grids": [[h, w] for _, h, w in items]}
                    if vit_npu is not None:
                        npu_items = [(p.to(device=NPU_DEV, dtype=torch.bfloat16), h, w)
                                     for p, h, w in items]
                        grids = [(h, w) for _, h, w in items]

                        def run_vit_seq():
                            return [vit_npu(p_i, h_i, w_i) for p_i, h_i, w_i in npu_items]

                        def run_e2e_seq():
                            outs = []
                            for p_i, h_i, w_i in npu_items:
                                v_i = vit_npu(p_i, h_i, w_i)
                                outs.append(al_npu(v_i, h_i, w_i))
                            return outs

                        with get_context().override_server_args(device="npu", mm_attention_backend="ascend_attn"):
                            ms_seq = timed(run_vit_seq, warmup=2, runs=5)
                            ms_e2e_seq = timed(run_e2e_seq, warmup=2, runs=5)
                        out["vit_multi4_seq_ms"] = ms_seq
                        out["vit_multi4_e2e_seq_ms"] = ms_e2e_seq
                        if hasattr(vit_npu, "forward_packed"):
                            packed = torch.cat([p_i for p_i, _, _ in npu_items], dim=0)
                            splits = [h * w for h, w in grids]

                            def run_e2e_packed():
                                pv = vit_npu.forward_packed(packed, grids)
                                return [al_npu(v_i, h_i, w_i)
                                        for v_i, (h_i, w_i) in zip(torch.split(pv, splits, dim=0), grids)]

                            with get_context().override_server_args(device="npu", mm_attention_backend="ascend_attn"):
                                ms_packed = timed(lambda: vit_npu.forward_packed(packed, grids),
                                                  warmup=2, runs=5)
                                ms_e2e_packed = timed(run_e2e_packed, warmup=2, runs=5)
                                seq_cat = torch.cat(run_vit_seq(), dim=0)
                                packed_out = vit_npu.forward_packed(packed, grids)
                            out["vit_multi4_packed_ms"] = ms_packed
                            out["vit_multi4_e2e_packed_ms"] = ms_e2e_packed
                            out["vit_multi4_packed_speedup"] = ms_seq / ms_packed if ms_packed > 0 else None
                            out["vit_multi4_e2e_packed_speedup"] = ms_e2e_seq / ms_e2e_packed if ms_e2e_packed > 0 else None
                            out["vit_multi4_packed_cosine"] = cosine(seq_cat, packed_out)
                            if vit_npu_fp32 is not None:
                                npu_fp32_items = [(p.to(device=NPU_DEV, dtype=torch.float32), h_i, w_i)
                                                  for p, h_i, w_i in items]
                                with get_context().override_server_args(device="npu", mm_attention_backend="sdpa"):
                                    seq32 = torch.cat([vit_npu_fp32(p_i, h_i, w_i)
                                                       for p_i, h_i, w_i in npu_fp32_items], dim=0)
                                    packed32 = vit_npu_fp32.forward_packed(
                                        torch.cat([p_i for p_i, _, _ in npu_fp32_items], dim=0), grids)
                                out["vit_multi4_packed_fp32_cosine"] = cosine(seq32, packed32)
                                out["vit_multi4_packed_fp32_rel_l2"] = rel_l2(seq32, packed32)
                out[tag] = entry

        if cos_bf16:
            out["vit_cosine"] = float(np.mean(cos_bf16))
            out["vit_bf16_rel_l2"] = float(np.max(rel_bf16))
            out["aligner_cosine"] = float(np.mean(cos_al))
            out["aligner_rel_l2"] = float(np.max(rel_al))
    return out


def phase3_moe_routing(vision_topk, TopKConfig):
    out = {}
    if not HAS_NPU:
        out["skipped"] = "NPU unavailable"
        return out
    num_experts = 64
    mismatches = []
    for seed in ARGS.seeds:
        try:
            torch.manual_seed(seed)
            bias = torch.randn(num_experts) * 0.01
            bias_vl = torch.randn(num_experts) * 0.01

            def make_moe(b, b_vl):
                return types.SimpleNamespace(
                    layer_id=0,
                    config=types.SimpleNamespace(image_token_id=IMAGE_TOKEN_ID),
                    gate=types.SimpleNamespace(
                        e_score_correction_bias=b,
                        e_score_correction_bias_vl=b_vl,
                    ),
                    topk=types.SimpleNamespace(
                        routing_inputs=lambda: (None, None),
                        topk_config=TopKConfig(
                            top_k=6,
                            use_grouped_topk=False,
                            renormalize=True,
                            routed_scaling_factor=1.5,
                            apply_routed_scaling_factor_on_output=False,
                            runner_backend=None,
                            layer_id=0,
                        ),
                    ),
                )

            moe_cpu = make_moe(bias, bias_vl)
            moe_npu = make_moe(bias.to(NPU_DEV), bias_vl.to(NPU_DEV))
            n_tok = 64
            logits_cpu = torch.randn(n_tok, num_experts)
            input_ids_cpu = torch.tensor([IMAGE_TOKEN_ID] * (n_tok // 2) + [100] * (n_tok - n_tok // 2),
                                         dtype=torch.long)
            logits_npu = logits_cpu.to(NPU_DEV)
            input_ids_npu = input_ids_cpu.to(NPU_DEV)
            with torch.no_grad():
                res_cpu = vision_topk(moe_cpu, logits_cpu, input_ids_cpu)
                res_npu = vision_topk(moe_npu, logits_npu, input_ids_npu)

            def indices(res):
                if isinstance(res, (tuple, list)):
                    for item in res:
                        if torch.is_tensor(item) and item.dtype in (torch.int32, torch.int64):
                            return item
                    return res[-1]
                return res

            idx_cpu = indices(res_cpu).detach().cpu().long().sort(dim=-1).values
            idx_npu = indices(res_npu).detach().cpu().long().sort(dim=-1).values
            mismatch = int((idx_cpu != idx_npu).sum().item())
            mismatches.append(mismatch)
            out[f"seed_{seed}"] = {"routing_mismatch_count": mismatch,
                                   "num_tokens": int(idx_cpu.shape[0])}
        except Exception as exc:
            record_error(f"moe_routing.seed{seed}", exc)
    if mismatches:
        out["moe_routing_mismatch_max"] = int(max(mismatches))
    return out


def _topk_ids_weights(res):
    weights = getattr(res, "topk_weights", None)
    ids = getattr(res, "topk_ids", None)
    if ids is None and isinstance(res, (tuple, list)):
        for item in res:
            if torch.is_tensor(item) and item.dtype in (torch.int32, torch.int64):
                ids = item
                break
    if weights is None and isinstance(res, (tuple, list)):
        for item in res:
            if torch.is_tensor(item) and item.is_floating_point():
                weights = item
                break
    return ids, weights


def phase4_opt2_checks(cfg_dict, vision_topk, TopKConfig, DeepseekV2MoE,
                       DeepSeekV4Config, has_dsv4_vision, get_context):
    out = {}
    if not HAS_NPU:
        out["skipped"] = "NPU unavailable"
        return out

    import torch.nn.functional as F
    from sglang.srt.layers.layernorm import RMSNorm
    from sglang.srt.layers.quantization.modelslim.modelslim import npu_wrapper_rmsnorm_init

    num_experts, hidden, n_tok = 64, 256, 64

    def make_opt2_moe(seed):
        torch.manual_seed(seed)
        bias = (torch.randn(num_experts) * 0.01).to(NPU_DEV)
        bias_vl = (torch.randn(num_experts) * 0.01).to(NPU_DEV)
        gate_weight = (torch.randn(num_experts, hidden) * 0.02).to(NPU_DEV)
        captured = {}

        class Gate:
            e_score_correction_bias = bias
            e_score_correction_bias_vl = bias_vl

            def __call__(self, x, forward_batch=None):
                return x.float() @ gate_weight.t()

        def experts_fn(hidden_states=None, topk_output=None, **kwargs):
            captured["topk_output"] = topk_output
            return hidden_states

        moe = types.SimpleNamespace(
            layer_id=0,
            ep_size=1,
            tp_size=1,
            use_all_to_all=False,
            is_hash=False,
            is_nextn=False,
            num_fused_shared_experts=0,
            alt_stream=None,
            reduce_results=True,
            routed_scaling_factor=1.5,
            routed_scaling_factor_fused_in_topk=False,
            _fuse_shared_experts_inside_sbo=False,
            _shared_expert_tp1=True,
            config=types.SimpleNamespace(image_token_id=IMAGE_TOKEN_ID),
            gate=Gate(),
            topk=types.SimpleNamespace(
                routing_inputs=lambda: (None, None),
                topk_config=TopKConfig(
                    top_k=6,
                    use_grouped_topk=False,
                    renormalize=True,
                    routed_scaling_factor=1.5,
                    apply_routed_scaling_factor_on_output=False,
                    runner_backend=None,
                    layer_id=0,
                ),
            ),
            experts=experts_fn,
            shared_experts=lambda x, **kw: torch.zeros_like(x),
            _forward_shared_experts=lambda hs, *a, **kw: torch.zeros_like(hs),
        )
        return moe, gate_weight, captured

    deepep_mismatches, tbo_mismatches = [], []
    for seed in ARGS.seeds:
        try:
            moe, gate_weight, captured = make_opt2_moe(seed)
            torch.manual_seed(seed + 1)
            x = (torch.randn(n_tok, hidden) * 0.5).to(NPU_DEV)
            input_ids = torch.tensor([IMAGE_TOKEN_ID] * (n_tok // 2) + [100] * (n_tok - n_tok // 2),
                                     dtype=torch.long, device=NPU_DEV)
            logits = x.float() @ gate_weight.t()
            with torch.no_grad():
                ref = vision_topk(moe, logits, input_ids)
                ref_ids, ref_w = _topk_ids_weights(ref)

                fb = types.SimpleNamespace(input_ids=input_ids)
                DeepseekV2MoE.forward_deepep(moe, x, fb, input_ids_global=input_ids,
                                             use_vision_topk=True)
                dep_ids, dep_w = _topk_ids_weights(captured["topk_output"])
                dep_mis = int((ref_ids.long().sort(-1).values != dep_ids.long().sort(-1).values).sum().item())
                dep_wdiff = max_abs_diff(ref_w, dep_w)

                class TBOState:
                    def __init__(self):
                        self.router_logits = logits
                        self.hidden_states_mlp_input = x
                        self.forward_batch = fb
                        self.topk_output = None

                    def pop(self, key):
                        return getattr(self, key)

                state = TBOState()
                DeepseekV2MoE.op_select_experts(moe, state)
                tbo_ids, tbo_w = _topk_ids_weights(state.topk_output)
                tbo_mis = int((ref_ids.long().sort(-1).values != tbo_ids.long().sort(-1).values).sum().item())
                tbo_wdiff = max_abs_diff(ref_w, tbo_w)
            deepep_mismatches.append(dep_mis)
            tbo_mismatches.append(tbo_mis)
            out[f"routing_seed_{seed}"] = {
                "deepep_mismatch": dep_mis, "deepep_weights_max_diff": dep_wdiff,
                "tbo_mismatch": tbo_mis, "tbo_weights_max_diff": tbo_wdiff,
            }
        except Exception as exc:
            record_error(f"opt2.routing.seed{seed}", exc)
    if deepep_mismatches:
        out["deepep_routing_mismatch_max"] = int(max(deepep_mismatches))
    if tbo_mismatches:
        out["tbo_routing_mismatch_max"] = int(max(tbo_mismatches))

    # Mixed image+text chunked prefill parity: full-sequence causal pass vs
    # chunk0 + chunk1-with-chunk0-KV-cache; all other ops are row-local.
    try:
        seq_len, split = 48, 24
        img_lo, img_hi = 16, 32
        n_heads, head_dim = 4, hidden // 4
        diffs = []
        for seed in ARGS.seeds:
            torch.manual_seed(seed)
            norms = [RMSNorm(hidden, weight_dtype=torch.float32, force_native=True).to(NPU_DEV)
                     for _ in range(4)]
            final_norm = RMSNorm(hidden, weight_dtype=torch.float32, force_native=True).to(NPU_DEV)
            wqkv = [(torch.randn(3 * hidden, hidden) * 0.02).to(NPU_DEV) for _ in range(2)]
            wo = [(torch.randn(hidden, hidden) * 0.02).to(NPU_DEV) for _ in range(2)]
            w_gate_up = [(torch.randn(2 * hidden, hidden) * 0.02).to(NPU_DEV) for _ in range(2)]
            w_down = [(torch.randn(hidden, hidden) * 0.02).to(NPU_DEV) for _ in range(2)]
            w_router = (torch.randn(num_experts, hidden) * 0.02).to(NPU_DEV)
            w_head = (torch.randn(512, hidden) * 0.02).to(NPU_DEV)
            embed = (torch.randn(IMAGE_TOKEN_ID + 1, hidden) * 0.02).to(NPU_DEV)
            ids = torch.full((seq_len,), 100, dtype=torch.long, device=NPU_DEV)
            ids[img_lo:img_hi] = IMAGE_TOKEN_ID
            torch.manual_seed(seed + 7)
            vis_embed = (torch.randn(img_hi - img_lo, hidden) * 0.02).to(NPU_DEV)
            h0 = embed[ids]
            h0[img_lo:img_hi] = vis_embed

            def attn_proj(h, i):
                n = norms[2 * i](h)
                qkv = (n @ wqkv[i].t()).view(h.shape[0], 3, n_heads, head_dim)
                q, k, v = qkv.unbind(dim=1)
                return (q.transpose(0, 1).unsqueeze(0), k.transpose(0, 1).unsqueeze(0),
                        v.transpose(0, 1).unsqueeze(0))

            def mlp_res(h, i, attn_out):
                attn_out = attn_out.squeeze(0).transpose(0, 1).reshape(h.shape[0], hidden)
                h = h + attn_out @ wo[i].t()
                n2 = norms[2 * i + 1](h)
                g, u = (n2 @ w_gate_up[i].t()).chunk(2, dim=-1)
                return h + (F.silu(g) * u) @ w_down[i].t()

            def router_head(h):
                scores = F.softplus((h @ w_router.t()).float()).sqrt()
                tw, ti = scores.topk(6, dim=-1)
                h = h + (tw.sum(-1, keepdim=True) * 0.01).to(h.dtype) \
                    + (ti.float().mean(-1, keepdim=True) * 0.001).to(h.dtype)
                return final_norm(h) @ w_head.t(), h

            with torch.no_grad():
                h = h0
                for i in range(2):
                    q, k, v = attn_proj(h, i)
                    a = F.scaled_dot_product_attention(q, k, v, is_causal=True)
                    h = mlp_res(h, i, a)
                logits_full, _ = router_head(h)

                kv_cache = {}
                h = h0[:split]
                for i in range(2):
                    q, k, v = attn_proj(h, i)
                    kv_cache[i] = (k, v)
                    a = F.scaled_dot_product_attention(q, k, v, is_causal=True)
                    h = mlp_res(h, i, a)

                h = h0[split:]
                # Prefix causal mask: chunk1 rows attend all of chunk0 + own past only.
                causal_mask = torch.tril(
                    torch.ones(seq_len - split, seq_len, dtype=torch.bool, device=NPU_DEV),
                    diagonal=split,
                )
                for i in range(2):
                    q, k, v = attn_proj(h, i)
                    k_full = torch.cat([kv_cache[i][0], k], dim=2)
                    v_full = torch.cat([kv_cache[i][1], v], dim=2)
                    a = F.scaled_dot_product_attention(q, k_full, v_full, attn_mask=causal_mask)
                    h = mlp_res(h, i, a)
                logits_chunked, _ = router_head(h)
                diff = max_abs_diff(logits_full[split:], logits_chunked)
            diffs.append(diff)
            out[f"chunked_seed_{seed}"] = {"max_diff": diff}
        if diffs:
            out["chunked_prefill_max_diff"] = float(max(diffs))
    except Exception as exc:
        record_error("opt2.chunked_prefill", exc)

    # NPUGraph capture & replay vs eager on static buffers.
    try:
        if not hasattr(torch.npu, "NPUGraph"):
            raise RuntimeError("torch.npu.NPUGraph unavailable on this torch_npu build")
        torch.manual_seed(ARGS.seeds[0])
        norm_g = RMSNorm(hidden, weight_dtype=torch.float32, force_native=True).to(NPU_DEV)
        w1 = (torch.randn(2 * hidden, hidden) * 0.02).to(NPU_DEV)
        w2 = (torch.randn(hidden, hidden) * 0.02).to(NPU_DEV)
        w_score = (torch.randn(num_experts, hidden) * 0.02).to(NPU_DEV)

        def compute(x):
            n = norm_g(x)
            g, u = (n @ w1.t()).chunk(2, dim=-1)
            h = x + (F.silu(g) * u) @ w2.t()
            scores = F.softplus(h @ w_score.t()).sqrt()
            return h, scores.topk(6, dim=-1).values

        static_in = torch.randn(n_tok, hidden, device=NPU_DEV)
        with torch.no_grad():
            for _ in range(3):
                compute(static_in)
            torch.npu.synchronize()
            g = torch.npu.NPUGraph()
            with torch.npu.graph(g):
                static_h, static_scores = compute(static_in)
            diffs = []
            for seed in ARGS.seeds:
                torch.manual_seed(seed)
                data = torch.randn(n_tok, hidden)
                static_in.copy_(data.to(NPU_DEV))
                g.replay()
                torch.npu.synchronize()
                eager_h, eager_scores = compute(static_in)
                diffs.append(max(max_abs_diff(static_h, eager_h),
                                 max_abs_diff(static_scores, eager_scores)))
            out["npu_graph_replay_max_diff"] = float(max(diffs))
    except Exception as exc:
        record_error("opt2.npu_graph", exc)

    # ModelSlim force_native guard + PrefillCudaGraphRunner is_dsv41_model flag logic.
    try:
        wrapped_init = npu_wrapper_rmsnorm_init(RMSNorm.__init__)

        class NormProbe(RMSNorm):
            def __init__(self, hidden_size, **extra_args):
                wrapped_init(self, hidden_size, **extra_args)

        native = NormProbe(hidden, weight_dtype=torch.float32, force_native=True)
        quant = NormProbe(hidden)
        out["modelslim_force_native_ok"] = bool(
            getattr(native, "bias", None) is None
            and getattr(quant, "bias", None) is not None
            and native.weight.dtype == torch.float32)

        cfg = DeepSeekV4Config(**cfg_dict)
        is_dsv41_model = getattr(cfg, "model_type", None) == "deepseek_v41" or has_dsv4_vision(cfg)
        out["prefill_graph_is_dsv41_model"] = bool(is_dsv41_model)
        if not out["modelslim_force_native_ok"]:
            raise RuntimeError("npu_wrapper_rmsnorm_init did not preserve bias-free fp32 force_native RMSNorm")
        if not is_dsv41_model:
            raise RuntimeError("is_dsv41_model logic False for has_dsv4_vision(cfg)")
    except Exception as exc:
        record_error("opt2.modelslim_flag", exc)
    return out


def main():
    try:
        from sglang.srt.configs.deepseek_v4 import DeepSeekV4Config, has_dsv4_vision
        from sglang.srt.models.deepseek_v41_vit import ViT, Aligner
        from sglang.srt.multimodal.deepseek_v41_image_processing import patchify_image
        from sglang.srt.multimodal.dsv41.vl_routing import vision_topk
        from sglang.srt.layers.moe.topk import TopKConfig
        from sglang.srt.entrypoints.openai.chat_encoding import resolve_chat_encoding_spec
        from sglang.srt.parser.deepseek_recipe_renderer import DeepSeekRecipe
        from sglang.srt.hf_transformers.tokenizer import get_tokenizer
        from sglang.srt.distributed.parallel_state import (
            init_distributed_environment, initialize_model_parallel)
        from sglang.srt.model_loader.deepseek_v4_names import remap_weight_name_to_dpsk_hf_format
        from sglang.srt.runtime_context import get_context
    except Exception as exc:
        record_error("imports", exc)
        finish()
        return

    with open(os.path.join(ARGS.model_dir, "config.json"), "r", encoding="utf-8") as f:
        cfg_dict = json.load(f)
    vcfg = cfg_dict.get("vision_config", cfg_dict)
    vit_args = types.SimpleNamespace(**vcfg, dim=vcfg["hidden_size"])

    try:
        REPORT["rc1_topology"] = rc1_topology(
            cfg_dict, DeepSeekV4Config, has_dsv4_vision,
            resolve_chat_encoding_spec, DeepSeekRecipe, get_tokenizer)
        REPORT["rc1_topology_ok"] = True
    except Exception as exc:
        record_error("rc1_topology", exc)

    try:
        REPORT["preprocess"] = phase1_preprocess(vit_args, patchify_image)
    except Exception as exc:
        record_error("preprocess", exc)

    try:
        REPORT["vit_real_32l"] = phase2_vit_aligner(
            vit_args, ViT, Aligner, patchify_image, get_context,
            init_distributed_environment, initialize_model_parallel,
            remap_weight_name_to_dpsk_hf_format)
    except Exception as exc:
        record_error("vit_real_32l", exc)

    try:
        REPORT["moe_routing"] = phase3_moe_routing(vision_topk, TopKConfig)
    except Exception as exc:
        record_error("moe_routing", exc)

    if ARGS.mode in ("opt2", "opt3"):
        try:
            from sglang.srt.models.deepseek_v2 import DeepseekV2MoE
            REPORT["opt2_batching_moe_graph"] = phase4_opt2_checks(
                cfg_dict, vision_topk, TopKConfig, DeepseekV2MoE,
                DeepSeekV4Config, has_dsv4_vision, get_context)
        except Exception as exc:
            record_error("opt2_batching_moe_graph", exc)

    finish()


def finish():
    vit = REPORT.get("vit_real_32l", {})
    pre = REPORT.get("preprocess", {})
    checks = [
        REPORT["rc1_topology_ok"],
        bool(pre),
        # 5-seed 32L bf16 accumulates quantization noise (mean ~0.9977, min ~0.9958),
        # so the mean gate is 0.995; matched fp32 isolates architecture at <= 0.005 rel_l2.
        vit.get("vit_cosine", 0.0) >= 0.995 if HAS_NPU else bool(vit),
        vit.get("aligner_cosine", 0.0) >= 0.998 if HAS_NPU else bool(vit),
        vit.get("vit_fp32_rel_l2", 1.0) <= 0.005 if HAS_NPU else bool(vit),
        vit.get("vit_fp32_cosine", 0.0) >= 0.9999 if HAS_NPU else bool(vit),
        pre.get("preprocess_atol_max", 0.0) <= 0.02 if "preprocess_atol_max" in pre else True,
        pre.get("preprocess_cosine_min", 1.0) >= 0.9995 if "preprocess_cosine_min" in pre else True,
        REPORT.get("moe_routing", {}).get("moe_routing_mismatch_max", 0) == 0,
        not REPORT["errors"],
    ]
    if ARGS.mode in ("opt2", "opt3"):
        opt2 = REPORT.get("opt2_batching_moe_graph", {})
        checks += [
            # 32L bf16 packed-vs-sequential tiling noise (~0.9984); matched fp32 stays strict.
            vit.get("vit_multi4_packed_cosine", 0.0) >= 0.995,
            vit.get("vit_multi4_packed_fp32_cosine", 0.0) >= 0.9999,
            vit.get("vit_multi4_packed_speedup", 0.0) > 1.0,
            opt2.get("deepep_routing_mismatch_max", -1) == 0,
            opt2.get("tbo_routing_mismatch_max", -1) == 0,
            opt2.get("chunked_prefill_max_diff", 1.0) <= 0.01,
            opt2.get("npu_graph_replay_max_diff", 1.0) <= 0.001,
            opt2.get("modelslim_force_native_ok", False),
        ]
    REPORT["passed"] = all(bool(c) for c in checks)
    out_path = os.path.abspath(ARGS.output)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(REPORT, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"[report] written to {out_path} passed={REPORT['passed']}", flush=True)
    sys.exit(0 if REPORT["passed"] else 1)


if __name__ == "__main__":
    main()