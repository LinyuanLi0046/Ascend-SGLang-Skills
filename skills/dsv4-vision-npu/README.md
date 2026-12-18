# DSv4-Flash Vision NPU Skill — 多平台分发

在 8× Ascend 910B3 (A2) / A3 上适配、配置、排障与基准评测 `DeepSeek-V4-Flash-Vision-Exp`
(`model_type="deepseek_v4"`, `vision_n_layers=32`, image token `129264`) 的 SGLang skill。
提供三个 AI 编程工具的版本,流程、脚本、参考文档、模板完全一致。

| 平台 | 子目录 | 安装目标 |
|------|--------|----------|
| Claude Code | `claude-code/` | `.claude/skills/`(项目级)或 `~/.claude/skills/`(用户级) |
| OpenCode | `opencode/` | `.opencode/skills/` 或 `~/.config/opencode/skills/`(装后重启) |
| Trae | `trae/` | `${TRAE_SKILLS_PATH}/`(frontmatter 带 `user-invocable: true`) |

## 目录结构

```
skills/dsv4-vision-npu/
├── SKILL.md                            # 根版 skill(工作流 + 门禁)
├── README.md                           # 本文件
├── references/
│   └── architecture_and_pitfalls.md    # 8x910B3 实测结论与陷阱清单
├── templates/
│   └── launch_8x910b3.sh               # 8x910B3 一键启动 + opt3 评测命令
├── scripts/
│   └── eval_dsv4_flash_vision_8x910b3.py  # RC1 + Phase1-4 评测 harness
├── claude-code/skills/dsv4-vision-npu/    # 镜像副本
├── opencode/skills/dsv4-vision-npu/       # 镜像副本
└── trae/skills/dsv4-vision-npu/           # 镜像副本(user-invocable: true)
```

## 快速安装

`$SKILLS_REPO` 设为本 repo 的本地路径,在目标 SGLang 项目根目录执行:

### Claude Code

```bash
cp -r "$SKILLS_REPO/skills/dsv4-vision-npu/claude-code/skills/dsv4-vision-npu" .claude/skills/
# 或用户级: cp -r ... ~/.claude/skills/
```

触发:自然语言 "在 8x910B3 上跑通 DSv4-Flash Vision" 或显式 `/dsv4-vision-npu`。

### OpenCode

```bash
cp -r "$SKILLS_REPO/skills/dsv4-vision-npu/opencode/skills/dsv4-vision-npu" .opencode/skills/
# 或用户级: cp -r ... ~/.config/opencode/skills/
```

**安装后需重启 OpenCode。** 会话中描述目标即可自动触发。

### Trae

```bash
cp -r "$SKILLS_REPO/skills/dsv4-vision-npu/trae/skills/dsv4-vision-npu" "${TRAE_SKILLS_PATH}/"
```

Trae 版 `SKILL.md` frontmatter 设了 `user-invocable: true`,可在 Trae UI 显式调用,
也可由模型基于 description 自动识别。

## 直接使用(不装 skill)

```bash
# 1. 启动服务(8x910B3, Opt-1 预处理开启)
bash skills/dsv4-vision-npu/templates/launch_8x910b3.sh \
    /path/to/DeepSeek-V4-Flash-Vision-Exp

# 2. 评测 harness(opt3 = 全量;opt2 已含 packed ViT / DeepEP / NPUGraph)
python skills/dsv4-vision-npu/scripts/eval_dsv4_flash_vision_8x910b3.py \
    --sglang-python-dir /path/to/sglang/python \
    --model-dir /path/to/DeepSeek-V4-Flash-Vision-Exp \
    --output report_opt3.json --mode opt3
```

退出码 0 = 全部门禁通过;报告 JSON 含逐 seed / 逐 phase 指标与错误栈。
模式:`r0`(CPU 基线)→ `opt1`(NPU 预处理)→ `opt2`(+packed ViT、DeepEP/TBO 路由、
chunked prefill、NPUGraph)→ `opt3`(全量)。

## 关键实测结论(8x910B3)

- Opt-1 预处理:E2E **4.75x** (25.08ms -> 5.62ms) / 纯设备 **59.98x** (0.42ms);atol <= 0.02(实测 max_abs_diff = 0.015625, PIL uint8 量化 ~2 ULP),cosine >= 0.999999。
- `ViT.forward_packed` TND:4 图 **3.75x**(325.18ms -> 86.76ms;ViT+Aligner E2E **3.54x**)。
- 匹配 fp32 架构 parity:`rel_l2 ~ 5e-6`,`cosine = 1.0`;32L bf16 5-seed 均值 ~0.9977
  属量化噪声,门禁分开(详见 references)。
- NPUGraph replay diff = 0.0;DeepEP / TBO `vision_topk` 路由 mismatch = 0。
