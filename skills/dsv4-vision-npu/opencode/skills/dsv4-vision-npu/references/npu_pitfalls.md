# NPU 适配踩坑点与修法

## 1. 模型识别与 V4.1 隔离

- 坑：只按 `model_type in ("deepseek_v4","deepseek_v41") and vision_n_layers>0` 判断，会让 Flash Vision 走 V4.1 的 4-token 预处理，且 `language_model_only` 时仍加载视觉模块。
- 修法：
  - `has_dsv4_vision(config, respect_language_model_only=False)` 作为通用视觉能力判断；在 decoder / vl routing 处传 `respect_language_model_only=True`。
  - `is_dsv4_flash_vision_config(config)` 仅匹配 `model_type=="deepseek_v4" and vision_n_layers>0`，决定 5-token Flash 预处理与 Flash ViT。
  - `configs/model_config.py` 的 `is_multimodal`/`is_image_understandable_model`、`hf_transformers/processor.py`、`prefill_cuda_graph_runner.py` 都要同步。
  - `hf_transformers/common.py` 的 `_DeepseekV4ConfigAlias` 需要补齐 Flash 视觉默认值和 `num_hash_layers=3`。

## 2. 预处理与 block 原子性

- 坑 1：参考 `load_image` 中宽图截断是 `width = height * max_wh_ratio`（不取整），写成 `int(...)` 会产生数值差异。
- 坑 2：`safe_resize` 的预算是 `max_n_token - 3`，否则加上 compress pad 后总 block 超过 384。
- 坑 3：`build_image_block` 的 `compress_pad` 依赖绝对 `start_pos`；若在独立函数里默认 0，多图序列后续图片会错位。
- 坑 4：chunked prefill 切点落在图像 span 内，会把一个 block 拆成两次 prefill，破坏位置/可见窗口语义。
- 修法：
  - 用 `test_npu_dsv4_flash_vision.py` 的 `TestImageBlock` / `TestLoadImage` 固守布局。
  - 调度器 `_fit_next_chunk` 用 `image_span_aligned_extend_end` 回退切点；`_select_prefill_admission` 同样对齐；`_compute_max_prefix_len` 用 `image_span_cut_point` 避免 prefix cache 切进 span。

## 3. Visible-window 稀疏注意力

- 语义：prefill 阶段，图像 span 之后（以及 span 内）的 token 的 SWA 部分可见范围扩展为从 `IMAGE_START` 到图像 block 结束；span 之前的 token 窗口被钉在 span 起点；span 之后 token 的窗口为 `[span_start, current]` 直到超过窗口。
- 最大长度：`span_len + W - 1 <= 384 + 128 - 1 = 511`，稀疏宽度取 `align128(window + max_n_token) = 512`。
- NPU 元数据：`fm.ori_sparse_indices [T,1,512] int32`、`fm.ori_topk_length [T,1] int32`、`fm.ori_mask_mode=0`、`fm.ori_win_left=511`、`fm.ori_win_right=0`；pad 行 indices=-1、length=0。
- 坑：纯文本 chunk 不应构造全 False mask，否则会禁用 HashTopK 融合；用 `has_visible_window_span` 判断后保持 `dsv4_image_mask=None`。
- 坑：`compute_visible_window_overrides` 对“部分 span 落在当前 chunk”抛 `ValueError`；调度器必须已保证原子性，否则这是正确报警而不是需要吞掉的异常。
- 坑：压缩层（c4a/c128a）同时有压缩 topk 与 SWA 部分；visible-window 只覆盖 SWA 部分，压缩 topk 不变。`_kernel_metadata_from_parts` 需要把 `ori_topk`/`ori_topk_length` 同时传给 c1a/c4a/c128a。
- 真机首检：确认 `sgl_kernel_npu` 的 `c4a/c128a` 支持显式 `ori_sparse_indices`；若不支持，需要 kernel 侧扩展或回退到 general mask，不能静默忽略。
- 已知版本限制：`sgl_kernel_npu/sparse_flash_mla.py` 在 **CANN 9.1** 的 `ascendc` 实现中，若显式传 `ori_sparse_indices` 且同时带 `cmp_kv`（压缩层）会直接 `RuntimeError("cann_9_1 DSpark explicit original KV cannot be combined with compressed KV")`；同时 9.1 会把 `ori_mask_mode=0` 改写为 4。CANN 9.2 路径透传参数给 `ops.sparse_flash_mla`，需在 9.2 真机验证压缩层显式索引；若目标环境是 9.1，压缩层（c4a/c128a）需 kernel 侧扩展或单独实现可见窗口，不能用“忽略显式索引”绕过。

## 4. Hash 路由与视觉 bias

- Hash 层在 Flash Vision 下仍需要 `e_score_correction_bias`，并新增 `e_score_correction_bias_vl`。
- 图像 token (`input_ids >= vocab_size`) 走 `tid2eid[0]` + `bias_vl`；文本 token 保持原逻辑。
- 非 hash 层用 `image_mask` 选择 `bias_vl`/`bias`；CUDA fused gate 仅在无图像 token 时使用（`image_mask is None`）。
- 权重 remap 的 `.gate.bias` 子串替换会同时命中 `bias_vl`，加载前验证命名结果。

## 5. 图捕获与 speculative decoding

- 含图像 span 的 batch 不能走 prefill CUDA graph（`dp_attn._local_prefill_cuda_graph_vote` 投票 False）；decode graph 保留。
- TBO（token budget overlap）在含图像 token 时禁用（`_can_run_tbo` 增加 `not forward_batch.dsv4_has_image_tokens`）。
- 文本-only prefill graph 仍需 `is_dsv41_model` 覆盖 Flash Vision（`model_type=="deepseek_v4" and vision_n_layers>0`），保证 graph 输入 ids 拷贝路径正确。

## 6. 权重加载

- `--language-model-only` 时 `self.vision is None`：`load_weights` 需跳过 `vision.*`/`aligner.*`/`image_*`/`bias_vl` 参数，避免报缺失键。
- 多卡 PP：当前 Flash 视觉仅支持 `pp_size == 1`；PP>1 需要显式报错或另行实现。

## 7. NPU 精度与 dtype

- ViT RMSNorm 权重与计算保持 fp32；2D RoPE 用 fp32 计算后转回 dtype；不要把两者降到 bf16。
- Aligner GELU 与 3x3 unfold 顺序与参考一致；bf16 patch 输入在进入 ViT 前转换为模型 dtype。
- `norm_eps=1e-20` 极小，需确保 kernel 使用与配置一致，避免默认 eps 覆盖。
