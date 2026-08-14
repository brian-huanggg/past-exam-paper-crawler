"""Generate a synthetic Chinese exam paper PDF for OCR tests.

Real past papers cannot be committed (copyright), so the OCR tests run against
a paper built here: Traditional-Chinese prose, numbered/sub-numbered questions,
inline and displayed formulas, and a vector circuit figure with its own labels.
Those are exactly the features that trip a naive OCR pipeline.

A CJK-capable font is required.  Point EXAM_CJK_FONT at one (any Noto Sans CJK
/ Source Han Sans / SimHei .otf or .ttf) or the tests that need it skip.
"""

from __future__ import annotations

import os
from pathlib import Path

CJK_FONT_ENV = "EXAM_CJK_FONT"

SEARCH_PATHS = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "C:/Windows/Fonts/msjh.ttc",
)


def find_cjk_font() -> Path | None:
    if env := os.environ.get(CJK_FONT_ENV):
        path = Path(env)
        if path.exists():
            return path
    for candidate in SEARCH_PATHS:
        path = Path(candidate)
        if path.exists():
            return path
    return None


def build_exam_pdf(dest: Path, font_path: Path) -> Path:
    """Render a two-page mock exam paper to `dest`."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(TTFont("CJK", str(font_path)))
    width, height = A4
    pdf = canvas.Canvas(str(dest), pagesize=A4)
    pdf.setTitle("mock exam paper")

    # ---------------- page 1 ----------------
    pdf.setFont("CJK", 15)
    pdf.drawCentredString(width / 2, height - 60, "國立臺灣大學 114 學年度碩士班招生考試試題")
    pdf.setFont("CJK", 12)
    pdf.drawCentredString(width / 2, height - 82, "科目：電子學    系所組別：電子工程學研究所")
    pdf.setFont("CJK", 10)
    pdf.drawString(60, height - 104, "注意：本試題共 2 頁，請於答案卷上作答，計算過程須完整寫出。")

    y = height - 150
    pdf.setFont("CJK", 12)
    pdf.drawString(60, y, "一、(25 分) 考慮下圖之共源極放大器，假設電晶體工作於飽和區。")
    y -= 22
    pdf.drawString(85, y, "(1) 求小訊號電壓增益 Av = vout / vin。")
    y -= 20
    pdf.setFont("Helvetica-Oblique", 12)
    pdf.drawString(110, y, "Av = -gm x (RD || ro),   gm = 2 ID / (VGS - Vth)")
    y -= 22
    pdf.setFont("CJK", 12)
    pdf.drawString(85, y, "(2) 若 ID = 0.5 mA、VGS - Vth = 0.2 V、RD = 10 kΩ，求 Av 之數值。")
    y -= 20
    pdf.drawString(85, y, "(3) 說明通道長度調變效應對增益的影響。")

    # A vector circuit figure with in-figure labels.
    fig_top, fig_left = y - 30, 120
    fig_w, fig_h = 300, 150
    pdf.setLineWidth(1)
    pdf.rect(fig_left, fig_top - fig_h, fig_w, fig_h)
    pdf.line(fig_left + 40, fig_top - 30, fig_left + 120, fig_top - 30)      # VDD rail
    pdf.line(fig_left + 120, fig_top - 30, fig_left + 120, fig_top - 60)     # RD
    pdf.rect(fig_left + 112, fig_top - 90, 16, 30)
    pdf.line(fig_left + 120, fig_top - 90, fig_left + 120, fig_top - 110)    # drain
    pdf.line(fig_left + 100, fig_top - 110, fig_left + 140, fig_top - 110)   # gate bar
    pdf.line(fig_left + 120, fig_top - 110, fig_left + 120, fig_top - 130)   # source
    pdf.line(fig_left + 40, fig_top - 130, fig_left + 200, fig_top - 130)    # ground
    pdf.setFont("Helvetica", 9)
    pdf.drawString(fig_left + 30, fig_top - 26, "VDD")
    pdf.drawString(fig_left + 132, fig_top - 78, "RD")
    pdf.drawString(fig_left + 60, fig_top - 108, "vin")
    pdf.drawString(fig_left + 200, fig_top - 60, "vout")
    pdf.setFont("CJK", 10)
    pdf.drawCentredString(fig_left + fig_w / 2, fig_top - fig_h - 14, "圖一、共源極放大器")

    y = fig_top - fig_h - 45
    pdf.setFont("CJK", 12)
    pdf.drawString(60, y, "二、(20 分) 一負回授放大器之開迴路增益為 A，回授係數為 β。")
    y -= 22
    pdf.drawString(85, y, "(1) 推導閉迴路增益 Af 之表示式。")
    y -= 20
    pdf.setFont("Helvetica-Oblique", 12)
    pdf.drawString(110, y, "Af = A / (1 + A x beta)")
    y -= 22
    pdf.setFont("CJK", 12)
    pdf.drawString(85, y, "(2) 若 A = 1000、β = 0.01，計算 Af 與靈敏度。")
    pdf.setFont("CJK", 10)
    pdf.drawCentredString(width / 2, 40, "第 1 頁，共 2 頁")
    pdf.showPage()

    # ---------------- page 2 ----------------
    pdf.setFont("CJK", 12)
    y = height - 80
    pdf.drawString(60, y, "三、(30 分) 下列為一運算放大器之規格，請回答下列問題。")
    y -= 24
    pdf.drawString(85, y, "(1) 定義單位增益頻寬 (unity-gain bandwidth) 並說明其與相位邊限之關係。")
    y -= 22
    pdf.drawString(85, y, "(2) 若主極點位於 fp1 = 1 kHz，直流增益為 80 dB，求單位增益頻寬。")
    y -= 22
    pdf.setFont("Helvetica-Oblique", 12)
    pdf.drawString(110, y, "GBW = Av0 x fp1,   PM = 180 - arctan(f / fp1) - arctan(f / fp2)")
    y -= 26
    pdf.setFont("CJK", 12)
    pdf.drawString(85, y, "(3) 若要求相位邊限大於 60 度，說明補償電容應如何選擇。")
    y -= 34
    pdf.drawString(60, y, "四、(25 分) 考慮一 CMOS 反相器，電源電壓 VDD = 1.8 V。")
    y -= 24
    pdf.drawString(85, y, "(1) 求切換臨界電壓 VM 之表示式。")
    y -= 22
    pdf.drawString(85, y, "(2) 說明短路電流 (short-circuit current) 產生的原因。")
    y -= 22
    pdf.drawString(85, y, "(3) 動態功耗與時脈頻率的關係為何？請寫出公式。")
    y -= 20
    pdf.setFont("Helvetica-Oblique", 12)
    pdf.drawString(110, y, "Pdyn = alpha x CL x VDD^2 x f")
    pdf.setFont("CJK", 10)
    pdf.drawCentredString(width / 2, 40, "第 2 頁，共 2 頁")
    pdf.showPage()
    pdf.save()
    return dest


def build_scanned_pdf(source: Path, dest: Path, dpi: int = 150, rotate: int = 0) -> Path:
    """Re-render `source` as page images, mimicking a scanned paper.

    This removes the text layer, forcing the pipeline down its OCR path.
    """
    import pypdfium2 as pdfium
    from PIL import Image

    doc = pdfium.PdfDocument(str(source))
    images: list[Image.Image] = []
    try:
        for index in range(len(doc)):
            page = doc[index]
            image = page.render(scale=dpi / 72).to_pil().convert("L")
            if rotate:
                image = image.rotate(rotate, expand=True, fillcolor=255)
            images.append(image)
    finally:
        doc.close()

    images[0].save(
        dest, save_all=True, append_images=images[1:], resolution=float(dpi)
    )
    return dest


if __name__ == "__main__":  # pragma: no cover - manual helper
    font = find_cjk_font()
    if font is None:
        raise SystemExit(f"no CJK font found; set {CJK_FONT_ENV}")
    out = Path(__file__).parent / "data"
    out.mkdir(exist_ok=True)
    born = build_exam_pdf(out / "mock_exam_digital.pdf", font)
    build_scanned_pdf(born, out / "mock_exam_scanned.pdf")
    print(f"wrote {born} and its scanned twin")
