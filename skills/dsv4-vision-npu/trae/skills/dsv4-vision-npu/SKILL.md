---
name: dsv4-vision-npu
user-invocable: true
description: 将 DeepSeek-V4-Flash-Vision-Exp（deepseek_v4 + 视觉塔）适配到 SGLang Ascend NPU。用于排查配置识别、图像预处理、visible-window 稀疏注意力、视觉路由与 chunked prefill 调度问题，或生成 8 卡 A3 部署与验证配置。
---

# DeepSeek-V4-Flash-Vision-Exp NPU 适配（Trae 版）

本 skill 沉淀 DeepSeek-V4-Flash-Vision-Exp 在 SGLang + Ascend NPU 上端到端适配的关键约束、踩坑点和推荐部署配置。补充材料按需读取：

| 主题 | 文件 |
|------|------|
| 模型结构、配置字段、权重命名 | `references/architecture.md` |
| 适配踩坑点与修法 | `references/npu_pitfalls.md` |
| 本地测试与真机验证清单 | `references/validation.md` |
| 预处理与 visible-window 校验脚本 | `scripts/verify_preprocess.py` |
| 8 卡 A3 启动模板 | `templates/launch_a3.sh` |
| 子任务提示词 | `prompts/{model_analyzer,debug_engineer,deploy_validator}.md` |

## 何时使用

- 在 SGLang 中适配或调试 `deepseek-ai/DeepSeek-V4-Flash-Vision-Exp`（`model_type="deepseek_v4"` 且 `vision_n_layers > 0`）。
- 出现以下现象：图片被当成纯文本、图像 block 被 chunked prefill 截断、多图注意力窗口错误、图像 token 路由异常、`--language-model-only` 误加载视觉权重。
- 需要给出 A2/A3 NPU 推荐启动参数、注册测试或精度/性能对比报告。

## 核心流程

1. **配置识别**：`has_dsv4_vision()` 同时覆盖 `deepseek_v4` 与 `deepseek_v41`，但仅在 `vision_n_layers > 0` 且非 `language_model_only` 时启用视觉分支；`is_dsv4_flash_vision_config()` 只匹配 `deepseek_v4`，用于区分 V4.1 的 4-token 预处理。
2. **图像预处理**：Flash Vision 使用 5 类内部信号（`IMAGE_START/IMAGE_PAD/IMAGE/IMAGE_NEW_LINE/IMAGE_END`）和 `COMPRESS_PAD_TO=4` 起始对齐；block 布局依赖绝对起始位置，必须在展开 prompt 时计算。
3. **视觉编码**：`DeepseekV4FlashVisionTower` + `DeepseekV4FlashVisionAligner` 严格对齐参考实现（RMSNorm fp32、2D RoPE chunk-half fp32、SDPA 双向、3x3 unfold GELU）。权重 remap 已兼容 `vision.*` 命名。
4. **混合 batching**：图像占位 token 以 `MM_PAD_SHIFT_VALUE` 标记；仅当 chunk 含图像 span 时构造 `dsv4_image_mask`，纯文本 chunk 保留 fused HashTopK 路径。图像 block 在 chunk cut、prefix cache 边界处必须原子化。
5. **visible-window 稀疏注意力**：图像 prefill 阶段，图像 span 前/后 token 的 SWA 可见范围覆盖整个图像块（最大 384+127<512，使用 `align128(window+max_n_token)`）；压缩层仍保留压缩 topk。NPU 通过 `ori_sparse_indices [T,1,512] int32`、`ori_topk_length [T,1]` 传给 `c1a/c4a/c128a`，pad 行填 -1 且 length=0。
6. **部署验证**：按 `templates/launch_a3.sh` 启动，运行 `test/registered/npu/vlm_models/test_npu_deepseek_v4_flash_vision_exp.py` 与 `test/registered/unit/npu/dsv4/test_npu_dsv4_flash_vision.py`，用 `sgl-eval` 跑 `mmmu_pro`。

## 关键踩坑点（摘要）

- **V4.1 与 Flash Vision 不是同一个模型**：V4.1 是 `model_type="deepseek_v41"`、嵌套配置、4-token 视觉路径；Flash Vision 是扁平 `deepseek_v4` 配置、5-token block。不要用 V4.1 的 4-token 假设覆盖 Flash。
- **图像 block 跨 chunk/前缀**：调度器 `_fit_next_chunk` / `_select_prefill_admission` 需要把切点回退到图像 block 起始；`_compute_max_prefix_len` 需要避免在图像 span 内部命中前缀缓存。
- **纯文本 chunk 的 mask**：无图像 span 时必须让 `dsv4_image_mask=None`，否则会关闭 HashTopK 融合路径（误用 all-False mask）。
- **图像 prefill 图捕获**：含图像 span 的 batch 禁用 prefill CUDA/NPU graph，decode graph 保留；Text-only prefill 仍走 graph 快路径。
- **配置缺 `image_token_id`**：Flash Vision HF config 无此字段，tokenizer 中的 `<｜deepseek_image｜>` ID 由 processor 动态解析；默认值 129264 与 V4.1 共享 tokenizer 约定一致，修改 tokenizer 时需核对。
- **权重 remap**：`vision.*.attn.wqkv/wo` 与 `.gate.bias_vl` 的替换规则会连带改键名，加载前确认模块属性名与 remap 结果一致。
- **NPU 算子假设**：若 `sgl_kernel_npu` 的 `c4a/c128a` 不支持显式 `ori_sparse_indices`，需回退或扩展 kernel；这是真机验证的首个检查项。

## AI 辅助开发经验

- **先写纯函数再接触框架**：把 `visible_window.py`、`visible_window_sparse.py`、`deepseek_v4_flash_vit.py`、`dsv4_flash_vision_image_processing.py` 做成不依赖 NPU 的纯 torch/PIL 模块，在 CPU 上对照参考实现做逐行校验和单元测试，大幅降低真机迭代成本。
- **用参考实现做“事实来源”**：从头文件 `model_inference/{image_processor,vision,model}.py` 提取公式和顺序，先确认参考与 SGLang 现有 V4.1 路径的差异，再决定最小改动面；不要凭经验猜 RMSNorm/RoPE 精度。
- **小步提交、分层验证**：配置识别 → 预处理输出形状/布局 → ViT/Aligner 数值 → 稀疏元数据 → 调度原子性 → 路由融合路径，每层都有可本地跑的断言；真机只验证硬件相关假设。
- **明确标注未实测项**：本地无 8 卡 A3 与完整权重时，精度/性能报告必须区分“本地单测通过”与“CI/真机待测”，不要写推测数字。
- **让 AI 做交叉审计**：用独立子任务对照 `image_processor.py` / `vision.py` 审计实现差异，专门抓取默认字段、dtype、pad 顺序和位置偏移。

## 推荐部署配置（8x Ascend A3）

- 启动参数：`--device npu --attention-backend dsv4 --tp-size 8 --attn-dp-size 8 --enable-dp-lm-head --moe-a2a-backend deepep --deepep-mode auto --page-size 128 --chunked-prefill-size 131072 --cuda-graph-bs-decode 1 2 4 8 16 25`
- 预处理在 CPU/主机侧按参考 PIL 路径执行，多图并发在 worker 线程中处理；图像特征保持为每图 patch 网格，由视觉塔消费。
- 图像 block 原子化，长文本请求会自动按块边界回退预填充切点。
- 纯文本服务可加 `--language-model-only`；多模态服务不要加。
- 详细环境变量与脚本见 `templates/launch_a3.sh`。

## 子任务调用（Trae）

- 架构对照：`Task(subagent_type="Explore", query=<见 prompts/model_analyzer.md>)`
- 调试：`Task(subagent_type="general-purpose", query=<见 prompts/debug_engineer.md>)`
- 部署验证：`Task(subagent_type="general-purpose", query=<见 prompts/deploy_validator.md>)`
