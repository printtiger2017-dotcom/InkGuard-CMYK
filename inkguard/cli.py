"""Command-line interface for InkGuard-CMYK."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from . import __app_name__, __version__
from .engine import PrepressConfig
from .processor import collect_input_files, process_file, write_batch_report


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="inkguard",
        description=f"{__app_name__} v{__version__} — 四色黑轉純 K100 & CMYK 總墨量降墨工具（≤300%）",
    )
    p.add_argument("inputs", nargs="*", help="輸入圖檔或資料夾（支援 JPG / PNG / TIFF / PSD / PDF）")
    p.add_argument("-o", "--output-dir", type=Path, default=None, help="輸出資料夾（預設為原檔同資料夾）")
    p.add_argument("--max-tac", type=float, default=300.0, help="總墨量上限百分比（預設 300）")
    p.add_argument(
        "--k100-mode",
        choices=("smart", "strict", "off"),
        default="smart",
        help="四色黑轉純 K100 模式：smart（智慧保留彩色）/ strict（全圖純K）/ off（關閉）",
    )
    p.add_argument("--neutral-tolerance", type=float, default=18.0, help="中性灰黑容差百分比（預設 18）")
    p.add_argument("--black-threshold", type=float, default=65.0, help="啟動四色黑轉換黑度門檻（預設 65）")
    p.add_argument(
        "--format",
        choices=("tiff", "pdf", "jpg"),
        default="tiff",
        help="點陣圖輸出格式（預設 tiff）",
    )
    p.add_argument(
        "--pdf-mode",
        choices=("smart", "rasterize"),
        default="smart",
        help="PDF 處理模式：smart（保留向量並修正內嵌圖）/ rasterize（300DPI 強制 CMYK 重算）",
    )
    p.add_argument("--pdf-dpi", type=int, default=300, help="PDF 柵格化解析度（預設 300）")
    p.add_argument("--icc", type=str, default=None, help="自訂 CMYK ICC 描述檔路徑")
    p.add_argument("--report", type=Path, default=None, help="輸出 JSON 印前檢測報告路徑")
    p.add_argument("--gui", action="store_true", help="啟動桌面視窗介面")
    p.add_argument("-V", "--version", action="version", version=f"{__app_name__} {__version__}")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.gui or not args.inputs:
        from .gui import main as gui_main

        return gui_main()

    files = collect_input_files(args.inputs)
    if not files:
        print("找不到支援的圖檔（支援 JPG / PNG / TIFF / PSD / PDF）。", file=sys.stderr)
        return 1

    cfg = PrepressConfig(
        max_tac=args.max_tac,
        k100_mode=args.k100_mode,
        neutral_tolerance=args.neutral_tolerance,
        black_threshold=args.black_threshold,
        cmyk_icc_profile=args.icc,
        output_format=args.format,
        pdf_mode=args.pdf_mode,
        pdf_dpi=args.pdf_dpi,
    )

    results = []
    for fpath in files:
        res = process_file(fpath, output_dir=args.output_dir, config=cfg)
        results.append(res)
        if res.success:
            b_tac = f"{res.before_stats.max_tac:.1f}%" if res.before_stats else "N/A"
            a_tac = f"{res.after_stats.max_tac:.1f}%" if res.after_stats else "N/A"
            print(f"[OK] {fpath.name} -> {res.output_path.name}  (最高總墨量: {b_tac} -> {a_tac})")
        else:
            print(f"[ERR] {fpath.name}: {res.error}", file=sys.stderr)

    if args.report:
        write_batch_report(results, args.report)
        print(f"報告已儲存：{args.report}")

    return 0 if all(r.success for r in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
