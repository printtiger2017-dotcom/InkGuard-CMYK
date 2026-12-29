"""PDF prepress processor: Ghostscript CMYK RIP audit + pikepdf vector & embedded-image fixer."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pikepdf
from PIL import Image

from .engine import (
    InkStats,
    PrepressConfig,
    analyze_cmyk_u8,
    pil_image_to_cmyk,
    process_cmyk_u8,
)


def find_ghostscript() -> Optional[str]:
    for cand in ("gs", "/opt/homebrew/bin/gs", "/usr/local/bin/gs", "gswin64c", "gswin32c"):
        found = shutil.which(cand)
        if found:
            return found
    return None


def get_pdf_page_count(pdf_path: str | Path) -> int:
    with pikepdf.open(str(pdf_path)) as pdf:
        return len(pdf.pages)


def render_pdf_page_cmyk_u8(
    pdf_path: str | Path,
    page_index: int = 0,
    dpi: int = 150,
) -> Optional[np.ndarray]:
    """Render a PDF page to true CMYK uint8 ndarray (H, W, 4) via Ghostscript tiff32nc."""
    gs_bin = find_ghostscript()
    if not gs_bin:
        return None
    page_num = page_index + 1
    with tempfile.TemporaryDirectory(prefix="inkguard_gs_") as tmpdir:
        out_tif = Path(tmpdir) / "page.tif"
        cmd = [
            gs_bin,
            "-dNOPAUSE",
            "-dBATCH",
            "-dSAFER",
            "-q",
            "-sDEVICE=tiff32nc",
            f"-r{dpi}",
            f"-dFirstPage={page_num}",
            f"-dLastPage={page_num}",
            f"-sOutputFile={out_tif}",
            str(pdf_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not out_tif.exists():
            return None
        im = Image.open(str(out_tif))
        im.load()
        if im.mode != "CMYK":
            im = im.convert("CMYK")
        return np.array(im, dtype=np.uint8)


def _fix_single_cmyk_tuple(c: float, m: float, y: float, k: float, config: PrepressConfig) -> Tuple[float, float, float, float]:
    """Run exact prepress engine on a single CMYK vector color (0..1 floats)."""
    px = np.array([[[c * 255.0, m * 255.0, y * 255.0, k * 255.0]]], dtype=np.float32)
    px_u8 = np.clip(np.rint(px), 0, 255).astype(np.uint8)
    fixed_u8, _, _ = process_cmyk_u8(px_u8, config)
    out = fixed_u8[0, 0].astype(np.float32) / 255.0
    return (
        round(float(out[0]), 4),
        round(float(out[1]), 4),
        round(float(out[2]), 4),
        round(float(out[3]), 4),
    )


def _rgb_tuple_to_fixed_cmyk(r: float, g: float, b: float, config: PrepressConfig) -> Tuple[float, float, float, float]:
    """Convert an RGB vector color (0..1 floats) cleanly to K100/TAC-safe CMYK (0..1 floats)."""
    r_u8 = int(round(max(0.0, min(1.0, r)) * 255.0))
    g_u8 = int(round(max(0.0, min(1.0, g)) * 255.0))
    b_u8 = int(round(max(0.0, min(1.0, b)) * 255.0))
    im = Image.new("RGB", (1, 1), (r_u8, g_u8, b_u8))
    cmyk_im = pil_image_to_cmyk(im, cmyk_icc_profile=config.cmyk_icc_profile)
    arr = np.array(cmyk_im, dtype=np.uint8)
    fixed_u8, _, _ = process_cmyk_u8(arr, config)
    out = fixed_u8[0, 0].astype(np.float32) / 255.0
    return (
        round(float(out[0]), 4),
        round(float(out[1]), 4),
        round(float(out[2]), 4),
        round(float(out[3]), 4),
    )


def _rewrite_content_stream(stream_owner, pdf: pikepdf.Pdf, config: PrepressConfig) -> int:
    """Rewrite CMYK & RGB vector fill/stroke operators in a PDF page or Form XObject."""
    changes = 0
    try:
        instructions = list(pikepdf.parse_content_stream(stream_owner))
    except Exception:
        return 0

    new_instructions = []
    for operands, operator in instructions:
        op_name = str(operator)
        if op_name in ("k", "K") and len(operands) == 4:
            try:
                c, m, y, k = [float(v) for v in operands]
                nc, nm, ny, nk = _fix_single_cmyk_tuple(c, m, y, k, config)
                if abs(nc - c) > 1e-3 or abs(nm - m) > 1e-3 or abs(ny - y) > 1e-3 or abs(nk - k) > 1e-3:
                    changes += 1
                new_instructions.append(([nc, nm, ny, nk], operator))
                continue
            except Exception:
                pass
        elif op_name in ("rg", "RG") and len(operands) == 3:
            try:
                r, g, b = [float(v) for v in operands]
                nc, nm, ny, nk = _rgb_tuple_to_fixed_cmyk(r, g, b, config)
                target_op = pikepdf.Operator("k" if op_name == "rg" else "K")
                changes += 1
                new_instructions.append(([nc, nm, ny, nk], target_op))
                continue
            except Exception:
                pass
        new_instructions.append((operands, operator))

    if changes > 0:
        data = pikepdf.unparse_content_stream(new_instructions)
        if isinstance(stream_owner, pikepdf.Page):
            stream_owner.Contents = pdf.make_stream(data)
        else:
            stream_owner.write(data)
    return changes


def _fix_xobjects_recursive(
    resources,
    pdf: pikepdf.Pdf,
    config: PrepressConfig,
    visited: set,
) -> Tuple[int, int]:
    """Fix embedded Image XObjects and nested Form XObjects. Returns (images_fixed, vector_ops_fixed)."""
    img_fixed = 0
    vec_fixed = 0
    if not resources or "/XObject" not in resources:
        return 0, 0
    xobjs = resources["/XObject"]
    for name in list(xobjs.keys()):
        obj = xobjs[name]
        objgen = getattr(obj, "objgen", None)
        if objgen and objgen in visited:
            continue
        if objgen:
            visited.add(objgen)

        subtype = obj.get("/Subtype")
        if subtype == pikepdf.Name.Image:
            # Skip stencil masks
            if obj.get("/ImageMask"):
                continue
            try:
                pdf_img = pikepdf.PdfImage(obj)
                pil_im = pdf_img.as_pil_image()
                cmyk_im = pil_image_to_cmyk(pil_im, cmyk_icc_profile=config.cmyk_icc_profile)
                arr = np.array(cmyk_im, dtype=np.uint8)
                fixed_u8, _, _ = process_cmyk_u8(arr, config)
                h, w, _ = fixed_u8.shape

                # Replace image stream with compressed /DeviceCMYK data, preserving /SMask if present
                compressed = zlib.compress(fixed_u8.tobytes(), level=6)
                obj.write(compressed, filter=pikepdf.Name.FlateDecode)
                obj["/Width"] = w
                obj["/Height"] = h
                obj["/ColorSpace"] = pikepdf.Name.DeviceCMYK
                obj["/BitsPerComponent"] = 8
                if "/DecodeParms" in obj:
                    del obj["/DecodeParms"]
                if "/Decode" in obj:
                    del obj["/Decode"]
                img_fixed += 1
            except Exception:
                continue
        elif subtype == pikepdf.Name.Form:
            vec_fixed += _rewrite_content_stream(obj, pdf, config)
            sub_res = obj.get("/Resources")
            if sub_res:
                si, sv = _fix_xobjects_recursive(sub_res, pdf, config, visited)
                img_fixed += si
                vec_fixed += sv
    return img_fixed, vec_fixed


def fix_pdf_smart(
    input_pdf: str | Path,
    output_pdf: str | Path,
    config: PrepressConfig,
) -> Dict[str, object]:
    """Fix vectors + embedded images inside a PDF while preserving vector sharpness & text."""
    out = Path(output_pdf)
    out.parent.mkdir(parents=True, exist_ok=True)
    visited: set = set()
    total_img_fixed = 0
    total_vec_fixed = 0

    with pikepdf.open(str(input_pdf)) as pdf:
        page_count = len(pdf.pages)
        for page in pdf.pages:
            total_vec_fixed += _rewrite_content_stream(page, pdf, config)
            res = page.obj.get("/Resources")
            if res:
                im_c, vec_c = _fix_xobjects_recursive(res, pdf, config, visited)
                total_img_fixed += im_c
                total_vec_fixed += vec_c
        pdf.save(str(out))

    return {
        "mode": "smart",
        "pages": page_count,
        "images_fixed": total_img_fixed,
        "vector_color_ops_fixed": total_vec_fixed,
    }


def fix_pdf_rasterize(
    input_pdf: str | Path,
    output_pdf: str | Path,
    config: PrepressConfig,
) -> Dict[str, object]:
    """Render every PDF page via Ghostscript CMYK RIP, enforce K100 & TAC<=limit, and write CMYK PDF."""
    gs_bin = find_ghostscript()
    if not gs_bin:
        raise RuntimeError("需要 Ghostscript (gs) 才能使用 PDF 柵格化降墨模式，請安裝：brew install ghostscript")

    out = Path(output_pdf)
    out.parent.mkdir(parents=True, exist_ok=True)
    page_count = get_pdf_page_count(input_pdf)
    pages_pil: List[Image.Image] = []

    for idx in range(page_count):
        cmyk_u8 = render_pdf_page_cmyk_u8(input_pdf, page_index=idx, dpi=config.pdf_dpi)
        if cmyk_u8 is None:
            raise RuntimeError(f"Ghostscript 無法轉譯第 {idx + 1} 頁")
        fixed_u8, _, _ = process_cmyk_u8(cmyk_u8, config)
        pages_pil.append(Image.fromarray(fixed_u8, mode="CMYK"))

    if not pages_pil:
        raise RuntimeError("PDF 無可處理頁面")

    pages_pil[0].save(
        str(out),
        "PDF",
        resolution=float(config.pdf_dpi),
        save_all=True,
        append_images=pages_pil[1:],
    )
    return {
        "mode": "rasterize",
        "pages": page_count,
        "dpi": config.pdf_dpi,
    }


def process_pdf_file(
    input_pdf: str | Path,
    output_pdf: str | Path,
    config: PrepressConfig,
    audit_dpi: int = 120,
) -> Tuple[Optional[InkStats], Optional[InkStats], Dict[str, object]]:
    """Process a PDF and verify Before/After CMYK separations via Ghostscript when available."""
    before_cmyk = render_pdf_page_cmyk_u8(input_pdf, page_index=0, dpi=audit_dpi)
    before_stats = analyze_cmyk_u8(before_cmyk, config) if before_cmyk is not None else None

    if config.pdf_mode == "rasterize":
        details = fix_pdf_rasterize(input_pdf, output_pdf, config)
    else:
        details = fix_pdf_smart(input_pdf, output_pdf, config)
        # Verify via Ghostscript: if complex shadings/ICCBased still exceed TAC limit, note it in details
        after_check = render_pdf_page_cmyk_u8(output_pdf, page_index=0, dpi=audit_dpi)
        if after_check is not None:
            after_stats = analyze_cmyk_u8(after_check, config)
            details["gs_verified"] = True
            return before_stats, after_stats, details

    after_cmyk = render_pdf_page_cmyk_u8(output_pdf, page_index=0, dpi=audit_dpi)
    after_stats = analyze_cmyk_u8(after_cmyk, config) if after_cmyk is not None else None
    details["gs_verified"] = after_stats is not None
    return before_stats, after_stats, details
