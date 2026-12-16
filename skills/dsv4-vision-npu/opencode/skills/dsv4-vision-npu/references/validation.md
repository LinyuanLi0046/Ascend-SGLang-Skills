# 验证清单

## 1. 本地 CPU（无需 NPU）

运行纯函数单元测试（需要本地安装 torch / PIL / numpy）：

```bash
python -I scripts/verify_preprocess.py --sglang-root /path/to/sglang
```

或直接跑已注册单测（需在 SGLang 仓库环境）：

```bash
pytest test/registered/unit/npu/dsv4/test_npu_dsv4_flash_vision.py -v
```

覆盖项：
- `is_dsv4_flash_vision_config` / `has_dsv4_vision` 矩阵（含 `language_model_only`）
- `build_image_block` 偶数/奇数网格、start_pos 0..3 的 compress pad
- `load_image` 形状、bf16、归一化范围、宽图截断
- ViT/Aligner 输出形状、奇数网格 pad
- `compute_visible_window_overrides` 关键行与“半 span 抛错”
- `build_visible_window_sparse_rows` 的 -1 pad、length=0、宽度溢出报错

## 2. 静态检查

```bash
python -m py_compile <all changed py files>
```

确认 `sgl_eval`、`register_npu_ci` 注册函数调用参数合法，`docs/docs.json` 可被 json 解析。

## 3. 8x Ascend A3 / 910B3 真机

启动：

```bash
export DEEPSEEK_V4_FLASH_VISION_EXP_MODEL_PATH=/models/DeepSeek-V4-Flash-Vision-Exp
bash templates/launch_a3.sh
```

端到端注册测试：

```bash
pytest test/registered/npu/vlm_models/test_npu_deepseek_v4_flash_vision_exp.py -v
```

必检项：
1. 单图请求成功，`prompt_tokens` 相比文本增量与 `num_block_tokens` 一致。
2. 高分辨率多图 + 长文本 + 小 `chunked-prefill-size`：无半图像 span 报错，输出非空。
3. `--language-model-only` 可启动且不加载视觉权重。
4. 日志确认含图像的 prefill 未进 graph，decode 进 graph。
5. `sgl_kernel_npu` 的 c4a/c128a 显式 `ori_sparse_indices` 路径正常（无 fallback/精度报警）；CANN 9.1 的 `sparse_flash_mla` 实现禁止显式原 KV 索引与压缩 KV 同时使用，需在 CANN 9.2 上验证压缩层或准备 kernel 扩展。
6. 精度：`sgl-eval` 跑 `mmmu_pro`，与参考实现/GPU 基线同配置对比，记录样本数与阈值。
7. 性能：记录 TTFT、decode tps、视觉编码耗时；同硬件同配置对比参考实现，标明是否 8 卡。

## 4. 报告规范

- 区分“本地 CPU 已验证”与“真机/CI 待验证”。
- 精度/性能必须写明硬件型号、卡数、并行配置、数据/样本数、命令行。
- 未实测项直接写“未实测”，不要用估计值代替。
