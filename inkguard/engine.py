"""Core CMYK prepress engine: ICC conversion, 4-color black -> K100, GCR TAC reduction, and diagnostics."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageCms


# Candidate CMYK ICC profiles across macOS / Linux / Windows
DEFAULT_CMYK_PROFILE_CANDIDATES = [
    "/Library/ColorSync/Profiles/Recommended/JapanColor2001Coated.icc",
    "/Library/ColorSync/Profiles/Recommended/CoatedFOGRA39.icc",
    "/Library/ColorSync/Profiles/Recommended/USWebCoatedSWOP.icc",
    "/System/Library/ColorSync/Profiles/Generic CMYK Profile.icc",
    "/usr/share/color/icc/colord/FOGRA39L_coated.icc",
    "/usr/share/color/icc/ghostscript/default_cmyk.icc",
    "C:/Windows/System32/spool/drivers/color/USWebCoatedSWOP.icc",
]

DEFAULT_SRGB_PROFILE_CANDIDATES = [
    "/Library/ColorSync/Profiles/Recommended/sRGB Color Space Profile.icm",
    "/System/Library/ColorSync/Profiles/sRGB Profile.icc",
]


@dataclass
class PrepressConfig:
    """Configurable prepress correction parameters."""

    max_tac: float = 300.0  # Maximum allowed Total Ink Coverage (C+M+Y+K %)
    k100_mode: str = "smart"  # "smart" | "strict" | "off"
    neutral_tolerance: float = 18.0  # Max CMY chroma (%) to consider neutral black/gray
    black_threshold: float = 65.0  # Minimum effective darkness (%) for smart K100 conversion
    snap_k100_threshold: float = 92.0  # Darkness (%) above which neutral black snaps to K=100%
    cmyk_icc_profile: Optional[str] = None  # Custom CMYK ICC path (None = auto-detect)
    output_format: str = "tiff"  # "tiff" | "pdf" | "jpg"
    pdf_mode: str = "smart"  # "smart" (preserve vectors + fix XObjects) | "rasterize" (300 DPI CMYK)
    pdf_dpi: int = 300
    embed_icc: bool = False  # Untagged CMYK preserves exact raw K100 numbers in AI/RIP


@dataclass
class InkStats:
    """CMYK ink coverage diagnostic metrics."""

    width: int
    height: int
    max_tac: float
    mean_tac: float
    over_tac_pixels: int
    over_tac_ratio: float  # 0.0 .. 100.0 (%)
    four_color_black_pixels: int
    four_color_black_ratio: float  # 0.0 .. 100.0 (%)
    max_c: float
    max_m: float
    max_y: float
    max_k: float
    tac_limit: float = 300.0

    def to_dict(self) -> Dict[str, object]:
        return {
            "width": self.width,
            "height": self.height,
            "max_tac_pct": round(self.max_tac, 2),
            "mean_tac_pct": round(self.mean_tac, 2),
            "tac_limit_pct": round(self.tac_limit, 1),
            "over_tac_pixels": int(self.over_tac_pixels),
            "over_tac_ratio_pct": round(self.over_tac_ratio, 3),
            "four_color_black_pixels": int(self.four_color_black_pixels),
            "four_color_black_ratio_pct": round(self.four_color_black_ratio, 3),
            "channel_max_pct": {
                "C": round(self.max_c, 1),
                "M": round(self.max_m, 1),
                "Y": round(self.max_y, 1),
                "K": round(self.max_k, 1),
            },
        }


def find_available_cmyk_profiles() -> List[Tuple[str, str]]:
    """Return list of (display_name, path) for CMYK ICC profiles found on this machine."""
    found: List[Tuple[str, str]] = []
    seen = set()
    search_dirs = [
        "/Library/ColorSync/Profiles/Recommended",
        "/Library/ColorSync/Profiles",
        "/System/Library/ColorSync/Profiles",
        "/usr/share/color/icc",
    ]
    for cand in DEFAULT_CMYK_PROFILE_CANDIDATES:
        if os.path.isfile(cand) and cand not in seen:
            seen.add(cand)
            found.append((Path(cand).stem, cand))
    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        try:
            for entry in sorted(os.listdir(d)):
                low = entry.lower()
                if not (low.endswith(".icc") or low.endswith(".icm")):
                    continue
                if any(k in low for k in ("cmyk", "coated", "uncoated", "fogra", "swop", "japan", "gracol", "newsprint")):
                    full = os.path.join(d, entry)
                    if os.path.isfile(full) and full not in seen:
                        seen.add(full)
                        found.append((Path(full).stem, full))
        except OSError:
            pass
    return found


def get_default_cmyk_profile(custom_path: Optional[str] = None) -> Optional[str]:
    if custom_path and os.path.isfile(custom_path):
        return custom_path
    for cand in DEFAULT_CMYK_PROFILE_CANDIDATES:
        if os.path.isfile(cand):
            return cand
    return None


def get_default_srgb_profile() -> Optional[str]:
    for cand in DEFAULT_SRGB_PROFILE_CANDIDATES:
        if os.path.isfile(cand):
            return cand
    return None


def cmyk_u8_to_pct(cmyk_u8: np.ndarray) -> np.ndarray:
    """Convert uint8 CMYK array (H, W, 4) in 0..255 to float32 percentages in 0..100."""
    return cmyk_u8.astype(np.float32) * (100.0 / 255.0)


def cmyk_pct_to_u8(cmyk_pct: np.ndarray, max_tac: Optional[float] = None) -> np.ndarray:
    """Convert float32 CMYK percentages (0..100) to uint8 (0..255), enforcing exact integer TAC ceiling."""
    arr = np.clip(np.rint(cmyk_pct * (255.0 / 100.0)), 0, 255).astype(np.int32)
    if max_tac is not None:
        max_u8_sum = int(np.floor(max_tac * 255.0 / 100.0 + 1e-6))
        total = arr.sum(axis=2)
        over_mask = total > max_u8_sum
        if np.any(over_mask):
            excess = (total - max_u8_sum)[over_mask]
            sub = arr[over_mask]  # (N, 4)
            # Trim tiny rounding overflow (1-3 units) from C, M, Y first, then K only if needed
            for ch in (0, 1, 2, 3):
                take = np.minimum(sub[:, ch], excess)
                sub[:, ch] -= take
                excess -= take
                if not np.any(excess > 0):
                    break
            arr[over_mask] = sub
    return arr.astype(np.uint8)


def load_image_as_cmyk_u8(
    path: str | Path,
    cmyk_icc_profile: Optional[str] = None,
) -> Tuple[np.ndarray, Dict[str, object]]:
    """Load JPG/PNG/TIFF/PSD/BMP/WEBP image and return (CMYK uint8 ndarray (H, W, 4), metadata)."""
    p = Path(path)
    meta: Dict[str, object] = {
        "source_mode": "unknown",
        "dpi": (300, 300),
        "source_icc": None,
    }

    if p.suffix.lower() == ".psd":
        from psd_tools import PSDImage

        psd = PSDImage.open(str(p))
        im = psd.composite()
        meta["source_mode"] = im.mode
        if im.info.get("dpi"):
            meta["dpi"] = im.info["dpi"]
    else:
        im = Image.open(str(p))
        im.load()
        meta["source_mode"] = im.mode
        if im.info.get("dpi"):
            meta["dpi"] = im.info["dpi"]
        if im.info.get("icc_profile"):
            meta["source_icc"] = im.info["icc_profile"]

    cmyk_im = pil_image_to_cmyk(im, cmyk_icc_profile=cmyk_icc_profile)
    arr = np.array(cmyk_im, dtype=np.uint8)
    return arr, meta


def pil_image_to_cmyk(im: Image.Image, cmyk_icc_profile: Optional[str] = None) -> Image.Image:
    """Convert any PIL Image cleanly to CMYK mode."""
    if im.mode == "CMYK":
        return im.copy()

    # Pure Grayscale -> map directly to K plate ONLY (zero C/M/Y!)
    if im.mode == "L":
        gray = np.array(im, dtype=np.uint8)
        cmyk = np.zeros((gray.shape[0], gray.shape[1], 4), dtype=np.uint8)
        cmyk[:, :, 3] = 255 - gray
        return Image.fromarray(cmyk, mode="CMYK")

    if im.mode == "1":
        gray = np.array(im.convert("L"), dtype=np.uint8)
        cmyk = np.zeros((gray.shape[0], gray.shape[1], 4), dtype=np.uint8)
        cmyk[:, :, 3] = 255 - gray
        return Image.fromarray(cmyk, mode="CMYK")

    if im.mode == "LA":
        rgba_bg = Image.new("L", im.size, 255)
        rgba_bg.paste(im.getchannel("L"), mask=im.getchannel("A"))
        gray = np.array(rgba_bg, dtype=np.uint8)
        cmyk = np.zeros((gray.shape[0], gray.shape[1], 4), dtype=np.uint8)
        cmyk[:, :, 3] = 255 - gray
        return Image.fromarray(cmyk, mode="CMYK")

    # Flatten transparency onto white background (standard print composite)
    icc_bytes = im.info.get("icc_profile")
    if im.mode in ("RGBA", "PA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        white_bg = Image.new("RGB", rgba.size, (255, 255, 255))
        white_bg.paste(rgba, mask=rgba.getchannel("A"))
        rgb_im = white_bg
    elif im.mode != "RGB":
        rgb_im = im.convert("RGB")
    else:
        rgb_im = im

    # ICC-based RGB -> CMYK conversion when a CMYK ICC profile is available
    dst_profile_path = get_default_cmyk_profile(cmyk_icc_profile)
    if dst_profile_path:
        try:
            if icc_bytes:
                from io import BytesIO

                src_profile = ImageCms.ImageCmsProfile(BytesIO(icc_bytes))
            else:
                srgb_path = get_default_srgb_profile()
                src_profile = (
                    ImageCms.getOpenProfile(srgb_path)
                    if srgb_path
                    else ImageCms.createProfile("sRGB")
                )
            dst_profile = ImageCms.getOpenProfile(dst_profile_path)
            return ImageCms.profileToProfile(
                rgb_im,
                src_profile,
                dst_profile,
                renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
                outputMode="CMYK",
            )
        except Exception:
            pass

    return rgb_im.convert("CMYK")


def compute_effective_black(c: np.ndarray, m: np.ndarray, y: np.ndarray, k: np.ndarray) -> np.ndarray:
    """Compute perceptual optical darkness (0..100%) from CMYK percentages."""
    # Standard CMY luminance approximation combined multiplicatively with K plate
    gray_cmy = 0.30 * c + 0.59 * m + 0.11 * y
    return 100.0 * (1.0 - (1.0 - k / 100.0) * (1.0 - gray_cmy / 100.0))


def detect_four_color_black_mask(
    cmyk_pct: np.ndarray,
    neutral_tolerance: float = 18.0,
    black_threshold: float = 65.0,
) -> np.ndarray:
    """Identify pixels that are 4-color rich black (neutral dark pixels carrying CMY ink)."""
    c = cmyk_pct[:, :, 0]
    m = cmyk_pct[:, :, 1]
    y = cmyk_pct[:, :, 2]
    k = cmyk_pct[:, :, 3]

    cmy_max = np.maximum(np.maximum(c, m), y)
    cmy_min = np.minimum(np.minimum(c, m), y)
    chroma = cmy_max - cmy_min
    eff_k = compute_effective_black(c, m, y, k)

    # Flag as 4-color black if dark, near-neutral, and carrying noticeable CMY ink (>= 5%)
    return (eff_k >= black_threshold) & (chroma <= neutral_tolerance) & (cmy_max >= 5.0)


def analyze_cmyk_u8(cmyk_u8: np.ndarray, config: PrepressConfig) -> InkStats:
    """Compute comprehensive CMYK total ink & 4-color black statistics."""
    pct = cmyk_u8_to_pct(cmyk_u8)
    # Compute TAC in float64 from exact integer channel sums to avoid float32 rounding jitter
    tac = cmyk_u8.astype(np.float64).sum(axis=2) * (100.0 / 255.0)
    h, w = tac.shape
    total_px = max(1, h * w)

    over_mask = tac > (config.max_tac + 1e-6)
    fcb_mask = detect_four_color_black_mask(
        pct,
        neutral_tolerance=config.neutral_tolerance,
        black_threshold=config.black_threshold,
    )

    return InkStats(
        width=w,
        height=h,
        max_tac=float(tac.max()) if tac.size else 0.0,
        mean_tac=float(tac.mean()) if tac.size else 0.0,
        over_tac_pixels=int(over_mask.sum()),
        over_tac_ratio=float(over_mask.sum()) * 100.0 / total_px,
        four_color_black_pixels=int(fcb_mask.sum()),
        four_color_black_ratio=float(fcb_mask.sum()) * 100.0 / total_px,
        max_c=float(pct[:, :, 0].max()) if tac.size else 0.0,
        max_m=float(pct[:, :, 1].max()) if tac.size else 0.0,
        max_y=float(pct[:, :, 2].max()) if tac.size else 0.0,
        max_k=float(pct[:, :, 3].max()) if tac.size else 0.0,
        tac_limit=config.max_tac,
    )


def process_cmyk_u8(cmyk_u8: np.ndarray, config: PrepressConfig) -> Tuple[np.ndarray, InkStats, InkStats]:
    """Run full prepress pipeline: 4-color black -> K100 and GCR TAC <= max_tac.

    Returns (fixed_cmyk_u8, before_stats, after_stats).
    """
    before_stats = analyze_cmyk_u8(cmyk_u8, config)
    pct = cmyk_u8_to_pct(cmyk_u8).copy()

    # Step 1: 4-Color Black -> Pure K100
    if config.k100_mode == "strict":
        pct = _apply_strict_k100(pct, snap_k100=config.snap_k100_threshold)
    elif config.k100_mode == "smart":
        pct = _apply_smart_k100(
            pct,
            neutral_tolerance=config.neutral_tolerance,
            black_threshold=config.black_threshold,
            snap_k100=config.snap_k100_threshold,
        )

    # Step 2: Total Ink Coverage Reduction via GCR + hue-preserving CMY scaling
    pct = _apply_gcr_tac_limit(pct, max_tac=config.max_tac)

    fixed_u8 = cmyk_pct_to_u8(pct, max_tac=config.max_tac)
    after_stats = analyze_cmyk_u8(fixed_u8, config)
    return fixed_u8, before_stats, after_stats


def _apply_strict_k100(pct: np.ndarray, snap_k100: float = 92.0) -> np.ndarray:
    """Convert entire image to pure K channel (C=0, M=0, Y=0, K=darkness)."""
    c, m, y, k = pct[:, :, 0], pct[:, :, 1], pct[:, :, 2], pct[:, :, 3]
    eff_k = compute_effective_black(c, m, y, k)
    eff_k = np.where(eff_k >= snap_k100, 100.0, eff_k)
    eff_k = np.where(eff_k <= 2.0, 0.0, eff_k)
    out = np.zeros_like(pct)
    out[:, :, 3] = np.clip(eff_k, 0.0, 100.0)
    return out


def _apply_smart_k100(
    pct: np.ndarray,
    neutral_tolerance: float = 18.0,
    black_threshold: float = 65.0,
    snap_k100: float = 92.0,
) -> np.ndarray:
    """Convert neutral dark blacks/grays (4-color black) to pure K while protecting colored photos."""
    c = pct[:, :, 0]
    m = pct[:, :, 1]
    y = pct[:, :, 2]
    k = pct[:, :, 3]

    cmy_max = np.maximum(np.maximum(c, m), y)
    cmy_min = np.minimum(np.minimum(c, m), y)
    chroma = cmy_max - cmy_min
    eff_k = compute_effective_black(c, m, y, k)

    # Smooth transition weights prevent harsh banding on photographic shadows,
    # while solid 4-color black (chroma <= 0.75 * tol and eff_k >= black_threshold + 10) gets weight = 1.0
    chroma_inner = neutral_tolerance * 0.75
    chroma_outer = max(chroma_inner + 1.0, neutral_tolerance * 1.15)
    w_chroma = np.clip((chroma_outer - chroma) / (chroma_outer - chroma_inner), 0.0, 1.0)

    dark_lo = max(0.0, black_threshold - 10.0)
    dark_hi = min(100.0, black_threshold + 5.0)
    w_dark = np.clip((eff_k - dark_lo) / max(1.0, dark_hi - dark_lo), 0.0, 1.0)

    weight = w_chroma * w_dark
    has_cmy = cmy_max >= 0.5
    weight = np.where(has_cmy, weight, 0.0)

    # Target pure K value (snapping deep blacks >= snap_k100 to exact 100%)
    target_k = np.where(eff_k >= snap_k100, 100.0, np.clip(eff_k, 0.0, 100.0))

    out = pct.copy()
    out[:, :, 0] = c * (1.0 - weight)
    out[:, :, 1] = m * (1.0 - weight)
    out[:, :, 2] = y * (1.0 - weight)
    out[:, :, 3] = k * (1.0 - weight) + target_k * weight
    return np.clip(out, 0.0, 100.0)


def _apply_gcr_tac_limit(pct: np.ndarray, max_tac: float = 300.0) -> np.ndarray:
    """Enforce C+M+Y+K <= max_tac using Gray Component Replacement (GCR) + hue-preserving CMY scale."""
    out = pct.copy()
    c = out[:, :, 0]
    m = out[:, :, 1]
    y = out[:, :, 2]
    k = out[:, :, 3]

    tac = c + m + y + k
    over = tac > max_tac
    if not np.any(over):
        return out

    # Phase 1: GCR — replace equal C, M, Y with K (each delta reduces total ink by 2*delta!)
    excess = np.maximum(0.0, tac - max_tac)
    gray = np.minimum(np.minimum(c, m), y)
    k_headroom = np.maximum(0.0, 100.0 - k)
    delta = np.minimum(np.minimum(gray, k_headroom), excess * 0.5)

    c = c - delta
    m = m - delta
    y = y - delta
    k = k + delta

    # Phase 2: Hue-preserving proportional CMY scaling for any pixels still above max_tac
    tac2 = c + m + y + k
    still_over = tac2 > max_tac
    if np.any(still_over):
        cmy_sum = c + m + y
        allowed_cmy = np.maximum(0.0, max_tac - k)
        safe_cmy_sum = np.where(cmy_sum > 1e-6, cmy_sum, 1.0)
        scale = np.where(still_over & (cmy_sum > 1e-6), np.minimum(1.0, allowed_cmy / safe_cmy_sum), 1.0)
        c = c * scale
        m = m * scale
        y = y * scale
        # Extreme case: max_tac < 100 and K itself > max_tac
        k = np.minimum(k, max_tac)

    out[:, :, 0] = np.clip(c, 0.0, 100.0)
    out[:, :, 1] = np.clip(m, 0.0, 100.0)
    out[:, :, 2] = np.clip(y, 0.0, 100.0)
    out[:, :, 3] = np.clip(k, 0.0, 100.0)
    return out


def cmyk_u8_to_rgb_preview(
    cmyk_u8: np.ndarray,
    cmyk_icc_profile: Optional[str] = None,
) -> Image.Image:
    """Render accurate RGB preview image from CMYK uint8 ndarray for GUI display."""
    cmyk_im = Image.fromarray(cmyk_u8, mode="CMYK")
    src_profile_path = get_default_cmyk_profile(cmyk_icc_profile)
    if src_profile_path:
        try:
            src_profile = ImageCms.getOpenProfile(src_profile_path)
            srgb_path = get_default_srgb_profile()
            dst_profile = (
                ImageCms.getOpenProfile(srgb_path)
                if srgb_path
                else ImageCms.createProfile("sRGB")
            )
            return ImageCms.profileToProfile(
                cmyk_im,
                src_profile,
                dst_profile,
                renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
                outputMode="RGB",
            )
        except Exception:
            pass
    return cmyk_im.convert("RGB")


def render_tac_heatmap_preview(
    cmyk_u8: np.ndarray,
    max_tac: float = 300.0,
    cmyk_icc_profile: Optional[str] = None,
) -> Image.Image:
    """Render visual Total Ink Coverage heatmap: dimmed artwork + bright RED/YELLOW where TAC > max_tac."""
    rgb = np.array(cmyk_u8_to_rgb_preview(cmyk_u8, cmyk_icc_profile), dtype=np.float32)
    pct = cmyk_u8_to_pct(cmyk_u8)
    tac = pct.sum(axis=2)

    # Convert background to soft grayscale so red danger zones pop out clearly
    gray = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
    dim = 180.0 + (gray - 180.0) * 0.45  # light muted base
    out = np.stack([dim, dim, dim], axis=2)

    # Warning zone (near limit: max_tac - 20 .. max_tac): subtle amber tint
    near_mask = (tac >= max_tac - 20.0) & (tac <= max_tac + 0.05)
    out[near_mask, 0] = 245.0
    out[near_mask, 1] = 195.0
    out[near_mask, 2] = 65.0

    # Over limit (> max_tac): bright red -> deep magenta as severity grows
    over_mask = tac > (max_tac + 0.05)
    if np.any(over_mask):
        severity = np.clip((tac[over_mask] - max_tac) / 100.0, 0.0, 1.0)
        out[over_mask, 0] = 255.0
        out[over_mask, 1] = 45.0 * (1.0 - severity)
        out[over_mask, 2] = 45.0 + 140.0 * severity

    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), mode="RGB")


def render_four_color_black_preview(
    cmyk_u8: np.ndarray,
    config: PrepressConfig,
) -> Image.Image:
    """Highlight 4-color black regions in vivid cyan-violet over muted artwork."""
    rgb = np.array(cmyk_u8_to_rgb_preview(cmyk_u8, config.cmyk_icc_profile), dtype=np.float32)
    pct = cmyk_u8_to_pct(cmyk_u8)
    fcb_mask = detect_four_color_black_mask(
        pct,
        neutral_tolerance=config.neutral_tolerance,
        black_threshold=config.black_threshold,
    )
    gray = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
    dim = 190.0 + (gray - 190.0) * 0.40
    out = np.stack([dim, dim, dim], axis=2)
    out[fcb_mask, 0] = 255.0
    out[fcb_mask, 1] = 105.0
    out[fcb_mask, 2] = 0.0  # vivid orange for 4-color black zones
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), mode="RGB")


def render_plate_preview(cmyk_u8: np.ndarray, plate: str) -> Image.Image:
    """Render an individual C, M, Y, or K separation plate (or CMY-without-K view)."""
    p = plate.upper()
    h, w, _ = cmyk_u8.shape
    if p == "C":
        v = cmyk_u8[:, :, 0]
        rgb = np.stack([255 - v, np.full_like(v, 255), np.full_like(v, 255)], axis=2)
        return Image.fromarray(rgb, mode="RGB")
    if p == "M":
        v = cmyk_u8[:, :, 1]
        rgb = np.stack([np.full_like(v, 255), 255 - v, np.full_like(v, 255)], axis=2)
        return Image.fromarray(rgb, mode="RGB")
    if p == "Y":
        v = cmyk_u8[:, :, 2]
        rgb = np.stack([np.full_like(v, 255), np.full_like(v, 255), 255 - v], axis=2)
        return Image.fromarray(rgb, mode="RGB")
    if p == "K":
        v = 255 - cmyk_u8[:, :, 3]
        return Image.fromarray(np.stack([v, v, v], axis=2), mode="RGB")
    if p == "CMY_NO_K":
        # Crucial print check: hide the K plate! Pure K100 objects completely vanish!
        no_k = cmyk_u8.copy()
        no_k[:, :, 3] = 0
        return cmyk_u8_to_rgb_preview(no_k)
    return cmyk_u8_to_rgb_preview(cmyk_u8)


def save_cmyk_u8(
    cmyk_u8: np.ndarray,
    output_path: str | Path,
    dpi: Tuple[float, float] = (300, 300),
    cmyk_icc_profile: Optional[str] = None,
    embed_icc: bool = False,
) -> Path:
    """Save CMYK uint8 ndarray as lossless CMYK TIFF, CMYK PDF, or CMYK JPEG."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    im = Image.fromarray(cmyk_u8, mode="CMYK")
    icc_bytes = None
    if embed_icc:
        prof_path = get_default_cmyk_profile(cmyk_icc_profile)
        if prof_path:
            try:
                icc_bytes = Path(prof_path).read_bytes()
            except OSError:
                icc_bytes = None

    ext = out.suffix.lower()
    dpi_tuple = (float(dpi[0]), float(dpi[1])) if dpi and len(dpi) == 2 else (300.0, 300.0)
    if ext in (".tif", ".tiff"):
        kwargs = {"compression": "tiff_lzw", "dpi": dpi_tuple}
        if icc_bytes:
            kwargs["icc_profile"] = icc_bytes
        im.save(str(out), **kwargs)
    elif ext in (".jpg", ".jpeg"):
        kwargs = {"quality": 96, "subsampling": 0, "dpi": (int(round(dpi_tuple[0])), int(round(dpi_tuple[1])))}
        if icc_bytes:
            kwargs["icc_profile"] = icc_bytes
        im.save(str(out), **kwargs)
    elif ext == ".pdf":
        im.save(str(out), "PDF", resolution=dpi_tuple[0])
    else:
        im.save(str(out), compression="tiff_lzw", dpi=dpi_tuple)
    return out
