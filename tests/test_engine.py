"""Automated prepress verification tests for InkGuard-CMYK."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pikepdf
from PIL import Image

from inkguard.engine import (
    PrepressConfig,
    analyze_cmyk_u8,
    cmyk_u8_to_pct,
    process_cmyk_u8,
    render_plate_preview,
    render_tac_heatmap_preview,
)
from inkguard.processor import process_file


def _pct_to_u8(c: float, m: float, y: float, k: float) -> np.ndarray:
    arr = np.array([[[c, m, y, k]]], dtype=np.float32) * (255.0 / 100.0)
    return np.clip(np.rint(arr), 0, 255).astype(np.uint8)


def test_four_color_black_converts_to_pure_k100() -> None:
    """Classic 4-color rich black (C93 M88 Y89 K80 = 350%) must become C0 M0 Y0 K100."""
    img = np.broadcast_to(_pct_to_u8(93, 88, 89, 80), (32, 32, 4)).copy()
    cfg = PrepressConfig(max_tac=300.0, k100_mode="smart")
    fixed, before, after = process_cmyk_u8(img, cfg)

    assert before.max_tac > 345.0
    assert before.four_color_black_ratio == 100.0

    pct = cmyk_u8_to_pct(fixed)
    assert pct[:, :, 0].max() == 0.0
    assert pct[:, :, 1].max() == 0.0
    assert pct[:, :, 2].max() == 0.0
    assert pct[:, :, 3].min() == 100.0
    assert after.max_tac == 100.0
    assert after.over_tac_pixels == 0
    assert after.four_color_black_pixels == 0


def test_chromatic_over_tac_reduced_via_gcr_without_killing_color() -> None:
    """Deep chromatic navy (C100 M90 Y40 K90 = 320%) should use GCR to hit <=300% while keeping blue hue."""
    img = np.broadcast_to(_pct_to_u8(100, 90, 40, 90), (16, 16, 4)).copy()
    cfg = PrepressConfig(max_tac=300.0, k100_mode="smart")
    fixed, before, after = process_cmyk_u8(img, cfg)

    assert before.max_tac > 318.0
    assert after.max_tac <= 300.0
    assert after.over_tac_pixels == 0

    pct = cmyk_u8_to_pct(fixed)[0, 0]
    # Hue preserved: C > M > Y, and K increased toward 100 via GCR
    assert pct[0] > pct[1] > pct[2]
    assert pct[3] >= 99.0


def test_extreme_400_percent_with_k100_off_enforces_exact_300_ceiling() -> None:
    """Even with k100_mode='off', 400% registration ink must drop strictly <= 300.0% (uint8 sum <= 765)."""
    img = np.full((24, 24, 4), 255, dtype=np.uint8)
    cfg = PrepressConfig(max_tac=300.0, k100_mode="off")
    fixed, before, after = process_cmyk_u8(img, cfg)

    assert before.max_tac == 400.0
    assert int(fixed.astype(np.int32).sum(axis=2).max()) <= 765
    assert after.max_tac <= 300.0
    assert after.over_tac_pixels == 0


def test_custom_tac_limit_280_percent() -> None:
    """Verify configurable TAC ceiling (e.g. 280% for coated paper) is strictly enforced."""
    rng = np.random.default_rng(42)
    img = rng.integers(120, 256, size=(64, 64, 4), dtype=np.uint8)
    cfg = PrepressConfig(max_tac=280.0, k100_mode="smart")
    fixed, _, after = process_cmyk_u8(img, cfg)

    assert after.max_tac <= 280.0
    assert after.over_tac_pixels == 0
    assert int(fixed.astype(np.int32).sum(axis=2).max()) <= int(280.0 * 255.0 / 100.0)


def test_strict_k100_mode_zeroes_all_cmy_channels() -> None:
    """Strict K100 mode (for QR codes & B/W lineart) must leave C=M=Y=0 everywhere."""
    img = np.zeros((32, 32, 4), dtype=np.uint8)
    img[8:24, 8:24] = [235, 220, 225, 205]  # 4-color black square
    cfg = PrepressConfig(max_tac=300.0, k100_mode="strict")
    fixed, _, after = process_cmyk_u8(img, cfg)

    assert fixed[:, :, 0].max() == 0
    assert fixed[:, :, 1].max() == 0
    assert fixed[:, :, 2].max() == 0
    assert fixed[16, 16, 3] == 255
    assert fixed[0, 0, 3] == 0
    assert after.max_tac == 100.0


def test_end_to_end_png_and_cmyk_tiff_pipeline(tmp_path: Path) -> None:
    """Customer RGB PNG with pure black & saturated colors converts to CMYK TIFF with K100 & TAC<=300%."""
    in_png = tmp_path / "customer_qr_and_color.png"
    rgb = np.full((64, 64, 3), 255, dtype=np.uint8)
    rgb[8:28, 8:28] = [0, 0, 0]       # Black QR block -> must become pure K100
    rgb[36:56, 36:56] = [20, 10, 80]  # Deep dark blue
    Image.fromarray(rgb, mode="RGB").save(in_png)

    cfg = PrepressConfig(max_tac=300.0, k100_mode="smart", output_format="tiff")
    res = process_file(in_png, output_dir=tmp_path, config=cfg)

    assert res.success
    assert res.output_path.exists()
    out_im = Image.open(res.output_path)
    assert out_im.mode == "CMYK"
    arr = np.array(out_im, dtype=np.uint8)
    stats = analyze_cmyk_u8(arr, cfg)
    assert stats.max_tac <= 300.0
    assert stats.over_tac_pixels == 0
    # Verify the black block became pure K100 (C=M=Y=0, K=255)
    assert tuple(arr[18, 18]) == (0, 0, 0, 255)


def test_pdf_vector_four_color_black_and_over_tac_fix(tmp_path: Path) -> None:
    """PDF containing 4-color black vector rect & 360% CMYK fill must be rewritten cleanly."""
    in_pdf = tmp_path / "customer_print.pdf"
    out_pdf = tmp_path / "fixed_print.pdf"

    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(200, 200))
    # Draw two rectangles: (1) 4-color black 0.85 0.80 0.80 0.90 k; (2) 360% deep red 0.90 0.95 0.85 0.90 k
    stream = (
        b"0.85 0.80 0.80 0.90 k 10 10 80 80 re f\n"
        b"0.90 0.95 0.85 0.90 k 110 10 80 80 re f\n"
    )
    page.Contents = pdf.make_stream(stream)
    pdf.save(in_pdf)

    cfg = PrepressConfig(max_tac=300.0, k100_mode="smart", pdf_mode="smart")
    res = process_file(in_pdf, explicit_output_path=out_pdf, config=cfg)

    assert res.success
    assert out_pdf.exists()
    if res.after_stats is not None:
        assert res.after_stats.max_tac <= 300.5  # Allow tiny Ghostscript rounding tolerance
        assert res.after_stats.four_color_black_pixels == 0

    # Verify rewritten PDF content stream operators directly
    with pikepdf.open(out_pdf) as fixed_pdf:
        ops = list(pikepdf.parse_content_stream(fixed_pdf.pages[0]))
        k_ops = [list(map(float, args)) for args, op in ops if str(op) == "k"]
        assert len(k_ops) == 2
        # First rect (4-color black) -> pure K100 (0, 0, 0, 1.0)
        assert k_ops[0] == [0.0, 0.0, 0.0, 1.0]
        # Second rect (360%) -> TAC <= 3.0
        assert sum(k_ops[1]) <= 3.001


def test_preview_renderers_produce_valid_rgb_images() -> None:
    """Heatmap & plate preview generators return valid RGB images of matching size."""
    img = np.full((32, 48, 4), [220, 210, 210, 200], dtype=np.uint8)
    hm = render_tac_heatmap_preview(img, max_tac=300.0)
    assert hm.size == (48, 32)
    assert hm.mode == "RGB"
    for plate in ("C", "M", "Y", "K", "CMY_NO_K"):
        pl = render_plate_preview(img, plate)
        assert pl.size == (48, 32)
        assert pl.mode == "RGB"
