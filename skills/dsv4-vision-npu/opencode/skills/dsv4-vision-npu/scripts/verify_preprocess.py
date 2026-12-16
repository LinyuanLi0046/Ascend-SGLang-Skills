#!/usr/bin/env python3
"""CPU-only checks for DeepSeek-V4-Flash-Vision-Exp preprocessing helpers."""

import argparse
import sys
from types import SimpleNamespace

import torch
from PIL import Image


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sglang-root", required=True)
    args = parser.parse_args()
    sys.path.insert(0, args.sglang_root + "/python")

    from sglang.srt.layers.attention.dsv4.visible_window import (
        compute_visible_window_overrides,
        image_span_aligned_extend_end,
    )
    from sglang.srt.layers.attention.dsv4.visible_window_sparse import (
        build_visible_window_sparse_rows,
    )
    from sglang.srt.multimodal.dsv4_flash_vision_image_processing import (
        IMAGE,
        IMAGE_END,
        IMAGE_NEW_LINE,
        IMAGE_PAD,
        IMAGE_START,
        build_image_block,
        load_image,
        num_block_tokens,
    )

    for start in range(4):
        types, perm = build_image_block(2, 3, start_pos=start)
        assert types.count(IMAGE) == len(perm) == 6, (start, types, perm)
        assert types.count(IMAGE_END) == 1
        assert types.count(IMAGE_NEW_LINE) == 2
        assert len(types) == num_block_tokens(2, 3, start)
        assert types[3 - start % 4] == IMAGE_START

    cfg = SimpleNamespace(
        vision_patch_size=14,
        vision_downsample_ratio=3,
        vision_max_n_token=384,
        vision_min_pixels=147456,
        vision_max_wh_ratio=8,
    )
    patches, n_vit_h, n_vit_w, n_llm_h, n_llm_w = load_image(
        Image.new("RGB", (640, 480), color=(20, 180, 20)), cfg
    )
    assert patches.dtype == torch.bfloat16
    assert tuple(patches.shape) == (n_vit_h * n_vit_w, 3, 14, 14)
    assert num_block_tokens(n_llm_h, n_llm_w, 0) <= cfg.vision_max_n_token

    class _Item:
        offsets = [(10, 21)]
        model_specific_data = {"types": [1, 2], "perm": [0]}

        def is_image(self):
            return True

    mm = SimpleNamespace(mm_items=[_Item()])
    assert image_span_aligned_extend_end(mm, 15) == 10
    starts, lens = compute_visible_window_overrides(
        mm_inputs=[mm],
        extend_prefix_lens=[0],
        extend_seq_lens=[30],
        swa_window=4,
        padded_num_tokens=30,
    )
    assert starts[11] == 8
    assert lens[11] == 14
    indices, lengths = build_visible_window_sparse_rows(
        [10], [1], width=4, num_tokens=2, device=torch.device("cpu")
    )
    assert indices.shape == (2, 1, 4)
    assert indices[1, 0].tolist() == [-1, -1, -1, -1]
    assert lengths[:, 0].tolist() == [1, 0]
    assert IMAGE_PAD == 1
    print("verify_preprocess: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
