# -*- coding: utf-8 -*-
"""动图去水印（gif_watermark_remover）测试。

用合成动图（移动红球 + 固定水印色块）验证三种模式的去除效果、
动画属性保留（帧数/延时/尺寸）与异常路径。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from PIL import Image, ImageDraw

from core.gif_watermark_remover import (
    _crop_box,
    _clamp_region,
    is_animated,
    remove_watermark,
)

W, H, N_FRAMES, DURATION = 320, 240, 20, 80
REGION = (270, 200, 46, 36)      # 右下角水印区域
WATERMARK_CENTER = (293, 218)


def _make_gif(tmp_path, name="src.gif", n=N_FRAMES):
    """合成测试动图：移动红球（背景运动）+ 固定蓝水印块。"""
    frames = []
    for i in range(n):
        im = Image.new("RGB", (W, H), (240, 240, 240))
        d = ImageDraw.Draw(im)
        cx = 20 + i * 14
        d.ellipse((cx, 100, cx + 40, 140), fill=(200, 30, 30))
        d.rectangle((270, 200, 316, 236), fill=(30, 30, 200))
        frames.append(im)
    src = str(tmp_path / name)
    frames[0].save(src, save_all=True, append_images=frames[1:],
                   duration=DURATION, loop=0)
    return src


def _pixel(path, pos, frame=0):
    with Image.open(path) as im:
        im.seek(frame)
        return im.convert("RGB").getpixel(pos)


def _total_duration(path):
    with Image.open(path) as im:
        t = 0
        for i in range(im.n_frames):
            im.seek(i)
            t += im.info.get("duration", 0)
        return t


@pytest.fixture(scope="module")
def src_gif(tmp_path_factory):
    return _make_gif(tmp_path_factory.mktemp("gif_wm"))


def test_is_animated(src_gif):
    assert is_animated(src_gif)


def test_fill_keeps_animation_and_erases(src_gif, tmp_path):
    out = str(tmp_path / "fill.gif")
    assert remove_watermark(src_gif, out, REGION, "fill")
    with Image.open(out) as im:
        assert im.is_animated and im.n_frames == N_FRAMES
        assert im.size == (W, H)
    px = _pixel(out, WATERMARK_CENTER)
    assert abs(px[2] - 30) > 60  # 水印蓝色已被抹除


def test_crop_shrinks_canvas_keeps_duration(src_gif, tmp_path):
    out = str(tmp_path / "crop.gif")
    assert remove_watermark(src_gif, out, REGION, "crop")
    with Image.open(out) as im:
        assert im.is_animated and im.size == (270, 200)
        assert im.n_frames >= N_FRAMES - 1  # 移出画面的相同帧允许合并
    assert _total_duration(out) == N_FRAMES * DURATION


def test_median_restores_static_watermark_region(src_gif, tmp_path):
    out = str(tmp_path / "median.gif")
    assert remove_watermark(src_gif, out, REGION, "median")
    with Image.open(out) as im:
        assert im.n_frames == N_FRAMES
    px = _pixel(out, WATERMARK_CENTER, frame=5)
    assert abs(px[2] - 30) > 60


def test_median_few_frames_falls_back(tmp_path):
    src = _make_gif(tmp_path, "few.gif", n=2)
    out = str(tmp_path / "few_out.gif")
    assert remove_watermark(src, out, REGION, "median")


def test_untouched_pixels_lossless(tmp_path):
    """画质不压缩：区域填充后，水印区域外的像素应与源图逐像素一致。"""
    src = _make_gif(tmp_path, "lossless.gif")
    out = str(tmp_path / "lossless_out.gif")
    assert remove_watermark(src, out, REGION, "fill")
    with Image.open(src) as s, Image.open(out) as o:
        assert s.n_frames == o.n_frames
        for i in range(s.n_frames):
            s.seek(i)
            o.seek(i)
            sa = s.convert("RGB")
            oa = o.convert("RGB")
            # 画布左上角远离水印区域，必须零损失
            for pos in ((5, 5), (100, 60), (10, 230)):
                assert sa.getpixel(pos) == oa.getpixel(pos), \
                    f"帧{i} 位置{pos} 颜色被重编码改变"


def test_webp_lossless(tmp_path):
    frames = []
    for i in range(3):
        im = Image.new("RGB", (W, H), (245, 245, 245))
        ImageDraw.Draw(im).ellipse((i * 10, 50, i * 10 + 20, 70),
                                   fill=(200, 30, 30))
        frames.append(im)
    src = str(tmp_path / "src.webp")
    frames[0].save(src, save_all=True, append_images=frames[1:],
                   duration=DURATION, loop=0)
    out = str(tmp_path / "out.webp")
    assert remove_watermark(src, out, (0, 0, 5, 5), "fill")
    # 无损编码：远离处理区域的背景像素应精确还原
    with Image.open(src) as s, Image.open(out) as o:
        s.seek(0)
        o.seek(0)
        assert s.convert("RGB").getpixel((150, 120)) == \
            o.convert("RGB").getpixel((150, 120))


def test_crop_requires_edge_region(src_gif, tmp_path):
    with pytest.raises(ValueError):
        remove_watermark(src_gif, str(tmp_path / "bad.gif"),
                         (100, 100, 40, 40), "crop")


def test_crop_box_axes():
    # 右下角 → 右、下都裁
    assert _crop_box((320, 240), (270, 200, 46, 36)) == (0, 0, 270, 200)
    # 左上角 → 左、上都裁
    assert _crop_box((320, 240), (0, 0, 46, 36)) == (46, 36, 320, 240)
    # 居中不贴边 → 报错
    with pytest.raises(ValueError):
        _crop_box((320, 240), (100, 100, 40, 40))


def test_clamp_region():
    assert _clamp_region((300, 220, 500, 500), (320, 240)) == (300, 220, 20, 20)
    assert _clamp_region((5000, 0, 10, 10), (320, 240)) is None   # 起点出界
    assert _clamp_region((0, 0, 0, 10), (320, 240)) is None       # 宽为 0
    assert _clamp_region(("a", 0, 10, 10), (320, 240)) is None    # 非数字


def test_cancel_check_raises(src_gif, tmp_path):
    with pytest.raises(InterruptedError):
        remove_watermark(src_gif, str(tmp_path / "c.gif"), REGION, "fill",
                         cancel_check=lambda: True)


def test_static_single_frame(tmp_path):
    src = _make_gif(tmp_path, "static.gif", n=1)
    out = str(tmp_path / "static_out.gif")
    assert remove_watermark(src, out, REGION, "fill")


def test_animated_webp_roundtrip(tmp_path):
    frames = []
    for i in range(5):  # 帧间有差异，避免相同帧被合并
        im = Image.new("RGB", (W, H), (240, 240, 240))
        ImageDraw.Draw(im).ellipse((i * 10, 50, i * 10 + 20, 70),
                                   fill=(200, 30, 30))
        frames.append(im)
    src = str(tmp_path / "src.webp")
    frames[0].save(src, save_all=True, append_images=frames[1:],
                   duration=DURATION, loop=0)
    out = str(tmp_path / "out.webp")
    assert remove_watermark(src, out, REGION, "fill")
    with Image.open(out) as im:
        assert im.is_animated and im.n_frames == 5 and im.size == (W, H)
