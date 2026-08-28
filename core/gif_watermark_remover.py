"""gif_watermark_remover — 动图去水印（GIF/WebP 逐帧抹除，保留动画）。

三种去除模式：
- fill   区域填充（推荐）：OpenCV inpaint 用周围像素重建水印区域，
         无 OpenCV 时退化为高斯模糊补丁
- crop   裁剪移除：水印贴边时直接裁掉所在边缘（画幅变小，最干净）
- median 帧间中值：静止水印 + 背景运动的动图，对区域逐像素取多帧
         中值还原背景（帧数 < 3 时自动退化为 fill）

画质约定（不压缩）：帧延时/循环次数原样保留；GIF 保存时用源图全局
调色板做最近色回映（dither 关闭），未处理区域与源图逐像素一致；
WebP 无损编码。纯 Pillow（+可选 OpenCV/numpy）实现，无 FFmpeg 依赖。
进度经 progress_cb(pct, msg) 上报；取消由回调抛 InterruptedError 实现
（TaskManager 的 prog 闭包在 cancel_task 后自动抛出）。
"""
import os

from PIL import Image, ImageFilter

# 支持的动图扩展名（静态 GIF/WebP 也能走同一流程，单帧正常处理）
SUPPORTED_EXTS = (".gif", ".webp")

# 裁剪模式判定"贴边"的容差（像素）：区域距边 ≤ 容差视为贴合
_EDGE_TOL = 8


def is_animated(path: str) -> bool:
    """是否为多帧动图（无法识别/静态图返回 False）。"""
    try:
        with Image.open(path) as im:
            return bool(getattr(im, "is_animated", False))
    except Exception:  # noqa: BLE001 - 打不开的文件交给任务层报错
        return False


def _load_frames(path):
    """拆帧为完整合成帧列表（RGBA）。

    返回 (frames, durations_ms, loop, palette_ref)。Pillow seek 时自动
    处理 disposal 合成，得到的每帧都是完整画布内容，无需自行管理增量
    绘制。palette_ref 是源图的全局调色板（P 模式参照图），保存时用它
    做逐像素最近色回映，未处理区域的颜色与源图完全一致（零重编码损失）。
    """
    frames, durations = [], []
    palette_ref = None
    loop = 0
    with Image.open(path) as im:
        loop = im.info.get("loop", 0)
        n = getattr(im, "n_frames", 1)
        for i in range(n):
            im.seek(i)
            if i == 0 and im.mode == "P":
                palette_ref = im.copy()
            frames.append(im.convert("RGBA"))
            durations.append(int(im.info.get("duration", 100)) or 100)
    return frames, durations, loop, palette_ref


def _clamp_region(region, size):
    """把水印区域钳制到画布内；无效区域返回 None。

    起点（x/y）落在画布外视为无效；宽高超出部分截断。
    """
    W, H = size
    try:
        x, y, w, h = (int(v) for v in region)
    except (TypeError, ValueError):
        return None
    if x >= W or y >= H or w <= 0 or h <= 0:
        return None
    x, y = max(0, x), max(0, y)
    w, h = min(w, W - x), min(h, H - y)
    return (x, y, w, h)


# ── fill：区域填充 ───────────────────────────────────
def _fill_region_cv(frame, region, radius=4):
    """OpenCV TELEA inpaint 填充（质量最好）。frame 为 RGB Image。"""
    import cv2
    import numpy as np

    x, y, w, h = region
    arr = cv2.cvtColor(np.asarray(frame), cv2.COLOR_RGB2BGR)
    mask = np.zeros(arr.shape[:2], dtype=np.uint8)
    mask[y:y + h, x:x + w] = 255
    out = cv2.inpaint(arr, mask, radius, cv2.INPAINT_TELEA)
    return Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))


def _fill_region_blur(frame, region):
    """无 OpenCV 的退化实现：区域外扩取高斯模糊补丁，只贴回内部。"""
    x, y, w, h = region
    W, H = frame.size
    pad = 8
    box = (max(0, x - pad), max(0, y - pad),
           min(W, x + w + pad), min(H, y + h + pad))
    patch = frame.crop(box).filter(ImageFilter.GaussianBlur(10))
    # 只贴回原区域，保留补丁边缘的原始像素做过渡，避免明显贴片痕迹
    inner = patch.crop((x - box[0], y - box[1],
                        x - box[0] + w, y - box[1] + h))
    frame.paste(inner, (x, y))
    return frame


def _fill_region(frame, region):
    try:
        return _fill_region_cv(frame, region)
    except ImportError:
        return _fill_region_blur(frame, region)


# ── crop：裁剪移除 ───────────────────────────────────
def _crop_box(size, region):
    """根据水印区域贴边情况计算裁剪框，返回 (x0, y0, x1, y1)。

    贴哪边裁哪边；区域不贴任何边时抛 ValueError（裁剪无法去除画面
    中部的水印，应改用 fill/median 模式）。
    """
    W, H = size
    x, y, w, h = region
    x0, y0, x1, y1 = 0, 0, W, H
    cut = False
    # 水平方向：贴右裁右、贴左裁左；横贯左右（横幅水印）则不动，
    # 交给垂直方向处理
    left, right = x <= _EDGE_TOL, x + w >= W - _EDGE_TOL
    if right and not left:
        x1 = x
        cut = True
    elif left and not right:
        x0 = x + w
        cut = True
    top, bottom = y <= _EDGE_TOL, y + h >= H - _EDGE_TOL
    if bottom and not top:
        y1 = y
        cut = True
    elif top and not bottom:
        y0 = y + h
        cut = True
    if not cut:
        raise ValueError(
            "裁剪模式要求水印区域贴住画面边缘（角落/边缘水印），"
            "画面中部水印请改用「区域填充」模式")
    return (x0, y0, x1, y1)


# ── median：帧间中值 ─────────────────────────────────
def _median_fill_frames(frames, region):
    """对区域逐像素取全帧中值（还原静止水印下的动态背景）。

    要求 ≥3 帧；帧太少时中值≈原像素，水印仍在，退化为逐帧 fill。
    """
    if len(frames) < 3:
        return None
    import numpy as np

    x, y, w, h = region
    stack = np.stack([np.asarray(f.convert("RGB"), dtype=np.uint8)
                      for f in frames])
    med = np.median(stack[:, y:y + h, x:x + w], axis=0).astype(np.uint8)
    out = []
    for f in frames:
        arr = np.asarray(f.convert("RGB"), dtype=np.uint8).copy()
        arr[y:y + h, x:x + w] = med
        out.append(Image.fromarray(arr))
    return out


# ── 保存 ─────────────────────────────────────────────
def _save_frames(frames, durations, loop, output_path, palette_ref=None):
    """按原延时/循环次数保存动图，不做额外画质压缩。

    GIF：优先用源图全局调色板做最近色回映（dither 关闭，未动区域
    颜色与源图逐像素一致）；无参照调色板时才退回逐帧自适应量化。
    WebP：无损编码。
    """
    ext = os.path.splitext(output_path)[1].lower() or ".gif"

    def _to_p(frame):
        if frame.mode == "P":
            return frame
        if palette_ref is not None:
            return frame.convert("RGB").quantize(
                palette=palette_ref, dither=Image.Dither.NONE)
        return frame.convert("RGB").quantize(
            colors=256, method=Image.MEDIANCUT)

    if ext == ".webp":
        frames[0].convert("RGB").save(
            output_path, format="WEBP", lossless=True, method=4,
            save_all=True, append_images=[f.convert("RGB") for f in frames[1:]],
            duration=durations, loop=loop)
    else:
        pal = [_to_p(f) for f in frames]
        pal[0].save(output_path, format="GIF", save_all=True,
                    append_images=pal[1:], duration=durations, loop=loop,
                    disposal=1, optimize=False)


# ── 主入口 ───────────────────────────────────────────
def remove_watermark(input_path, output_path, region, mode="fill",
                     progress_cb=None, cancel_check=None):
    """动图去水印主入口。成功返回 True，失败抛异常（任务层展示）。

    region      : (x, y, w, h) 水印区域像素坐标（自动钳制到画布内）
    mode        : "fill" | "crop" | "median"
    progress_cb : fn(pct:int, msg:str)；由调用方注入取消语义
    cancel_check: fn() -> bool，帧间检查点（可选，prog 抛中断为主）
    """
    if progress_cb is None:
        def progress_cb(_pct, _msg):
            pass
    frames, durations, loop, palette_ref = _load_frames(input_path)
    size = frames[0].size
    reg = _clamp_region(region, size)
    if reg is None:
        raise ValueError("水印区域无效：请填写画面范围内的 X/Y/宽/高")
    if not os.path.splitext(output_path)[1]:
        output_path += ".gif"

    def _cancelled():
        return bool(cancel_check and cancel_check())

    n = len(frames)
    if mode == "crop":
        box = _crop_box(size, reg)
        progress_cb(30, f"裁剪水印边缘…（{n} 帧）")
        frames = [f.crop(box) for f in frames]
    else:
        # median：一次性算全帧中值（帧数不足退化为逐帧 fill）
        med = _median_fill_frames(frames, reg) if mode == "median" else None
        out = []
        for i, f in enumerate(frames):
            if _cancelled():
                raise InterruptedError("已取消")
            out.append(med[i] if med else
                       _fill_region(f.convert("RGB"), reg))
            if i % 4 == 0 or i == n - 1:
                progress_cb(int(80 * (i + 1) / n),
                            f"逐帧去水印中…（{i + 1}/{n} 帧）")
        frames = out

    progress_cb(90, "正在合成动图…")
    _save_frames(frames, durations, loop, output_path, palette_ref)
    progress_cb(100, "去水印完成")
    return True
