# Ascend-SGLang-Skills

存放 Ascend NPU + SGLang 开发场景的 skills。

## Skills

| Skill | 说明 |
|-------|------|
| [skills/sglang-npu-adapter](skills/sglang-npu-adapter/) | 将新模型适配到 SGLang 并跑通 NPU 端到端的多平台 skill(Claude Code / OpenCode / Trae) |
| [skills/npu-api-adaptation-checker](skills/npu-api-adaptation-checker/) | 检查新增/移除 API 参数的 NPU 适配状态,Docker 实测验证 |
| [skills/test-regression-pr-locator](skills/test-regression-pr-locator/) | 定位引发测试回归的 PR |
| [skills/dsv4-vision-npu](skills/dsv4-vision-npu/) | DeepSeek-V4-Flash-Vision-Exp 在 8× Ascend 910B3 (A2)/A3 上的适配、配置、排障与基准评测(Opt-1 预处理 / Opt-2 packed ViT + DeepEP + NPUGraph / Opt-3 全量),含多平台分发与实测陷阱清单 |