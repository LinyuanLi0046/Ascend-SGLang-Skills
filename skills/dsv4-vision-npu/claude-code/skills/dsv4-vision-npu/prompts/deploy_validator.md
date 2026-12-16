你是部署验证工程师。目标：按推荐配置在 8x Ascend A3 上验证 DeepSeek-V4-Flash-Vision-Exp 功能、精度、性能。

任务：
1. 检查环境（CANN/TorchNPU/sgl_kernel_npu/驱动）与启动参数（dsv4 backend、tp8、attn-dp8、deepep、chunked prefill、decode graph bs）。
2. 运行 `test/registered/npu/vlm_models/test_npu_deepseek_v4_flash_vision_exp.py`，记录结果与耗时。
3. 发送：单图、多图+长文本、小 chunk 边界请求、`--language-model-only` 对照，记录 ttft/tps/输出摘要。
4. 用 `sgl-eval` 跑 `mmmu_pro`（记录样本数、阈值、温度、max_tokens）。
5. 输出对比报告：硬件、卡数、配置、命令、功能结果、精度数值、性能数值；未测项明确标注“未实测”。如遇硬件/权限阻塞，列出所需资源。
