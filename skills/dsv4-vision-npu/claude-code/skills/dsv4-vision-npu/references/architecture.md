# 模型结构与配置要点

## 拓扑

- `model_type="deepseek_v4"`，`architectures=["DeepseekV4ForCausalLM"]`，扁平 HF config（非 V4.1 的嵌套 `text_config/vision_config`）。
- 语言主干：43 层 V4 MoE（`n_heads=64`, `head_dim=512`, `rope_head_dim=64`, `n_routed_experts=256`, `n_activated_experts=6`, `n_shared_experts=1`, `score_func="sqrtsoftplus"`, `route_scale=1.5`, `hc_mult=4`, `n_hash_layers=3`, `window_size=128`, `compress_ratios[46]`, `n_mtp_layers=3`, `dspark_target_layer_ids=[40,41,42]`, `dspark_block_size=5`, `dspark_markov_rank=256`）。
- 视觉字段：`vision_n_layers=32`, `vision_dim=1024`, `vision_n_heads=16`, `vision_inter_dim=2816`, `vision_patch_size=14`, `vision_downsample_ratio=3`, `vision_max_n_token=384`, `vision_min_pixels=147456`, `vision_max_wh_ratio=8`。
- 其它：`vocab_size=129280`, `dim=4096`, `moe_inter_dim=2048`, `norm_eps=1e-20`, `swiglu_limit=10.0`, `q_lora_rank=1024`, `o_groups=8`, `o_lora_rank=1024`, `original_seq_len=65536`, `rope_theta=10000`, `rope_factor=16`, `beta_fast=32`, `beta_slow=1`, `dtype=fp8`, `expert_dtype=fp4`, `scale_fmt=ue8m0`, `compress_rope_theta=160000`, `dspark_noise_token_id=128799`。
- 注意：HF config **没有** `image_token_id`；tokenizer 的 `<｜deepseek_image｜>` ID 由 processor 动态解析（默认字段 129264 与 V4.1 共享 tokenizer 约定一致）。

## 视觉塔

- `PatchEmbed`：`Linear(3*14*14 -> 1024, bias=True)`。
- 每层 Block：pre-RMSNorm fp32 → Attention（`wqkv`/`wo` 带 bias，2D RoPE，fp32 chunk-half，全双向 SDPA）→ pre-RMSNorm fp32 → SwiGLU MLP（`w1` gate/up，`w2`，无 bias）。
- 末层 RMSNorm(fp32)；`get_vision_cos_sin` 按 `(n_vit_h, n_vit_w, rope_theta)` 缓存，dtype fp32。
- Aligner：view/permute → pad 到 `downsample_ratio=3` 的倍数 → unfold 3x3 → `w1` → GELU → `w2`（`vision_dim*r^2 -> hidden_size -> hidden_size`）。
- SGLang 侧类：`python/sglang/srt/models/deepseek_v4_flash_vit.py`。

## 图像预处理与 token block

- 常量：`IMAGE_START=0, IMAGE_PAD=1, IMAGE=2, IMAGE_NEW_LINE=3, IMAGE_END=4`；`COMPRESS_PAD_TO=4`。
- resize：RGB；宽图截断 `width = height * max_wh_ratio`；面积小于 `min_pixels` 时按比例放大；ceil 到 patch 14；`safe_resize` 在 `max_n_token - (COMPRESS_PAD_TO-1)` 预算内迭代 `solve_resize_ratio`。
- 归一化：`/255`，`(x - 0.5) / 0.5`，转 bfloat16；patch 顺序 `(n_vit_h*n_vit_w, 3, p, p)`。
- block 布局：`[IMAGE_PAD]*compress_pad + [IMAGE_START] + N-layout(IMAGE/IMAGE_NEW_LINE/row pad) + [IMAGE_PAD]*pad_last + [IMAGE_END]`；`compress_pad = 3 - start_pos % 4`，因此必须在展开 prompt 时按绝对位置构建。
- `perm`：把 aligner 输出（3x3 空间块顺序）映射回 N-layout 行优先顺序。

## 权重命名

- `remap_weight_name_to_dpsk_hf_format` 将 `vision.*.attn.wqkv` → `qkv_proj`、`vision.*.attn.wo` → `proj`、`.gate.bias` → `.gate.e_score_correction_bias`（`bias_vl` 也匹配）。
- 模型属性名：`patch_embed.proj`、`blocks.i.attn.qkv_proj/proj`、`norm1/norm2/norm`、`mlp.w1/w2`、`aligner.w1/w2`、顶层 `image_start/image_pad/image_end/image_newline`。

## 语言模型视觉扩展

- Sentinels 堆叠 `[image_start, image_pad, image_pad, image_newline, image_end]`，type=2 的位置由视觉 embedding 覆盖，并 `[types]` / `[perm]` 还原。
- Hash 路由层：图像 token 使用 `tid2eid[0]` 与 `scores + bias_vl` 选 expert；文本 token 仍用 `tid2eid[token_id]` 与 `scores + bias`。
- 非 hash 层：`bias_vl` 存在时用 `torch.where(image_mask, bias_vl, bias)` 替代 `input_ids` 判断；融合 kernel 仅在 `image_mask is None` 时启用。
- `sqrtsoftplus`：V4 Flash Vision 使用普通 `sqrt(softplus(x))`，`sqrtsoftplus_log1p` 必须为 False（仅 `deepseek_v41` 为 True）。
