"""Native PySide6 Desktop GUI for InkGuard-CMYK with drag-and-drop batch processing & live CMYK eyedropper."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QThread, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QFont, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import __app_name__, __version__
from .engine import (
    InkStats,
    PrepressConfig,
    cmyk_u8_to_pct,
    cmyk_u8_to_rgb_preview,
    find_available_cmyk_profiles,
    process_cmyk_u8,
    render_four_color_black_preview,
    render_plate_preview,
    render_tac_heatmap_preview,
)
from .processor import (
    ProcessResult,
    collect_input_files,
    load_preview_cmyk_u8,
    process_file,
    write_batch_report,
)


DARK_QSS = """
QMainWindow, QWidget {
    background-color: #181a1f;
    color: #e6e8ec;
    font-family: -apple-system, "PingFang TC", "Noto Sans TC", "Segoe UI", sans-serif;
    font-size: 13px;
}
QGroupBox {
    border: 1px solid #2d313a;
    border-radius: 8px;
    margin-top: 10px;
    padding: 10px 10px 8px 10px;
    font-weight: 600;
    color: #c8d0dc;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 6px;
}
QPushButton {
    background-color: #272b34;
    border: 1px solid #3a404d;
    border-radius: 6px;
    padding: 6px 12px;
    color: #eef1f6;
}
QPushButton:hover {
    background-color: #323846;
    border-color: #4c566a;
}
QPushButton:pressed {
    background-color: #222630;
}
QPushButton:checked {
    background-color: #2563eb;
    border-color: #3b82f6;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#PrimaryBtn {
    background-color: #2563eb;
    border: 1px solid #3b82f6;
    color: #ffffff;
    font-size: 14px;
    font-weight: 700;
    padding: 10px 16px;
    border-radius: 8px;
}
QPushButton#PrimaryBtn:hover {
    background-color: #1d4ed8;
}
QPushButton#PrimaryBtn:disabled {
    background-color: #2b3447;
    border-color: #354159;
    color: #7d89a0;
}
QTableWidget {
    background-color: #131519;
    alternate-background-color: #1a1d24;
    border: 1px solid #2d313a;
    border-radius: 6px;
    gridline-color: #252932;
    selection-background-color: #1e3a8a;
}
QHeaderView::section {
    background-color: #21252d;
    color: #b7c0ce;
    padding: 6px;
    border: none;
    border-bottom: 1px solid #2d313a;
    font-weight: 600;
}
QComboBox, QSpinBox, QLineEdit {
    background-color: #131519;
    border: 1px solid #343945;
    border-radius: 5px;
    padding: 4px 8px;
    color: #eef1f6;
}
QComboBox:hover, QSpinBox:hover, QLineEdit:hover {
    border-color: #4f596e;
}
QProgressBar {
    background-color: #131519;
    border: 1px solid #2d313a;
    border-radius: 5px;
    text-align: center;
    height: 18px;
}
QProgressBar::chunk {
    background-color: #2563eb;
    border-radius: 4px;
}
QFrame#DropZone {
    background-color: #13161c;
    border: 2px dashed #3b4456;
    border-radius: 10px;
}
QFrame#EyedropperBar {
    background-color: #121418;
    border: 1px solid #2b303a;
    border-radius: 6px;
}
QStatusBar {
    background-color: #14161a;
    border-top: 1px solid #282c34;
    color: #9ba5b5;
}
"""


def pil_to_qpixmap(im: Image.Image) -> QPixmap:
    """Convert a Pillow RGB Image into a Qt QPixmap cleanly."""
    rgb = im.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg.copy())


class PreviewCanvas(QLabel):
    """Interactive image preview widget with live mouse hover CMYK eyedropper sampling."""

    pixelHovered = Signal(int, int)
    pixelLeft = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMouseTracking(True)
        self.setMinimumSize(420, 360)
        self.setStyleSheet("background-color: #111317; border: 1px solid #2a2e37; border-radius: 8px;")
        self._pixmap: Optional[QPixmap] = None
        self._img_w: int = 0
        self._img_h: int = 0
        self._target_rect: QRect = QRect()
        self.setText("將客戶圖檔或資料夾拖曳到視窗任何位置\n支援：JPG / PNG / TIFF / PSD / PDF")

    def set_preview_pixmap(self, pixmap: QPixmap, orig_w: int, orig_h: int) -> None:
        self._pixmap = pixmap
        self._img_w = orig_w
        self._img_h = orig_h
        self.setText("")
        self.update()

    def clear_preview(self, message: str = "將客戶圖檔或資料夾拖曳到視窗任何位置\n支援：JPG / PNG / TIFF / PSD / PDF") -> None:
        self._pixmap = None
        self._img_w = 0
        self._img_h = 0
        self.setText(message)
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._pixmap is None or self._pixmap.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        margin = 10
        avail = self.rect().adjusted(margin, margin, -margin, -margin)
        scaled = self._pixmap.scaled(
            avail.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        x = avail.x() + (avail.width() - scaled.width()) // 2
        y = avail.y() + (avail.height() - scaled.height()) // 2
        self._target_rect = QRect(x, y, scaled.width(), scaled.height())
        painter.drawPixmap(self._target_rect, scaled)
        painter.end()

    def mouseMoveEvent(self, event) -> None:
        if self._pixmap and self._img_w > 0 and self._target_rect.contains(event.position().toPoint()):
            pt = event.position().toPoint()
            rx = (pt.x() - self._target_rect.x()) / max(1, self._target_rect.width())
            ry = (pt.y() - self._target_rect.y()) / max(1, self._target_rect.height())
            px = min(self._img_w - 1, max(0, int(rx * self._img_w)))
            py = min(self._img_h - 1, max(0, int(ry * self._img_h)))
            self.pixelHovered.emit(px, py)
        else:
            self.pixelLeft.emit()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self.pixelLeft.emit()
        super().leaveEvent(event)


class PreviewWorker(QThread):
    """Loads & processes a preview CMYK image off the UI thread."""

    finishedPreview = Signal(str, object, object, object, object, str)

    def __init__(self, file_path: Path, config: PrepressConfig) -> None:
        super().__init__()
        self.file_path = file_path
        self.config = config

    def run(self) -> None:
        try:
            before_cmyk, meta = load_preview_cmyk_u8(self.file_path, self.config, max_preview_dim=1200)
            after_cmyk, before_stats, after_stats = process_cmyk_u8(before_cmyk, self.config)
            self.finishedPreview.emit(str(self.file_path), before_cmyk, after_cmyk, before_stats, after_stats, "")
        except Exception as exc:
            self.finishedPreview.emit(str(self.file_path), None, None, None, None, str(exc))


class BatchWorker(QThread):
    """Processes all queued files in background with progress updates."""

    fileProgress = Signal(int, int, object)
    batchFinished = Signal(list)

    def __init__(
        self,
        files: List[Path],
        output_dir: Optional[Path],
        config: PrepressConfig,
        save_report: bool = True,
    ) -> None:
        super().__init__()
        self.files = files
        self.output_dir = output_dir
        self.config = config
        self.save_report = save_report

    def run(self) -> None:
        results: List[ProcessResult] = []
        total = len(self.files)
        for idx, fpath in enumerate(self.files):
            res = process_file(fpath, output_dir=self.output_dir, config=self.config)
            results.append(res)
            self.fileProgress.emit(idx, total, res)

        if self.save_report and results:
            report_dir = self.output_dir if self.output_dir else results[0].output_path.parent
            try:
                write_batch_report(results, report_dir / "InkGuard_Prepress_Report.json")
            except Exception:
                pass
        self.batchFinished.emit(results)


class InkGuardWindow(QMainWindow):
    """Main Desktop Application Window."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{__app_name__} v{__version__} — 印前四色黑轉 K100 & 總墨量降墨工具")
        self.resize(1320, 820)
        self.setAcceptDrops(True)

        self.queued_files: List[Path] = []
        self.file_results: Dict[str, ProcessResult] = {}
        self.current_file: Optional[Path] = None
        self.before_cmyk: Optional[np.ndarray] = None
        self.after_cmyk: Optional[np.ndarray] = None
        self.before_stats: Optional[InkStats] = None
        self.after_stats: Optional[InkStats] = None
        self.current_view_mode: str = "heatmap_before"

        self._preview_worker: Optional[PreviewWorker] = None
        self._batch_worker: Optional[BatchWorker] = None

        self._build_ui()
        self.setStyleSheet(DARK_QSS)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(12, 10, 12, 8)
        root_layout.setSpacing(8)

        # Header bar
        header = QHBoxLayout()
        title_lbl = QLabel(f"InkGuard-CMYK  v{__version__}")
        title_lbl.setStyleSheet("font-size: 18px; font-weight: 700; color: #ffffff;")
        subtitle_lbl = QLabel("開源印前工具：四色黑自動轉純 K100 · GCR 智慧降低總墨值 ≤ 300%")
        subtitle_lbl.setStyleSheet("color: #93a1b5; font-size: 12px; margin-left: 8px;")
        header.addWidget(title_lbl)
        header.addWidget(subtitle_lbl)
        header.addStretch(1)
        root_layout.addLayout(header)

        # Main 3-column splitter: [Left Queue] | [Center Preview] | [Right Settings]
        splitter = QSplitter(Qt.Orientation.Horizontal)
        root_layout.addWidget(splitter, 1)

        # === LEFT PANEL: Drag-and-Drop Queue ===
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 6, 0)
        left_layout.setSpacing(8)

        drop_frame = QFrame()
        drop_frame.setObjectName("DropZone")
        drop_l = QVBoxLayout(drop_frame)
        drop_l.setContentsMargins(10, 12, 10, 12)
        drop_lbl = QLabel("拖曳圖檔或資料夾到這裡\n支援 JPG / PNG / TIFF / PSD / PDF")
        drop_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drop_lbl.setStyleSheet("color: #a8b5c9; font-weight: 600;")
        drop_l.addWidget(drop_lbl)

        btn_row = QHBoxLayout()
        self.btn_add_files = QPushButton("＋ 加入檔案")
        self.btn_add_folder = QPushButton("＋ 加入資料夾")
        self.btn_clear = QPushButton("清空")
        self.btn_add_files.clicked.connect(self._on_add_files)
        self.btn_add_folder.clicked.connect(self._on_add_folder)
        self.btn_clear.clicked.connect(self._on_clear_queue)
        btn_row.addWidget(self.btn_add_files)
        btn_row.addWidget(self.btn_add_folder)
        btn_row.addWidget(self.btn_clear)
        drop_l.addLayout(btn_row)
        left_layout.addWidget(drop_frame)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["檔案名稱", "狀態", "原最高墨量", "修正後"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.itemSelectionChanged.connect(self._on_table_selection_changed)
        left_layout.addWidget(self.table, 1)

        left_panel.setMinimumWidth(300)
        splitter.addWidget(left_panel)

        # === CENTER PANEL: Preview + Eyedropper + Diagnostics ===
        center_panel = QWidget()
        center_layout = QVBoxLayout(center_panel)
        center_layout.setContentsMargins(6, 0, 6, 0)
        center_layout.setSpacing(8)

        # View Mode Switcher Buttons
        view_bar = QHBoxLayout()
        view_bar.setSpacing(4)
        self.view_buttons: Dict[str, QPushButton] = {}
        modes = [
            ("before", "原圖"),
            ("after", "修正後"),
            ("heatmap_before", "超標熱圖(前)"),
            ("heatmap_after", "超標熱圖(後)"),
            ("fcb", "四色黑區"),
            ("cmy_no_k_after", "關K版檢查"),
            ("k_after", "單看K版"),
        ]
        for key, label in modes:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked, m=key: self._set_view_mode(m))
            self.view_buttons[key] = btn
            view_bar.addWidget(btn)
        self.view_buttons[self.current_view_mode].setChecked(True)
        center_layout.addLayout(view_bar)

        # Interactive Preview Canvas
        self.canvas = PreviewCanvas()
        self.canvas.pixelHovered.connect(self._on_pixel_hovered)
        self.canvas.pixelLeft.connect(self._on_pixel_left)
        center_layout.addWidget(self.canvas, 1)

        # Live Hover CMYK Eyedropper Readout Bar
        eye_frame = QFrame()
        eye_frame.setObjectName("EyedropperBar")
        eye_l = QHBoxLayout(eye_frame)
        eye_l.setContentsMargins(10, 7, 10, 7)
        self.lbl_eyedropper = QLabel("🔍 滑鼠移到預覽圖上即可即時讀取該點【修正前 vs 修正後】CMYK 與總墨量 %")
        self.lbl_eyedropper.setStyleSheet("font-family: Menlo, Consolas, monospace; font-size: 12px; color: #cbd5e1;")
        eye_l.addWidget(self.lbl_eyedropper)
        center_layout.addWidget(eye_frame)

        # Stats comparison cards
        stats_box = QHBoxLayout()
        self.lbl_stats_before = QLabel("修正前：尚無檔案")
        self.lbl_stats_after = QLabel("修正後：—")
        for lbl in (self.lbl_stats_before, self.lbl_stats_after):
            lbl.setStyleSheet(
                "background-color: #14171d; border: 1px solid #2b303a; border-radius: 6px; padding: 8px 10px; font-size: 12px;"
            )
            lbl.setWordWrap(True)
            lbl.setMinimumHeight(74)
            lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        stats_box.addWidget(self.lbl_stats_before, 1)
        stats_box.addWidget(self.lbl_stats_after, 1)
        center_layout.addLayout(stats_box)

        splitter.addWidget(center_panel)

        # === RIGHT PANEL: Prepress Settings & Batch Export ===
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(8)

        # 1. Total Ink Coverage Settings
        tac_group = QGroupBox("總墨量上限設定（TAC / TIC）")
        tac_l = QVBoxLayout(tac_group)
        tac_row = QHBoxLayout()
        self.slider_tac = QSlider(Qt.Orientation.Horizontal)
        self.slider_tac.setRange(200, 340)
        self.slider_tac.setValue(300)
        self.spin_tac = QSpinBox()
        self.spin_tac.setRange(200, 340)
        self.spin_tac.setValue(300)
        self.spin_tac.setSuffix(" %")
        self.slider_tac.valueChanged.connect(self.spin_tac.setValue)
        self.spin_tac.valueChanged.connect(self.slider_tac.setValue)
        self.spin_tac.valueChanged.connect(self._on_config_changed)
        tac_row.addWidget(self.slider_tac, 1)
        tac_row.addWidget(self.spin_tac)
        tac_l.addLayout(tac_row)

        preset_row = QHBoxLayout()
        for val, text in ((240, "240% 道林"), (280, "280% 銅版"), (300, "300% 標準")):
            pbtn = QPushButton(text)
            pbtn.setStyleSheet("padding: 4px 6px; font-size: 11px;")
            pbtn.clicked.connect(lambda checked, v=val: self.spin_tac.setValue(v))
            preset_row.addWidget(pbtn)
        tac_l.addLayout(preset_row)
        right_layout.addWidget(tac_group)

        # 2. 4-Color Black Settings
        k100_group = QGroupBox("四色黑轉純 K100 設定")
        k100_l = QGridLayout(k100_group)
        k100_l.addWidget(QLabel("轉換模式："), 0, 0)
        self.combo_k100 = QComboBox()
        self.combo_k100.addItem("智慧轉純 K100（保留彩色）", "smart")
        self.combo_k100.addItem("強力全圖純 K（QR/黑白稿）", "strict")
        self.combo_k100.addItem("關閉（僅降低總墨量）", "off")
        self.combo_k100.currentIndexChanged.connect(self._on_config_changed)
        k100_l.addWidget(self.combo_k100, 0, 1)

        k100_l.addWidget(QLabel("中性色容差："), 1, 0)
        self.spin_neutral = QSpinBox()
        self.spin_neutral.setRange(5, 40)
        self.spin_neutral.setValue(18)
        self.spin_neutral.setSuffix(" %")
        self.spin_neutral.setToolTip("C/M/Y 最大差距小於此值時視為中性灰黑（建議 15%~20%）")
        self.spin_neutral.valueChanged.connect(self._on_config_changed)
        k100_l.addWidget(self.spin_neutral, 1, 1)

        k100_l.addWidget(QLabel("黑度門檻："), 2, 0)
        self.spin_black_th = QSpinBox()
        self.spin_black_th.setRange(30, 95)
        self.spin_black_th.setValue(65)
        self.spin_black_th.setSuffix(" %")
        self.spin_black_th.setToolTip("等效黑度超過此值才進行四色黑轉純 K")
        self.spin_black_th.valueChanged.connect(self._on_config_changed)
        k100_l.addWidget(self.spin_black_th, 2, 1)
        right_layout.addWidget(k100_group)

        # 3. ICC & Output Settings
        out_group = QGroupBox("CMYK 描述檔與輸出設定")
        out_l = QGridLayout(out_group)

        out_l.addWidget(QLabel("CMYK ICC："), 0, 0)
        self.combo_icc = QComboBox()
        self.combo_icc.addItem("自動偵測 (JapanColor / FOGRA)", None)
        for name, path in find_available_cmyk_profiles():
            self.combo_icc.addItem(name, path)
        self.combo_icc.currentIndexChanged.connect(self._on_config_changed)
        out_l.addWidget(self.combo_icc, 0, 1)

        out_l.addWidget(QLabel("點陣輸出："), 1, 0)
        self.combo_fmt = QComboBox()
        self.combo_fmt.addItem("CMYK TIFF（LZW 無損，推薦）", "tiff")
        self.combo_fmt.addItem("CMYK PDF（直接送印）", "pdf")
        self.combo_fmt.addItem("CMYK JPG（96% 高品質）", "jpg")
        out_l.addWidget(self.combo_fmt, 1, 1)

        out_l.addWidget(QLabel("PDF 修正："), 2, 0)
        self.combo_pdf_mode = QComboBox()
        self.combo_pdf_mode.addItem("智慧保留向量 + 修正圖片", "smart")
        self.combo_pdf_mode.addItem("300 DPI CMYK 強制重算降墨", "rasterize")
        out_l.addWidget(self.combo_pdf_mode, 2, 1)

        out_l.addWidget(QLabel("輸出位置："), 3, 0)
        dir_row = QHBoxLayout()
        self.edit_out_dir = QLineEdit()
        self.edit_out_dir.setPlaceholderText("預設：原檔同資料夾")
        btn_browse_out = QPushButton("選擇")
        btn_browse_out.setStyleSheet("padding: 4px 8px;")
        btn_browse_out.clicked.connect(self._on_choose_output_dir)
        dir_row.addWidget(self.edit_out_dir, 1)
        dir_row.addWidget(btn_browse_out)
        out_l.addLayout(dir_row, 3, 1)

        self.chk_report = QCheckBox("同時輸出 JSON 印前檢測報告")
        self.chk_report.setChecked(True)
        out_l.addWidget(self.chk_report, 4, 0, 1, 2)
        right_layout.addWidget(out_group)

        right_layout.addStretch(1)

        # Progress & Export Buttons
        self.progress = QProgressBar()
        self.progress.setValue(0)
        right_layout.addWidget(self.progress)

        self.btn_run = QPushButton("開始批次修正並輸出（K100 + ≤300%）")
        self.btn_run.setObjectName("PrimaryBtn")
        self.btn_run.clicked.connect(self._on_run_batch)
        right_layout.addWidget(self.btn_run)

        self.btn_open_out = QPushButton("在 Finder 開啟輸出資料夾")
        self.btn_open_out.clicked.connect(self._on_open_output_folder)
        right_layout.addWidget(self.btn_open_out)

        right_panel.setMinimumWidth(310)
        right_panel.setMaximumWidth(370)
        splitter.addWidget(right_panel)

        splitter.setSizes([330, 640, 330])

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("就緒 — 請拖曳客戶圖檔（JPG/PNG/TIFF/PSD/PDF）到視窗中開始檢測與降墨")

    def get_config(self) -> PrepressConfig:
        return PrepressConfig(
            max_tac=float(self.spin_tac.value()),
            k100_mode=self.combo_k100.currentData(),
            neutral_tolerance=float(self.spin_neutral.value()),
            black_threshold=float(self.spin_black_th.value()),
            cmyk_icc_profile=self.combo_icc.currentData(),
            output_format=self.combo_fmt.currentData(),
            pdf_mode=self.combo_pdf_mode.currentData(),
        )

    # --- Drag & Drop Handlers ---
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        raw_paths = [u.toLocalFile() for u in urls if u.isLocalFile()]
        self._add_paths(raw_paths)

    def _add_paths(self, raw_paths: List[str]) -> None:
        new_files = collect_input_files(raw_paths)
        existing = {str(p) for p in self.queued_files}
        added = 0
        for p in new_files:
            if str(p) not in existing:
                self.queued_files.append(p)
                existing.add(str(p))
                row = self.table.rowCount()
                self.table.insertRow(row)
                self.table.setItem(row, 0, QTableWidgetItem(p.name))
                self.table.setItem(row, 1, QTableWidgetItem("待處理"))
                self.table.setItem(row, 2, QTableWidgetItem("—"))
                self.table.setItem(row, 3, QTableWidgetItem("—"))
                added += 1

        if added > 0:
            self.status_bar.showMessage(f"已加入 {added} 個檔案（目前清單共 {len(self.queued_files)} 個）")
            if self.table.currentRow() < 0 and self.table.rowCount() > 0:
                self.table.selectRow(0)
        elif raw_paths:
            self.status_bar.showMessage("未找到支援的新圖檔（支援 JPG / PNG / TIFF / PSD / PDF）")

    def _on_add_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "選擇客戶圖檔",
            str(Path.home() / "Desktop"),
            "印刷圖檔 (*.jpg *.jpeg *.png *.tif *.tiff *.psd *.pdf *.bmp *.webp);;所有檔案 (*)",
        )
        if files:
            self._add_paths(files)

    def _on_add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "選擇資料夾", str(Path.home() / "Desktop"))
        if folder:
            self._add_paths([folder])

    def _on_clear_queue(self) -> None:
        self.queued_files.clear()
        self.file_results.clear()
        self.table.setRowCount(0)
        self.current_file = None
        self.before_cmyk = None
        self.after_cmyk = None
        self.canvas.clear_preview()
        self.lbl_stats_before.setText("修正前：尚無檔案")
        self.lbl_stats_after.setText("修正後：—")
        self.progress.setValue(0)
        self.status_bar.showMessage("已清空清單")

    def _on_choose_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "選擇輸出資料夾", str(Path.home() / "Desktop"))
        if folder:
            self.edit_out_dir.setText(folder)

    def _on_table_selection_changed(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self.queued_files):
            return
        self.current_file = self.queued_files[row]
        self._trigger_preview_load()

    def _on_config_changed(self) -> None:
        if self.before_cmyk is not None and self.current_file is not None:
            # Fast live recomputation on cached CMYK preview!
            cfg = self.get_config()
            self.after_cmyk, self.before_stats, self.after_stats = process_cmyk_u8(self.before_cmyk, cfg)
            self._refresh_preview_display()
            self._refresh_stats_cards()
            row = self.table.currentRow()
            if row >= 0 and self.before_stats and self.after_stats:
                self._update_row_metrics(row, self.before_stats, self.after_stats)

    def _trigger_preview_load(self) -> None:
        if self.current_file is None:
            return
        self.canvas.clear_preview(f"正在載入並分析 CMYK 分色...\n{self.current_file.name}")
        self.status_bar.showMessage(f"正在分析：{self.current_file.name}")
        cfg = self.get_config()
        if self._preview_worker and self._preview_worker.isRunning():
            self._preview_worker.terminate()
            self._preview_worker.wait()
        self._preview_worker = PreviewWorker(self.current_file, cfg)
        self._preview_worker.finishedPreview.connect(self._on_preview_ready)
        self._preview_worker.start()

    def _on_preview_ready(
        self,
        path_str: str,
        before_cmyk,
        after_cmyk,
        before_stats,
        after_stats,
        err: str,
    ) -> None:
        if not self.current_file or str(self.current_file) != path_str:
            return
        if err:
            self.canvas.clear_preview(f"預覽失敗：\n{err}")
            self.status_bar.showMessage(f"分析失敗：{err}")
            return

        self.before_cmyk = before_cmyk
        self.after_cmyk = after_cmyk
        self.before_stats = before_stats
        self.after_stats = after_stats
        self._refresh_preview_display()
        self._refresh_stats_cards()

        row = self.table.currentRow()
        if row >= 0 and before_stats and after_stats:
            self._update_row_metrics(row, before_stats, after_stats)
        self.status_bar.showMessage(f"已載入：{self.current_file.name}")

    def _set_view_mode(self, mode: str) -> None:
        self.current_view_mode = mode
        for key, btn in self.view_buttons.items():
            btn.setChecked(key == mode)
        self._refresh_preview_display()

    def _refresh_preview_display(self) -> None:
        if self.before_cmyk is None or self.after_cmyk is None:
            return
        cfg = self.get_config()
        mode = self.current_view_mode
        if mode == "before":
            pil_im = cmyk_u8_to_rgb_preview(self.before_cmyk, cfg.cmyk_icc_profile)
        elif mode == "after":
            pil_im = cmyk_u8_to_rgb_preview(self.after_cmyk, cfg.cmyk_icc_profile)
        elif mode == "heatmap_before":
            pil_im = render_tac_heatmap_preview(self.before_cmyk, cfg.max_tac, cfg.cmyk_icc_profile)
        elif mode == "heatmap_after":
            pil_im = render_tac_heatmap_preview(self.after_cmyk, cfg.max_tac, cfg.cmyk_icc_profile)
        elif mode == "fcb":
            pil_im = render_four_color_black_preview(self.before_cmyk, cfg)
        elif mode == "cmy_no_k_after":
            pil_im = render_plate_preview(self.after_cmyk, "CMY_NO_K")
        elif mode == "k_after":
            pil_im = render_plate_preview(self.after_cmyk, "K")
        else:
            pil_im = cmyk_u8_to_rgb_preview(self.after_cmyk, cfg.cmyk_icc_profile)

        h, w, _ = self.before_cmyk.shape
        self.canvas.set_preview_pixmap(pil_to_qpixmap(pil_im), w, h)

    def _refresh_stats_cards(self) -> None:
        if not self.before_stats or not self.after_stats:
            return
        bs, as_ = self.before_stats, self.after_stats
        lim = bs.tac_limit
        b_color = "#f87171" if bs.max_tac > lim + 0.05 else "#4ade80"
        a_color = "#4ade80" if as_.max_tac <= lim + 0.05 else "#f87171"

        self.lbl_stats_before.setText(
            f"<b>修正前檢測</b><br>"
            f"最高總墨量：<span style='color:{b_color}; font-weight:700;'>{bs.max_tac:.1f}%</span>"
            f"（超標區：{bs.over_tac_ratio:.2f}%）<br>"
            f"四色黑佔比：<span style='color:#fb923c; font-weight:700;'>{bs.four_color_black_ratio:.2f}%</span>"
            f" ｜ 單版最高 C:{bs.max_c:.0f} M:{bs.max_m:.0f} Y:{bs.max_y:.0f} K:{bs.max_k:.0f}"
        )
        self.lbl_stats_after.setText(
            f"<b>修正後結果（上限 {lim:.0f}%）</b><br>"
            f"最高總墨量：<span style='color:{a_color}; font-weight:700;'>{as_.max_tac:.1f}%</span>"
            f"（超標區：{as_.over_tac_ratio:.2f}%）<br>"
            f"剩餘四色黑：<span style='color:#4ade80; font-weight:700;'>{as_.four_color_black_ratio:.2f}%</span>"
            f" ｜ 單版最高 C:{as_.max_c:.0f} M:{as_.max_m:.0f} Y:{as_.max_y:.0f} K:{as_.max_k:.0f}"
        )

    def _update_row_metrics(self, row: int, before_s: InkStats, after_s: InkStats) -> None:
        b_item = QTableWidgetItem(f"{before_s.max_tac:.0f}%")
        if before_s.max_tac > before_s.tac_limit + 0.05:
            b_item.setForeground(QColor("#f87171"))
        else:
            b_item.setForeground(QColor("#94a3b8"))
        self.table.setItem(row, 2, b_item)

        a_item = QTableWidgetItem(f"{after_s.max_tac:.0f}%")
        a_item.setForeground(QColor("#4ade80") if after_s.max_tac <= after_s.tac_limit + 0.05 else QColor("#f87171"))
        self.table.setItem(row, 3, a_item)

    def _on_pixel_hovered(self, x: int, y: int) -> None:
        if self.before_cmyk is None or self.after_cmyk is None:
            return
        b = self.before_cmyk[y, x].astype(np.float32) * (100.0 / 255.0)
        a = self.after_cmyk[y, x].astype(np.float32) * (100.0 / 255.0)
        b_tac = float(b.sum())
        a_tac = float(a.sum())
        lim = float(self.spin_tac.value())
        b_flag = "⚠️" if b_tac > lim + 0.1 else ""
        a_flag = "✅" if a_tac <= lim + 0.1 else "⚠️"
        self.lbl_eyedropper.setText(
            f"前 C:{b[0]:.0f} M:{b[1]:.0f} Y:{b[2]:.0f} K:{b[3]:.0f} (總{b_tac:.0f}%{b_flag})  ➜  "
            f"後 C:{a[0]:.0f} M:{a[1]:.0f} Y:{a[2]:.0f} K:{a[3]:.0f} (總{a_tac:.0f}%{a_flag})"
        )

    def _on_pixel_left(self) -> None:
        self.lbl_eyedropper.setText("🔍 滑鼠移到預覽圖上即可即時讀取該點【修正前 vs 修正後】CMYK 與總墨量 %")

    # --- Batch Processing ---
    def _on_run_batch(self) -> None:
        if not self.queued_files:
            QMessageBox.information(self, "尚未加入檔案", "請先拖曳或選擇要處理的客戶圖檔（JPG/PNG/TIFF/PSD/PDF）。")
            return
        out_dir_text = self.edit_out_dir.text().strip()
        out_dir = Path(out_dir_text) if out_dir_text else None
        cfg = self.get_config()

        self.btn_run.setEnabled(False)
        self.progress.setRange(0, len(self.queued_files))
        self.progress.setValue(0)
        self.status_bar.showMessage("開始批次處理，請稍候...")

        self._batch_worker = BatchWorker(
            files=list(self.queued_files),
            output_dir=out_dir,
            config=cfg,
            save_report=self.chk_report.isChecked(),
        )
        self._batch_worker.fileProgress.connect(self._on_batch_progress)
        self._batch_worker.batchFinished.connect(self._on_batch_finished)
        self._batch_worker.start()

    def _on_batch_progress(self, idx: int, total: int, res: ProcessResult) -> None:
        self.progress.setValue(idx + 1)
        self.file_results[str(res.input_path)] = res
        if idx < self.table.rowCount():
            status_item = QTableWidgetItem("✅ 完成" if res.success else "❌ 失敗")
            status_item.setForeground(QColor("#4ade80") if res.success else QColor("#f87171"))
            self.table.setItem(idx, 1, status_item)
            if res.before_stats and res.after_stats:
                self._update_row_metrics(idx, res.before_stats, res.after_stats)
        self.status_bar.showMessage(f"已完成 {idx + 1}/{total}：{res.input_path.name}")

    def _on_batch_finished(self, results: List[ProcessResult]) -> None:
        self.btn_run.setEnabled(True)
        ok = sum(1 for r in results if r.success)
        fail = len(results) - ok
        self.status_bar.showMessage(f"批次處理完成：成功 {ok} 個，失敗 {fail} 個")
        msg = f"批次修正完成！\n\n成功：{ok} 個檔案\n失敗：{fail} 個檔案"
        if ok > 0:
            first_out = next(r.output_path for r in results if r.success)
            msg += f"\n\n範例輸出位置：\n{first_out}"
        if fail > 0:
            errs = "\n".join(f"- {r.input_path.name}: {r.error}" for r in results if not r.success)
            msg += f"\n\n錯誤明細：\n{errs}"
        QMessageBox.information(self, "處理完成", msg)

    def _on_open_output_folder(self) -> None:
        out_text = self.edit_out_dir.text().strip()
        if out_text and os.path.isdir(out_text):
            target = out_text
        elif self.queued_files:
            target = str(self.queued_files[0].parent)
        else:
            target = str(Path.home() / "Desktop")
        if sys.platform == "darwin":
            subprocess.Popen(["open", target])
        elif sys.platform == "win32":
            os.startfile(target)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", target])


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(__app_name__)
    win = InkGuardWindow()
    # Allow opening files directly from CLI arguments or macOS Finder Open With
    if len(sys.argv) > 1:
        win._add_paths(sys.argv[1:])
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
