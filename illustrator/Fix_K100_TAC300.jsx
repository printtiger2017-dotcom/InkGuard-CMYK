/**
 * InkGuard-CMYK — Adobe Illustrator ExtendScript Helper
 * 一鍵修正目前 AI 文件中的向量物件與文字：
 *   1. 四色黑（近中性深黑）轉純 K100 (C:0 M:0 Y:0 K:100)
 *   2. CMYK 總墨量 > 300% 透過 GCR 降回 <= 300%
 *
 * 使用方式：在 Adobe Illustrator 點選「檔案 -> 指令碼 -> 其他指令碼...」執行本檔案。
 */
(function () {
    if (app.documents.length === 0) {
        alert("請先在 Adobe Illustrator 開啟一個 CMYK 文件。");
        return;
    }

    var doc = app.activeDocument;
    if (doc.documentColorSpace !== DocumentColorSpace.CMYK) {
        alert("目前文件色彩模式為 RGB，請先從「檔案 -> 文件色彩模式 -> CMYK 色彩」轉換後再執行。");
        return;
    }

    var MAX_TAC = 300.0;
    var NEUTRAL_TOL = 18.0;
    var BLACK_MIN_EFF = 65.0;
    var SNAP_K100 = 92.0;

    var fixedK100Count = 0;
    var fixedTacCount = 0;

    function fixCmykColor(col) {
        if (!col || col.typename !== "CMYKColor") return false;
        var c = col.cyan;
        var m = col.magenta;
        var y = col.yellow;
        var k = col.black;
        var changed = false;

        var cmyMax = Math.max(c, Math.max(m, y));
        var cmyMin = Math.min(c, Math.min(m, y));
        var chroma = cmyMax - cmyMin;
        var grayCmy = 0.30 * c + 0.59 * m + 0.11 * y;
        var effK = 100.0 * (1.0 - (1.0 - k / 100.0) * (1.0 - grayCmy / 100.0));

        // 1. Smart 4-color black -> pure K
        if (cmyMax >= 5.0 && chroma <= NEUTRAL_TOL && effK >= BLACK_MIN_EFF) {
            col.cyan = 0;
            col.magenta = 0;
            col.yellow = 0;
            col.black = effK >= SNAP_K100 ? 100 : Math.min(100, Math.round(effK * 10) / 10);
            fixedK100Count++;
            return true;
        }

        // 2. GCR Total Ink Coverage <= MAX_TAC
        var tac = c + m + y + k;
        if (tac > MAX_TAC + 0.05) {
            var excess = tac - MAX_TAC;
            var gray = cmyMin;
            var kHeadroom = Math.max(0, 100.0 - k);
            var delta = Math.min(gray, Math.min(kHeadroom, excess * 0.5));
            c -= delta;
            m -= delta;
            y -= delta;
            k += delta;

            var tac2 = c + m + y + k;
            if (tac2 > MAX_TAC) {
                var cmySum = c + m + y;
                var allowedCmy = Math.max(0, MAX_TAC - k);
                if (cmySum > 0.0001) {
                    var scale = allowedCmy / cmySum;
                    c *= scale;
                    m *= scale;
                    y *= scale;
                }
            }
            col.cyan = Math.max(0, Math.min(100, Math.round(c * 10) / 10));
            col.magenta = Math.max(0, Math.min(100, Math.round(m * 10) / 10));
            col.yellow = Math.max(0, Math.min(100, Math.round(y * 10) / 10));
            col.black = Math.max(0, Math.min(100, Math.round(k * 10) / 10));
            fixedTacCount++;
            changed = true;
        }
        return changed;
    }

    // Fix all PathItems (including inside groups and compound paths)
    for (var i = 0; i < doc.pathItems.length; i++) {
        var p = doc.pathItems[i];
        if (p.locked || p.hidden || p.layer.locked) continue;
        try {
            if (p.filled && p.fillColor) {
                var fc = p.fillColor;
                if (fixCmykColor(fc)) p.fillColor = fc;
            }
            if (p.stroked && p.strokeColor) {
                var sc = p.strokeColor;
                if (fixCmykColor(sc)) p.strokeColor = sc;
            }
        } catch (e) {}
    }

    // Fix all TextFrames
    for (var t = 0; t < doc.textFrames.length; t++) {
        var tf = doc.textFrames[t];
        if (tf.locked || tf.hidden || tf.layer.locked) continue;
        try {
            var ca = tf.textRange.characterAttributes;
            if (ca.fillColor && ca.fillColor.typename === "CMYKColor") {
                var tfc = ca.fillColor;
                if (fixCmykColor(tfc)) ca.fillColor = tfc;
            }
            if (ca.strokeColor && ca.strokeColor.typename === "CMYKColor") {
                var tsc = ca.strokeColor;
                if (fixCmykColor(tsc)) ca.strokeColor = tsc;
            }
        } catch (e) {}
    }

    app.redraw();
    alert(
        "InkGuard-CMYK 修正完成！\n\n" +
        "• 四色黑轉純 K100：" + fixedK100Count + " 處\n" +
        "• 超過 " + MAX_TAC + "% 總墨量降墨：" + fixedTacCount + " 處\n\n" +
        "註：若文件內含點陣圖（Raster），請使用 InkGuard-CMYK 桌面軟體處理後重新置入。"
    );
})();
