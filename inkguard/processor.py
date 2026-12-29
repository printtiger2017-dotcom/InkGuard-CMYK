"""Unified prepress file processor for raster images (JPG/PNG/TIFF/PSD/WEBP/BMP) and PDFs."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from .engine import (
    InkStats,
    PrepressConfig,
    analyze_cmyk_u8,
    load_image_as_cmyk_u8,
    process_cmyk_u8,
    save_cmyk_u8,
)
from .pdf_processor import process_pdf_file, render_pdf_page_cmyk_u8

SUPPORTED_RASTER_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".psd", ".bmp", ".webp"}
SUPPORTED_PDF_EXTS = {".pdf"}
SUPPORTED_EXTS = SUPPORTED_RASTER_EXTS | SUPPORTED_PDF_EXTS


@dataclass
class ProcessResult:
    input_path: Path
    output_path: Path
    file_type: str  # "raster" | "pdf"
    before_stats: Optional[InkStats]
    after_stats: Optional[InkStats]
    details: Dict[str, object] = field(default_factory=dict)
    success: bool = True
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, object]:
        return {
            "input": str(self.input_path),
            "output": str(self.output_path),
            "file_type": self.file_type,
            "success": self.success,
            "error": self.error,
            "before": self.before_stats.to_dict() if self.before_stats else None,
            "after": self.after_stats.to_dict() if self.after_stats else None,
            "details": self.details,
        }


def is_supported_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTS


def collect_input_files(paths: List[str | Path]) -> List[Path]:
    """Expand files and folders into a flat sorted list of supported prepress files."""
    collected: List[Path] = []
    seen = set()
    for raw in paths:
        p = Path(raw)
        if p.is_file() and is_supported_file(p):
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                collected.append(rp)
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file() and is_supported_file(child) and not child.name.startswith("."):
                    rp = child.resolve()
                    if rp not in seen:
                        seen.add(rp)
                        collected.append(rp)
    return collected


def build_output_path(
    input_path: Path,
    output_dir: Optional[Path],
    config: PrepressConfig,
) -> Path:
    """Compute a clean non-destructive output path with _K100_TAC300 suffix."""
    target_dir = output_dir if output_dir else input_path.parent
    tag = f"TAC{int(round(config.max_tac))}"
    if config.k100_mode != "off":
        tag = f"K100_{tag}"

    if input_path.suffix.lower() == ".pdf":
        ext = ".pdf"
    else:
        fmt_map = {"tiff": ".tif", "tif": ".tif", "pdf": ".pdf", "jpg": ".jpg", "jpeg": ".jpg"}
        ext = fmt_map.get(config.output_format.lower(), ".tif")

    return target_dir / f"{input_path.stem}_{tag}{ext}"


def load_preview_cmyk_u8(
    input_path: str | Path,
    config: PrepressConfig,
    max_preview_dim: int = 1400,
) -> Tuple[np.ndarray, Dict[str, object]]:
    """Load a raster or PDF page 1 as CMYK uint8 (downscaled if huge) for fast interactive GUI preview."""
    from PIL import Image

    p = Path(input_path)
    if p.suffix.lower() == ".pdf":
        arr = render_pdf_page_cmyk_u8(p, page_index=0, dpi=120)
        if arr is None:
            raise RuntimeError("無法預覽此 PDF（請確認已安裝 Ghostscript：brew install ghostscript）")
        meta: Dict[str, object] = {"source_mode": "PDF (CMYK RIP)", "dpi": (120, 120)}
    else:
        arr, meta = load_image_as_cmyk_u8(p, cmyk_icc_profile=config.cmyk_icc_profile)

    h, w, _ = arr.shape
    meta["orig_size"] = (w, h)
    if max(h, w) > max_preview_dim:
        scale = max_preview_dim / float(max(h, w))
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        im = Image.fromarray(arr, mode="CMYK").resize((nw, nh), Image.Resampling.BILINEAR)
        arr = np.array(im, dtype=np.uint8)
    return arr, meta


def process_file(
    input_path: str | Path,
    output_dir: Optional[str | Path] = None,
    config: Optional[PrepressConfig] = None,
    explicit_output_path: Optional[str | Path] = None,
) -> ProcessResult:
    """Process a single raster or PDF file and save the corrected CMYK output."""
    cfg = config or PrepressConfig()
    in_p = Path(input_path)
    out_dir_p = Path(output_dir) if output_dir else None
    out_p = Path(explicit_output_path) if explicit_output_path else build_output_path(in_p, out_dir_p, cfg)

    ext = in_p.suffix.lower()
    try:
        if ext in SUPPORTED_PDF_EXTS:
            before_s, after_s, details = process_pdf_file(in_p, out_p, cfg)
            return ProcessResult(
                input_path=in_p,
                output_path=out_p,
                file_type="pdf",
                before_stats=before_s,
                after_stats=after_s,
                details=details,
                success=True,
            )
        elif ext in SUPPORTED_RASTER_EXTS:
            cmyk_u8, meta = load_image_as_cmyk_u8(in_p, cmyk_icc_profile=cfg.cmyk_icc_profile)
            fixed_u8, before_s, after_s = process_cmyk_u8(cmyk_u8, cfg)
            dpi = meta.get("dpi", (300, 300))
            save_cmyk_u8(
                fixed_u8,
                out_p,
                dpi=dpi,
                cmyk_icc_profile=cfg.cmyk_icc_profile,
                embed_icc=cfg.embed_icc,
            )
            return ProcessResult(
                input_path=in_p,
                output_path=out_p,
                file_type="raster",
                before_stats=before_s,
                after_stats=after_s,
                details={"source_mode": meta.get("source_mode"), "dpi": dpi},
                success=True,
            )
        else:
            return ProcessResult(
                input_path=in_p,
                output_path=out_p,
                file_type="unknown",
                before_stats=None,
                after_stats=None,
                success=False,
                error=f"不支援的檔案格式：{ext}",
            )
    except Exception as exc:
        return ProcessResult(
            input_path=in_p,
            output_path=out_p,
            file_type="pdf" if ext == ".pdf" else "raster",
            before_stats=None,
            after_stats=None,
            success=False,
            error=str(exc),
        )


def write_batch_report(results: List[ProcessResult], report_path: str | Path) -> Path:
    out = Path(report_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "total_files": len(results),
        "succeeded": sum(1 for r in results if r.success),
        "failed": sum(1 for r in results if not r.success),
        "files": [r.to_dict() for r in results],
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out
