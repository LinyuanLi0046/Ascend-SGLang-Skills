# dsv4-vision-npu

DeepSeek-V4-Flash-Vision-Exp (`model_type="deepseek_v4"`, 32-layer ViT + 3x3 Aligner) 在 Ascend NPU / SGLang 上的适配经验与部署配置。

| 平台 | 目录 |
|------|------|
| Claude Code | `claude-code/skills/dsv4-vision-npu/SKILL.md` |
| OpenCode | `opencode/skills/dsv4-vision-npu/SKILL.md` |
| Trae | `trae/skills/dsv4-vision-npu/SKILL.md` |

三个平台的 `prompts/`、`references/`、`scripts/`、`templates/` 内容一致；只有 `SKILL.md` 中的子任务调用语法不同（`Agent` / `task` / `Task`）。

## 安装

```bash
cp -r skills/dsv4-vision-npu/claude-code/skills/dsv4-vision-npu .claude/skills/
# OpenCode: cp -r ... .opencode/skills/dsv4-vision-npu
# Trae: cp -r skills/dsv4-vision-npu/trae/skills/dsv4-vision-npu "$TRAE_SKILLS_PATH/"
```

## 配套文件

- `references/architecture.md`：模型拓扑、配置字段、权重命名、token 展开规则。
- `references/npu_pitfalls.md`：踩坑点（配置、预处理、visible-window、路由、调度）。
- `references/validation.md`：本地 CPU 单元测试与 8x910B3/A3 真机验证清单。
- `scripts/verify_preprocess.py`：图像块布局 / 可见窗口稀疏元数据本地校验。
- `templates/launch_a3.sh`：推荐的 8 卡 A3 启动脚本。
- `prompts/`：适配分析、调试、部署验证的子任务提示词。
