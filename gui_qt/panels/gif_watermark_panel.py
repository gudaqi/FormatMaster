"""gif_watermark_panel — 动图去水印面板。

GIF/WebP 动图逐帧抹除水印并保留动画：区域填充（inpaint）/
裁剪移除/帧间中值三种模式。任务经 TaskManager 通用链路执行
core.gif_watermark_remover.remove_watermark（Pillow+OpenCV，不依赖 FFmpeg）。
"""
import os

from PySide6.QtWidgets import QHBoxLayout, QSpinBox, QWidget
from qfluentwidgets import CaptionLabel, ComboBox, FluentIcon

from core.gif_watermark_remover import remove_watermark
from gui_qt.i18n import tr
from gui_qt.components.form_widgets import FormGrid, FormSection
from gui_qt.components import toast
from gui_qt.panels.base_panel import BaseQtPanel
from gui_qt.panels.task_mixin import TaskPanelMixin
from gui_qt.widgets import ActionBar, FileListCard, OutputDirRow

ANIMATED_EXTS = {".gif", ".webp"}

# 模式标识与显示名（顺序即 ComboBox 顺序）
MODES = [
    ("fill", tr("区域填充（推荐）", "Region fill (recommended)")),
    ("crop", tr("裁剪移除", "Crop out")),
    ("median", tr("帧间中值", "Frame median")),
]

# 各模式的说明（按模式标识索引）
MODE_HINTS = {
    "fill": tr("用周围像素智能填充水印区域，保留原画幅尺寸，任意位置的水印都适用",
               "Inpaint the region from surrounding pixels; keeps original size, works anywhere"),
    "crop": tr("水印贴住画面边缘（角落水印）时直接裁掉该边缘，效果最干净，画幅会变小",
               "Crops off the edge where the watermark sits; cleanest but canvas shrinks"),
    "median": tr("适合「水印静止 + 背景运动」的动图：逐像素取多帧中值还原背景，背景静止时无效",
                 "For static watermark over moving background: per-pixel temporal median"),
}


class GifWatermarkPanelPage(BaseQtPanel, TaskPanelMixin):
    """动图去水印页。"""

    panel_key = "gif_watermark"
    need_ffmpeg = False  # Pillow + OpenCV 实现，无 FFmpeg 依赖

    # ── UI 构建 ──────────────────────────────────
    def build(self):
        lay = self.content_layout
        lay.addWidget(self.make_title(tr("动图去水印", "Animated watermark remover")))
        lay.addWidget(CaptionLabel(
            tr("抹除 GIF / WebP 动图上的水印并保留动画：框定水印区域，逐帧处理后按原节奏重新合成",
               "Erase watermarks from animated GIF/WebP while keeping the animation")))

        self.file_card = FileListCard(tr("文件列表", "Files"), file_exts=ANIMATED_EXTS)
        lay.addWidget(self.file_card)

        lay.addWidget(self._build_settings_card())

        out_card = FormSection(tr("输出目录", "Output folder"), FluentIcon.FOLDER)
        self.out_row = OutputDirRow()
        self.out_row.bind_file_list(self.file_card)
        out_card.add_widget(self.out_row)
        lay.addWidget(out_card)

        self.action_bar = ActionBar(tr("开始去水印", "Remove watermark"))
        lay.addWidget(self.action_bar)

        self._mode_changed()
        self._wire_tasks()

    def _build_settings_card(self):
        sec = FormSection(tr("去除设置", "Removal settings"), FluentIcon.ERASE_TOOL)

        self.cb_mode = ComboBox()
        for _key, name in MODES:
            self.cb_mode.addItem(name)
        self.cb_mode.currentIndexChanged.connect(self._mode_changed)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        h.addWidget(CaptionLabel(tr("去除模式", "Mode")))
        h.addWidget(self.cb_mode)
        h.addStretch(1)
        sec.add_widget(row)

        self.lb_hint = CaptionLabel("")
        self.lb_hint.setProperty("sec", True)
        self.lb_hint.setWordWrap(True)
        sec.add_widget(self.lb_hint)

        g = FormGrid(columns=4)
        self.sb_x = QSpinBox(); self.sb_x.setRange(0, 10000)
        self.sb_y = QSpinBox(); self.sb_y.setRange(0, 10000)
        self.sb_w = QSpinBox(); self.sb_w.setRange(1, 10000); self.sb_w.setValue(120)
        self.sb_h = QSpinBox(); self.sb_h.setRange(1, 10000); self.sb_h.setValue(60)
        g.add_field(tr("X", "X"), self.sb_x)
        g.add_field(tr("Y", "Y"), self.sb_y)
        g.add_field(tr("宽", "W"), self.sb_w)
        g.add_field(tr("高", "H"), self.sb_h)
        sec.add_layout(g)

        sec.add_widget(CaptionLabel(tr(
            "水印区域（像素坐标）：建议恰好框住水印，稍微留 1-2 像素余量",
            "Watermark region in pixels: frame the watermark snugly with 1-2px margin")))
        return sec

    def _mode_changed(self):
        key = self._mode_key()
        self.lb_hint.setText(MODE_HINTS[key])

    def _mode_key(self) -> str:
        i = self.cb_mode.currentIndex()
        return MODES[i][0] if 0 <= i < len(MODES) else "fill"

    # ── 参数/偏好 ────────────────────────────────
    def collect_params(self) -> dict:
        return {
            "mode": self._mode_key(),
            "region": (self.sb_x.value(), self.sb_y.value(),
                       self.sb_w.value(), self.sb_h.value()),
            "out_dir_combo": self.out_row.mode(),
            "out_dir_path": self.out_row.path(),
        }

    def collect_prefs(self) -> dict:
        return {
            "mode": self._mode_key(),
            "x": self.sb_x.value(), "y": self.sb_y.value(),
            "w": self.sb_w.value(), "h": self.sb_h.value(),
            "out_dir_combo": self.out_row.mode(),
            "out_dir_path": self.out_row.path(),
        }

    def apply_prefs(self, prefs: dict):
        if not prefs:
            return
        for i, (key, _name) in enumerate(MODES):
            if prefs.get("mode") == key:
                self.cb_mode.setCurrentIndex(i)
        for attr in ("x", "y", "w", "h"):
            v = prefs.get(attr)
            if isinstance(v, int):
                getattr(self, f"sb_{attr}").setValue(v)
        if prefs.get("out_dir_combo") == OutputDirRow.MODE_CUSTOM:
            self.out_row.set_state(OutputDirRow.MODE_CUSTOM,
                                   prefs.get("out_dir_path", ""))

    # ── 任务执行器 ───────────────────────────────
    def _runner(self, task, prog):
        p = task.params
        return remove_watermark(
            task.file_path, task.output_path,
            region=p.get("region", (0, 0, 120, 60)),
            mode=p.get("mode", "fill"),
            progress_cb=prog)

    def _make_task(self, f):
        params = self.collect_params()
        if params["mode"] != "crop":
            _x, _y, w, h = params["region"]
            if w <= 0 or h <= 0:
                toast.show_warning(self, tr("请设置有效的水印区域宽高",
                                            "Set a valid watermark region"))
                return None
        nm = os.path.splitext(os.path.basename(f))[0]
        ext = os.path.splitext(f)[1].lower() or ".gif"
        out_dir = self.out_row.resolve_dir(f)
        out_path = os.path.join(out_dir, nm + "_no_wm" + ext)
        return dict(
            name=f"{tr('动图去水印', 'Animated Watermark Remover')} - {os.path.basename(f)}",
            task_type="gif_watermark", file_path=f, output_path=out_path,
            params=params, runner=self._runner,
            history_type=tr("动图去水印", "Animated Watermark Remover"),
            history_target=tr("去水印", "Watermark Removal"),
            need_ffmpeg=False)

    def _start(self):
        self._submit_files()

    def _empty_hint(self):
        return tr("请先添加要去水印的 GIF / WebP 动图",
                  "Add animated GIF/WebP files first")
