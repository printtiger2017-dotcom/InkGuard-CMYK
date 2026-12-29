# InkGuard-CMYK

**開源印刷印前工具：四色黑自動轉純 K100 · GCR 智慧降低 CMYK 總墨值（≤ 300%）**

> Open-source prepress desktop app & CLI for print shops: automatically converts 4-color rich black to pure **K100** (`C:0 M:0 Y:0 K:100`) and reduces excessive CMYK Total Ink Coverage (**TAC / TIC**) to **≤ 300%** using Gray Component Replacement (**GCR**).

![InkGuard-CMYK Desktop App](docs/screenshot.png)

---

## 核心功能 Features

- **桌面 GUI 視窗 App（支援拖拉批次處理）**：直接把客戶傳來的圖檔或整個資料夾拖曳到視窗，一鍵完成批次降墨與轉純黑，絕不覆蓋原始客戶檔案。
- **多格式完整支援**：
  - **點陣圖檔**：`JPG` / `JPEG` / `PNG` / `TIFF` / `PSD` / `BMP` / `WEBP`（支援 RGB / RGBA 自動依本機 CMYK ICC 如 `JapanColor2001Coated` / `CoatedFOGRA39` 轉 CMYK）
  - **PDF 印刷檔**：支援 **「智慧保留向量 + 修正內嵌圖片」**（同時改寫 PDF 向量四色黑文字/線條與點陣圖）與 **「300 DPI CMYK 強制重算降墨」** 雙模式，並透過 Ghostscript 真實分色驗證。
- **即時印前視覺檢測**：
  - **超標紅區熱圖（>300%）**：一眼找出背印、糊墨風險區域，對比修正前後差異。
  - **四色黑偵測圖**：橘色標示中性四色黑區塊。
  - **關 K 版分色預覽**：隱藏 K 版檢查純黑物件是否完全從 C/M/Y 版消失（同 Illustrator 分色預覽）。
  - **即時游標 CMYK 滴管**：滑鼠移過畫面任何像素，底部即時並排顯示 **「修正前 vs 修正後」的 C / M / Y / K 與總墨量 %**。
- **專業印刷降墨演算法（非暴力調淡）**：
  1. **智慧四色黑轉純 K100（Smart K100）**：僅將近中性灰黑（如文字、條碼、QR Code、深黑底）置換為純 `K` 版（深度 ≥92% 自動鎖定 `K100`），同時保護彩色照片中的深紅、深藍、深棕不偏色。另提供 **強力全圖純 K**（QR Code / 黑白線稿專用）與 **關閉** 模式。
  2. **GCR 灰成分置換降總墨（TAC ≤ 300%，可自訂 200%–340%）**：先將超標像素中的等量 `C+M+Y` 移轉至 `K`（每轉移 Δ 可降 2Δ 總墨量且維持視覺濃度），若 `K` 已達 100% 仍超標，再等比例縮放 `C/M/Y` 維持色相不偏，並於 8-bit 整數量化層確保 **0 像素超標**。
- **附贈 Adobe Illustrator 腳本**：`illustrator/Fix_K100_TAC300.jsx` 可直接在 AI 內修正開啟中文件的向量四色黑與 >300% 物件。

---

## 快速開始 Quick Start

### 1. 環境需求
- Python 3.10+（macOS / Windows / Linux）
- （選用，PDF 真實分色預覽與柵格化需要）Ghostscript：
  ```bash
  # macOS (Homebrew)
  brew install ghostscript
  ```

### 2. 安裝與啟動桌面 App
```bash
git clone https://github.com/printtiger2017-dotcom/InkGuard-CMYK.git
cd InkGuard-CMYK
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 啟動桌面視窗 App
python -m inkguard.gui
```

#### macOS 一鍵建立桌面 `.app` 應用程式
```bash
bash build_mac_app.sh
# 雙擊 InkGuard-CMYK.app 或 launch_mac.command 即可開啟
```

---

## 命令列批次模式 CLI Usage

```bash
# 處理單一檔案（預設：智慧轉 K100 + 總墨量 ≤ 300%，輸出 CMYK LZW TIFF）
python -m inkguard.cli customer_artwork.png

# 批次處理整個資料夾，限制總墨量 280%（銅版紙），並輸出 JSON 印前檢測報告
python -m inkguard.cli ./customer_files -o ./print_ready --max-tac 280 --report ./print_ready/report.json

# QR Code / 黑白線稿強制全圖轉純 K100
python -m inkguard.cli qr.png --k100-mode strict --format tiff

# 修正客戶 PDF 印刷檔（智慧保留向量與文字）
python -m inkguard.cli brochure.pdf --pdf-mode smart --max-tac 300
```

---

## Adobe Illustrator 腳本使用方式

1. 在 Adobe Illustrator 開啟 CMYK 文件。
2. 點選上方選單 **「檔案 → 指令碼 → 其他指令碼...」**。
3. 選擇專案內的 `illustrator/Fix_K100_TAC300.jsx`，即可一鍵修正文件內所有向量與文字的四色黑（轉 K100）與超標總墨量（≤300%）。

---

## 測試 Tests

```bash
pytest -v
```

## 授權 License

[MIT License](LICENSE) — 歡迎印刷同業、設計工作室免費使用、修改與貢獻。
