#!/usr/bin/env python3
"""
Генератор презентации PowerPoint / Google Slides (.pptx) из presentation/index.html.
Рендерит 7 векторных SVG-схем в PNG высокого разрешения через headless Google Chrome
и собирает 13 слайдов с темной инженерной темой, заглушками и заметками спикера.
"""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import lxml.html as lh
from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt


ROOT_DIR = Path(__file__).resolve().parent
HTML_PATH = ROOT_DIR / "index.html"
OUT_PPTX = ROOT_DIR / "autonomous_chess.pptx"

# Цветовая палитра (соответствует presentation/css/theme.css)
BG_MAIN = RGBColor(0x0C, 0x10, 0x17)
BG_CARD = RGBColor(0x15, 0x1B, 0x26)
BG_INNER = RGBColor(0x10, 0x15, 0x20)
BORDER_CARD = RGBColor(0x23, 0x2C, 0x3D)

TEXT_PRIMARY = RGBColor(0xF0, 0xF4, 0xFC)
TEXT_SECONDARY = RGBColor(0x9A, 0xA8, 0xBE)
TEXT_MUTED = RGBColor(0x64, 0x74, 0x8B)

ACCENT_EMERALD = RGBColor(0x00, 0xF5, 0xA0)
ACCENT_CYAN = RGBColor(0x00, 0xE5, 0xFF)
ACCENT_ORANGE = RGBColor(0xFF, 0x91, 0x00)
ACCENT_PURPLE = RGBColor(0xB3, 0x88, 0xFF)
ACCENT_RED = RGBColor(0xFF, 0x33, 0x66)

FONT_SANS = "DejaVu Sans"
FONT_MONO = "DejaVu Sans Mono"


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def extract_text_with_bold(el):
    """Возвращает список (text, is_bold) для элемента."""
    parts = []
    if el.text:
        parts.append((el.text, el.tag in ("strong", "b")))
    for child in el:
        if child.tag in ("strong", "b"):
            t = "".join(child.itertext())
            if t:
                parts.append((t, True))
        elif child.tag == "code":
            t = "".join(child.itertext())
            if t:
                parts.append((t, True))
        elif child.tag == "br":
            parts.append(("\n", False))
        else:
            parts.extend(extract_text_with_bold(child))
        if child.tail:
            parts.append((child.tail, False))
    return parts


def render_svg_to_png(svg_el, out_png: Path, tmp_dir: Path, idx: int) -> Path:
    """Рендерит SVG-элемент в PNG (2x) с помощью headless Google Chrome."""
    viewbox = svg_el.get("viewBox") or "0 0 800 450"
    vb_parts = [float(x) for x in re.split(r"[\s,]+", viewbox.strip()) if x]
    vb_w = vb_parts[2] if len(vb_parts) >= 4 else 800.0
    vb_h = vb_parts[3] if len(vb_parts) >= 4 else 450.0

    target_w = 1400
    target_h = max(300, int(round(target_w * (vb_h / vb_w))))

    svg_str = etree.tostring(svg_el, encoding="unicode")
    html_file = tmp_dir / f"svg_{idx}.html"
    raw_png = tmp_dir / f"raw_{idx}.png"

    html_content = f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  html, body {{
    width: {target_w}px;
    height: {target_h}px;
    background: #101520;
    overflow: hidden;
    font-family: "DejaVu Sans", Arial, sans-serif;
  }}
  svg {{
    width: {target_w}px;
    height: {target_h}px;
    display: block;
  }}
</style>
</head>
<body>{svg_str}</body>
</html>"""
    html_file.write_text(html_content, encoding="utf-8")

    cmd = [
        "google-chrome",
        "--headless",
        "--disable-gpu",
        "--no-sandbox",
        "--hide-scrollbars",
        f"--window-size={target_w},{target_h}",
        f"--screenshot={raw_png}",
        f"file://{html_file}",
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    img = Image.open(raw_png)
    img.save(out_png)
    return out_png


def set_slide_bg(slide, color: RGBColor):
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = color


def add_rect(slide, left, top, width, height, fill_color: RGBColor, border_color: RGBColor = None,
             border_pt: float = 1.0, dashed: bool = False, rounded: bool = True):
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shape = slide.shapes.add_shape(shape_type, left, top, width, height)
    if rounded and len(shape.adjustments) > 0:
        shape.adjustments[0] = 0.04
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill_color
    if border_color is not None:
        shape.line.color.rgb = border_color
        shape.line.width = Pt(border_pt)
        if dashed:
            shape.line.dash_style = MSO_LINE_DASH_STYLE.DASH
    else:
        shape.line.fill.background()
    return shape


def add_header(slide, kicker: str, title: str, subtitle: str, slide_num: int):
    # Верхний акцент-бар
    bar = add_rect(slide, Inches(0.55), Inches(0.32), Inches(0.08), Inches(0.88), ACCENT_EMERALD, rounded=False)

    tb = slide.shapes.add_textbox(Inches(0.72), Inches(0.24), Inches(11.6), Inches(1.05))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0

    p0 = tf.paragraphs[0]
    r0 = p0.add_run()
    r0.text = kicker.upper()
    r0.font.name = FONT_SANS
    r0.font.size = Pt(10)
    r0.font.bold = True
    r0.font.color.rgb = ACCENT_EMERALD

    p1 = tf.add_paragraph()
    r1 = p1.add_run()
    r1.text = title
    r1.font.name = FONT_SANS
    r1.font.size = Pt(22)
    r1.font.bold = True
    r1.font.color.rgb = TEXT_PRIMARY

    if subtitle:
        p2 = tf.add_paragraph()
        r2 = p2.add_run()
        r2.text = subtitle
        r2.font.name = FONT_SANS
        r2.font.size = Pt(11.5)
        r2.font.color.rgb = TEXT_SECONDARY

    # Нижний футер
    ft = slide.shapes.add_textbox(Inches(0.55), Inches(7.12), Inches(12.23), Inches(0.28))
    ftf = ft.text_frame
    ftf.margin_left = ftf.margin_right = ftf.margin_top = ftf.margin_bottom = 0
    fp = ftf.paragraphs[0]
    fr = fp.add_run()
    fr.text = f"MIPT FAB  ·  Автономная шахматная доска  ·  CoreXY + MCP23017 + Stockfish        [{slide_num} / 13]"
    fr.font.name = FONT_SANS
    fr.font.size = Pt(9.5)
    fr.font.color.rgb = TEXT_MUTED


def card_accent_color(card_el) -> RGBColor:
    cls = card_el.get("class", "")
    if "accent-red" in cls:
        return ACCENT_RED
    if "accent-emerald" in cls:
        return ACCENT_EMERALD
    if "accent-cyan" in cls:
        return ACCENT_CYAN
    if "accent-orange" in cls:
        return ACCENT_ORANGE
    if "accent-purple" in cls:
        return ACCENT_PURPLE
    return BORDER_CARD


def add_card_widget(slide, card_el, left, top, width, height, font_pt: float = 11.0):
    accent = card_accent_color(card_el)
    box = add_rect(slide, left, top, width, height, BG_CARD, border_color=BORDER_CARD, border_pt=1.0)
    # Цветная левая полоска-акцент
    if accent != BORDER_CARD:
        add_rect(slide, left, top + Inches(0.06), Inches(0.06), height - Inches(0.12), accent, rounded=False)

    tb = slide.shapes.add_textbox(
        left + Inches(0.16), top + Inches(0.10),
        width - Inches(0.26), height - Inches(0.18)
    )
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0

    first = True
    h3 = card_el.xpath("./h3")
    if h3:
        p = tf.paragraphs[0]
        first = False
        r = p.add_run()
        r.text = clean_text("".join(h3[0].itertext()))
        r.font.name = FONT_SANS
        r.font.size = Pt(font_pt + 2.0)
        r.font.bold = True
        r.font.color.rgb = accent if accent != BORDER_CARD else ACCENT_CYAN
        p.space_after = Pt(4)

    for child in card_el:
        if child.tag == "h3":
            continue
        if child.tag in ("ul", "ol"):
            for li in child.xpath("./li"):
                p = tf.paragraphs[0] if first else tf.add_paragraph()
                first = False
                p.space_after = Pt(3.5)
                rb = p.add_run()
                rb.text = "• "
                rb.font.name = FONT_SANS
                rb.font.size = Pt(font_pt)
                rb.font.bold = True
                rb.font.color.rgb = ACCENT_EMERALD

                for txt, is_bold in extract_text_with_bold(li):
                    t = re.sub(r"\s+", " ", txt)
                    if not t:
                        continue
                    r = p.add_run()
                    r.text = t
                    r.font.name = FONT_SANS
                    r.font.size = Pt(font_pt)
                    r.font.bold = is_bold
                    r.font.color.rgb = TEXT_PRIMARY if is_bold else TEXT_SECONDARY
        elif child.tag == "p":
            p = tf.paragraphs[0] if first else tf.add_paragraph()
            first = False
            p.space_after = Pt(3)
            for txt, is_bold in extract_text_with_bold(child):
                t = re.sub(r"\s+", " ", txt)
                if not t:
                    continue
                r = p.add_run()
                r.text = t
                r.font.name = FONT_SANS
                r.font.size = Pt(font_pt)
                r.font.bold = is_bold
                r.font.color.rgb = TEXT_PRIMARY if is_bold else TEXT_SECONDARY
        elif child.tag == "pre" or "formula-box" in child.get("class", ""):
            p = tf.paragraphs[0] if first else tf.add_paragraph()
            first = False
            p.space_before = Pt(2)
            p.space_after = Pt(3)
            r = p.add_run()
            r.text = clean_text("".join(child.itertext()))
            r.font.name = FONT_MONO
            r.font.size = Pt(max(9.0, font_pt - 1.0))
            r.font.bold = True
            r.font.color.rgb = ACCENT_CYAN
        elif child.tag == "table":
            rows = child.xpath(".//tr")
            for r_idx, tr in enumerate(rows):
                cells = [clean_text("".join(td.itertext())) for td in tr.xpath("./th|./td")]
                if not cells:
                    continue
                p = tf.paragraphs[0] if first else tf.add_paragraph()
                first = False
                p.space_after = Pt(2.5)
                r = p.add_run()
                r.text = "  |  ".join(cells)
                r.font.name = FONT_SANS
                r.font.size = Pt(max(9.0, font_pt - 1.5))
                r.font.bold = (r_idx == 0)
                r.font.color.rgb = ACCENT_EMERALD if r_idx == 0 else TEXT_SECONDARY


def first_text(el, xpath_expr: str) -> str:
    nodes = el.xpath(xpath_expr)
    if not nodes:
        return ""
    return clean_text("".join(nodes[0].itertext()))


def add_placeholder_widget(slide, ph_el, left, top, width, height):
    badge = first_text(ph_el, './/span[contains(@class,"media-badge")]') or "[МЕДИА]"
    title = first_text(ph_el, './/span[contains(@class,"media-title")]')
    desc = first_text(ph_el, './/p[contains(@class,"media-desc")]')
    meta = first_text(ph_el, './/span[contains(@class,"media-meta")]')

    add_rect(slide, left, top, width, height, BG_INNER, border_color=ACCENT_CYAN, border_pt=1.5, dashed=True)
    tb = slide.shapes.add_textbox(
        left + Inches(0.18), top + Inches(0.16),
        width - Inches(0.36), height - Inches(0.32)
    )
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE

    p0 = tf.paragraphs[0]
    p0.alignment = PP_ALIGN.CENTER
    p0.space_after = Pt(6)
    r0 = p0.add_run()
    r0.text = badge
    r0.font.name = FONT_MONO
    r0.font.size = Pt(12)
    r0.font.bold = True
    r0.font.color.rgb = ACCENT_ORANGE

    p1 = tf.add_paragraph()
    p1.alignment = PP_ALIGN.CENTER
    p1.space_after = Pt(6)
    r1 = p1.add_run()
    r1.text = title
    r1.font.name = FONT_SANS
    r1.font.size = Pt(13)
    r1.font.bold = True
    r1.font.color.rgb = TEXT_PRIMARY

    p2 = tf.add_paragraph()
    p2.alignment = PP_ALIGN.CENTER
    p2.space_after = Pt(6)
    r2 = p2.add_run()
    r2.text = desc
    r2.font.name = FONT_SANS
    r2.font.size = Pt(10.5)
    r2.font.color.rgb = TEXT_SECONDARY

    if meta:
        p3 = tf.add_paragraph()
        p3.alignment = PP_ALIGN.CENTER
        r3 = p3.add_run()
        r3.text = meta
        r3.font.name = FONT_MONO
        r3.font.size = Pt(9)
        r3.font.color.rgb = TEXT_MUTED


def add_svg_image(slide, png_path: Path, left, top, max_w, max_h):
    add_rect(slide, left, top, max_w, max_h, BG_INNER, border_color=BORDER_CARD, border_pt=1.0)
    with Image.open(png_path) as im:
        iw, ih = im.size
    pad = Inches(0.08)
    avail_w = max_w - 2 * pad
    avail_h = max_h - 2 * pad
    ratio = min(avail_w / iw, avail_h / ih)
    w = int(iw * ratio)
    h = int(ih * ratio)
    x = left + (max_w - w) // 2
    y = top + (max_h - h) // 2
    slide.shapes.add_picture(str(png_path), x, y, width=w, height=h)


def add_notes(slide, sec_el):
    notes_els = sec_el.xpath('.//aside[contains(@class,"notes")]')
    if not notes_els:
        return
    lines = []
    for child in notes_els[0]:
        if child.tag in ("ul", "ol"):
            for li in child.xpath("./li"):
                lines.append("• " + clean_text("".join(li.itertext())))
        else:
            t = clean_text("".join(child.itertext()))
            if t:
                lines.append(t)
    notes_slide = slide.notes_slide
    notes_slide.notes_text_frame.text = "\n".join(lines)


def build_presentation():
    doc = lh.parse(str(HTML_PATH)).getroot()
    sections = doc.xpath('//div[@class="slides"]/section')
    assert len(sections) == 13, f"Expected 13 slides, got {len(sections)}"

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    tmp_dir = Path(tempfile.mkdtemp(prefix="chess_pptx_"))
    try:
        # Рендерим все SVG-схемы заранее
        svg_png_map = {}
        svg_counter = 0
        for idx, sec in enumerate(sections, 1):
            svgs = sec.xpath(".//svg")
            if svgs:
                svg_counter += 1
                out_png = tmp_dir / f"diagram_{idx}.png"
                render_svg_to_png(svgs[0], out_png, tmp_dir, svg_counter)
                svg_png_map[idx] = out_png

        for idx, sec in enumerate(sections, 1):
            slide = prs.slides.add_slide(blank_layout)
            set_slide_bg(slide, BG_MAIN)

            kicker = first_text(sec, './/span[contains(@class,"slide-kicker") or contains(@class,"hero-eyebrow")]')
            title = first_text(sec, './/h1 | .//h2')
            sub = first_text(sec, './/p[contains(@class,"slide-subtitle") or contains(@class,"hero-subtitle")]')

            cards = sec.xpath('.//div[contains(@class,"card") and not(contains(@class,"kpi-card"))]')
            phs = sec.xpath('.//div[contains(@class,"media-placeholder") and not(contains(@class,"media-placeholder-head"))]')
            kpis = sec.xpath('.//div[contains(@class,"kpi-card")]')
            svg_png = svg_png_map.get(idx)

            if idx == 1:
                # Слайд 1: Титульный (KPI 2x2 слева + крупная заглушка справа)
                add_header(slide, kicker, title, sub, idx)
                kpi_colors = [ACCENT_EMERALD, ACCENT_CYAN, ACCENT_ORANGE, ACCENT_PURPLE]
                for k_i, kpi in enumerate(kpis[:4]):
                    col = k_i % 2
                    row = k_i // 2
                    kx = Inches(0.60) + col * Inches(3.25)
                    ky = Inches(1.55) + row * Inches(1.75)
                    kw, kh = Inches(3.08), Inches(1.55)
                    add_rect(slide, kx, ky, kw, kh, BG_CARD, border_color=BORDER_CARD, border_pt=1.0)
                    add_rect(slide, kx, ky + Inches(0.06), Inches(0.06), kh - Inches(0.12), kpi_colors[k_i], rounded=False)

                    lbl = clean_text("".join(kpi.xpath('.//span[contains(@class,"kpi-label")]/text()')))
                    val = clean_text("".join(kpi.xpath('.//span[contains(@class,"kpi-value")]/text()')))
                    ksub = clean_text("".join(kpi.xpath('.//span[contains(@class,"kpi-sub")]/text()')))
                    tb = slide.shapes.add_textbox(kx + Inches(0.18), ky + Inches(0.16), kw - Inches(0.28), kh - Inches(0.24))
                    tf = tb.text_frame
                    tf.word_wrap = True
                    p0 = tf.paragraphs[0]
                    r0 = p0.add_run()
                    r0.text = lbl.upper()
                    r0.font.name = FONT_SANS
                    r0.font.size = Pt(10)
                    r0.font.bold = True
                    r0.font.color.rgb = TEXT_MUTED

                    p1 = tf.add_paragraph()
                    r1 = p1.add_run()
                    r1.text = val
                    r1.font.name = FONT_SANS
                    r1.font.size = Pt(20)
                    r1.font.bold = True
                    r1.font.color.rgb = kpi_colors[k_i]

                    p2 = tf.add_paragraph()
                    r2 = p2.add_run()
                    r2.text = ksub
                    r2.font.name = FONT_SANS
                    r2.font.size = Pt(10)
                    r2.font.color.rgb = TEXT_SECONDARY

                # Стек технологий
                pills = [clean_text(p) for p in sec.xpath('.//span[contains(@class,"tech-pill")]/text()')]
                if pills:
                    ptb = slide.shapes.add_textbox(Inches(0.60), Inches(5.15), Inches(6.35), Inches(1.4))
                    ptf = ptb.text_frame
                    ptf.word_wrap = True
                    pp = ptf.paragraphs[0]
                    pr = pp.add_run()
                    pr.text = "Стек:  " + "  •  ".join(pills)
                    pr.font.name = FONT_MONO
                    pr.font.size = Pt(10.5)
                    pr.font.color.rgb = ACCENT_EMERALD

                if phs:
                    add_placeholder_widget(slide, phs[0], Inches(7.25), Inches(1.55), Inches(5.50), Inches(5.20))

            else:
                add_header(slide, kicker, title, sub, idx)
                top_y = Inches(1.42)
                avail_h = Inches(5.52)

                if svg_png and phs:
                    # Слева: карточки + SVG или заглушка, справа: SVG + заглушка
                    # У нас на слайдах 7, 8, 9, 10: 1 или 2 карточки + 1 SVG + 1 placeholder
                    left_w = Inches(6.05)
                    right_x = Inches(6.80)
                    right_w = Inches(5.98)

                    # Левая колонка: карточки
                    if len(cards) == 1:
                        add_card_widget(slide, cards[0], Inches(0.55), top_y, left_w, Inches(3.25), font_pt=10.5)
                        add_placeholder_widget(slide, phs[0], Inches(0.55), top_y + Inches(3.40), left_w, Inches(2.12))
                        add_svg_image(slide, svg_png, right_x, top_y, right_w, avail_h)
                    else:
                        # 2 карточки слева, SVG + placeholder справа (например, Слайд 10)
                        h_each = (avail_h - Inches(0.15)) / 2
                        add_card_widget(slide, cards[0], Inches(0.55), top_y, left_w, h_each, font_pt=10.0)
                        add_card_widget(slide, cards[1], Inches(0.55), top_y + h_each + Inches(0.15), left_w, h_each, font_pt=10.0)
                        add_svg_image(slide, svg_png, right_x, top_y, right_w, Inches(3.40))
                        add_placeholder_widget(slide, phs[0], right_x, top_y + Inches(3.55), right_w, Inches(1.97))

                elif svg_png and not phs:
                    # Слайды 3, 5, 6: крупный SVG + карточки снизу или справа
                    if len(cards) == 3:
                        # SVG сверху/слева, 3 карточки снизу или справа
                        if idx == 3:
                            # Слайд 3: Архитектура (SVG сверху, 3 карточки снизу)
                            add_svg_image(slide, svg_png, Inches(0.55), top_y, Inches(12.23), Inches(3.35))
                            cw = Inches(3.96)
                            for c_i, c in enumerate(cards):
                                add_card_widget(slide, c, Inches(0.55) + c_i * Inches(4.135), top_y + Inches(3.50), cw, Inches(2.02), font_pt=9.5)
                        else:
                            # Слайды 5, 6: SVG слева, 3 карточки справа столбиком
                            add_svg_image(slide, svg_png, Inches(0.55), top_y, Inches(6.25), avail_h)
                            ch = (avail_h - Inches(0.28)) / 3
                            for c_i, c in enumerate(cards):
                                add_card_widget(slide, c, Inches(6.98), top_y + c_i * (ch + Inches(0.14)), Inches(5.80), ch, font_pt=9.8)
                    else:
                        add_svg_image(slide, svg_png, Inches(0.55), top_y, Inches(6.30), avail_h)
                        if cards:
                            ch = (avail_h - Inches(0.15) * (len(cards) - 1)) / len(cards)
                            for c_i, c in enumerate(cards):
                                add_card_widget(slide, c, Inches(7.02), top_y + c_i * (ch + Inches(0.15)), Inches(5.76), ch, font_pt=10.0)

                elif phs and not svg_png:
                    # Слайды 2, 4, 11, 12: карточки + заглушки без SVG
                    if idx == 4:
                        # 2 карточки слева, 2 заглушки справа
                        ch = (avail_h - Inches(0.16)) / 2
                        for c_i, c in enumerate(cards[:2]):
                            add_card_widget(slide, c, Inches(0.55), top_y + c_i * (ch + Inches(0.16)), Inches(6.05), ch, font_pt=10.5)
                        for p_i, p in enumerate(phs[:2]):
                            add_placeholder_widget(slide, p, Inches(6.80), top_y + p_i * (ch + Inches(0.16)), Inches(5.98), ch)
                    elif len(cards) <= 2:
                        ch = (avail_h - Inches(0.16) * max(0, len(cards) - 1)) / max(1, len(cards))
                        for c_i, c in enumerate(cards):
                            add_card_widget(slide, c, Inches(0.55), top_y + c_i * (ch + Inches(0.16)), Inches(6.20), ch, font_pt=10.5)
                        add_placeholder_widget(slide, phs[0], Inches(6.95), top_y, Inches(5.83), avail_h)
                    else:
                        # 3 или 4 карточки (Слайды 11, 12)
                        left_cards = cards[:2]
                        right_cards = cards[2:]
                        ch_l = (avail_h - Inches(0.16)) / len(left_cards)
                        for c_i, c in enumerate(left_cards):
                            add_card_widget(slide, c, Inches(0.55), top_y + c_i * (ch_l + Inches(0.16)), Inches(6.05), ch_l, font_pt=9.8)
                        # Правая колонка: оставшиеся карточки + placeholder
                        n_r = len(right_cards) + 1
                        ch_r = (avail_h - Inches(0.14) * (n_r - 1)) / n_r
                        for c_i, c in enumerate(right_cards):
                            add_card_widget(slide, c, Inches(6.80), top_y + c_i * (ch_r + Inches(0.14)), Inches(5.98), ch_r, font_pt=9.5)
                        add_placeholder_widget(slide, phs[0], Inches(6.80), top_y + len(right_cards) * (ch_r + Inches(0.14)), Inches(5.98), ch_r)
                else:
                    # Слайд 13: 2 колонки карточек на всю ширину
                    if len(cards) >= 2:
                        add_card_widget(slide, cards[0], Inches(0.55), top_y, Inches(6.00), avail_h, font_pt=10.5)
                        add_card_widget(slide, cards[1], Inches(6.78), top_y, Inches(6.00), avail_h, font_pt=10.5)

            add_notes(slide, sec)

        raw_out = tmp_dir / "raw_out.pptx"
        prs.save(str(raw_out))
        # Нормализация OOXML через LibreOffice для 100% совместимости с Google Презентациями
        if shutil.which("libreoffice"):
            subprocess.run(
                ["libreoffice", "--headless", "--convert-to", "pptx", str(raw_out), "--outdir", str(tmp_dir / "lo")],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            shutil.copy2(tmp_dir / "lo" / "raw_out.pptx", OUT_PPTX)
        else:
            shutil.copy2(raw_out, OUT_PPTX)
        print(f"Successfully generated {OUT_PPTX} ({len(prs.slides)} slides)")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    build_presentation()
