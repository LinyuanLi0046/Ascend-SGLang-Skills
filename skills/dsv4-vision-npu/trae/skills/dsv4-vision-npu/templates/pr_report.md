# DeepSeek-V4-Flash-Vision-Exp NPU 精度与性能对比报告

## 环境
- 硬件：<型号 / 卡数>（如 8x Ascend 910B3 / A3）
- 软件：CANN <版本>、TorchNPU <版本>、sgl_kernel_npu <版本>、sglang <commit>
- 并行配置：tp=8, attn-dp=8, deepep auto, chunked-prefill=<值>, decode graph bs=<列表>

## 功能验证
| 用例 | 请求 | 结果 | 备注 |
|------|------|------|------|
| 单图 | ... | pass/fail | prompt_tokens / block token 数 |
| 多图+长文本+小 chunk | ... | pass/fail | 是否出现半 span 报警 |
| language-model-only | ... | pass/fail | 是否跳过视觉权重 |
| graph 捕获 | ... | pass/fail | 图像 prefill eager / decode graph |

## 精度对比
| 数据集 | 样本数 | 设置 | 参考实现 | SGLang NPU | 差值/容差 |
|--------|--------|------|----------|------------|-----------|
| MMMU-Pro (sgl-eval) | <n> | temp=0, max_tokens=4096 | <real> | <real> | <real> |
| 视觉塔单层 cos/rel-L2 | ... | <dtype> | 1.0 | <real> | <real> |

未实测项：明确写“未实测”，说明阻塞原因。

## 性能对比
| 场景 | 输入 | 参考实现 TTFT/tps | SGLang NPU TTFT/tps | 加速比 |
|------|------|-------------------|---------------------|--------|
| 单图 prefill+decode | <分辨率> | <real> | <real> | <real> |
| 多图 prefill | <分辨率xN> | <real> | <real> | <real> |

## 复现命令
```bash
pytest test/registered/unit/npu/dsv4/test_npu_dsv4_flash_vision.py -v
pytest test/registered/npu/vlm_models/test_npu_deepseek_v4_flash_vision_exp.py -v
```

## 已知限制
- <列真机/kernel/权重相关限制>
