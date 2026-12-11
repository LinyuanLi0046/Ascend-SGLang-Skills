# sglang-npu-adapter 实际终端采集

采集时间：2026-12-11 23:29:54—23:30:01 +08:00。技能 revision：`590d622ee0d497dcb3d1aabf0fa464f15e346d40`。

两张 PNG 由真实 **Xvfb → xterm → scrot** 链路直接采集，分辨率 1920×1500，未裁剪、涂改或增加图层；未使用 PIL/HTML 转绘。xterm 内的 `script` 工具保存完整 PTY transcript，`set -x` 显示实际执行命令。

- `adapter-skill-live-environment.png`：执行技能 `check_environment.py --output /home/sd3-npu-validation/input/environment-review3.json --quiet`。原始 stdout 由 `tee` 完整保存，`jq -M '{python,packages,devices,summary}'` 仅选择字段显示。结果 `npu_count=1`、`Ascend910_9362`、`ready=true`，管道退出码 0。原始警告与 `flashinfer: missing` 均保留。
- `adapter-skill-live-pre-step-2.png`：执行技能 `pre-step-check.sh 2 /home/sd3-npu-validation`，三项前置检查通过，退出码 0。
- `adapter-skill-live.txt`：完整原始终端记录，包含 CANN 环境加载及最终 `COMMAND_EXIT_CODE="0"`。

执行前加载 `/home/developer/Ascend/cann-9.1.0/set_env.sh`，使用 `/home/sd3-npu-validation/venv312/bin/python-sd3`，设置 `ASCEND_RT_VISIBLE_DEVICES=1`、`PYTHONPATH=/home/sglang/python`、`HF_HUB_OFFLINE=1` 和 `TOKENIZERS_PARALLELISM=false`。

本次仅执行环境收集、设备可见性查询和前置审计；没有模型/算子测试，也没有运行或声称通过 GSM8K。`ready=true` 与 Pre-Step 2 通过仅具有上述脚本定义的含义。

复现脚本位于 `/home/sd3-npu-validation/ui-capture/`：先运行 `python3 prepare-tools.py`，再运行 `bash capture.sh`；依赖已存在时仅需后者。采集脚本已端到端执行成功。依赖从配置的 Ubuntu 仓库通过 HTTPS 下载、按仓库哈希校验、隔离解压；没有全局安装。Xvfb 副本仅重定位硬编码的 xkbcomp 查找路径，原始二进制保留，详情见 `ui-capture/CAPTURE-NOTES.txt`。

两张图片已目视核对。完整 stdout JSON 与技能写出的 JSON 解析后完全一致；日志和 JSON 未发现常见凭证模式。

| 文件 | SHA256 |
| --- | --- |
| adapter-skill-live-environment.png | `f65e27acf879c9dd239a9bbfd5e51fe68c35a206b68f321af97f4f0cfeee2494` |
| adapter-skill-live-pre-step-2.png | `1cd8fac97e284c0e2e74e6ea75b03472362174bffc705e7318f5f32103fa03c1` |
| adapter-skill-live.txt | `05d14dd488833365701938a9f9da74b1b9484387c5c50027a8b32f7a87217d45` |
