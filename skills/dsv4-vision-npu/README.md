# dsv4-vision-npu

Community skill for the SGLang Ascend draft of `deepseek-ai/DeepSeek-V4-Flash-Vision-Exp` (DeepSeek-V4-Vision).

The skill records the adaptation pitfalls that CPU and mock unit tests cover: vision config defaults (`vision_n_layers`, `image_token_id=129264`), Pillow `a=-0.5` bicubic resize, packed vision attention without cross-image leakage or per-block D2H copies, NPU MoE all-to-all and top-k routing, TBO disabled for late-layer visual routing, and `image_pad` weight skipping. It also lists the recommended 8x910B3 / Atlas 800T A3 launch flags.

Physical MMMU accuracy and throughput are pending a hardware run. This package does not include those numbers.

## Layout

```text
dsv4-vision-npu/
├── README.md
├── claude-code/skills/dsv4-vision-npu/
│   ├── SKILL.md
│   └── references/pitfalls-and-verification.md
├── opencode/skills/dsv4-vision-npu/SKILL.md
└── trae/skills/dsv4-vision-npu/SKILL.md
```

The OpenCode and Trae `SKILL.md` files are copies of the Claude Code skill. The long verification note is `claude-code/skills/dsv4-vision-npu/references/pitfalls-and-verification.md`.

## Install

Copy the tool directory into that agent's skills path:

| Agent | Copy this directory | Into |
| --- | --- | --- |
| Claude Code | `claude-code/skills/dsv4-vision-npu` | `.claude/skills/dsv4-vision-npu` or `~/.claude/skills/dsv4-vision-npu` |
| OpenCode | `opencode/skills/dsv4-vision-npu` | `.opencode/skills/dsv4-vision-npu` |
| Trae | `trae/skills/dsv4-vision-npu` | `.trae/skills/dsv4-vision-npu` |

The skill name in the frontmatter is `dsv4-vision-npu` and matches the directory name.
