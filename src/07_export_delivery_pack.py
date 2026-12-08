"""Module 07b — Commercial Delivery Pack (6-Plate A4 PDF + 4-Slide 1080x1350 Social Carousel).

Generates from the 300 DPI PNG plates in ``assets/``:
  1. ``assets/matopiba_pivot_audit_bho764_completo.pdf`` (6 pages, A4 Landscape)
  2. ``assets/social_carousel/slide_01_capa.png`` .. ``slide_04_prova.png`` (1080x1350 px)
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import textwrap

from PIL import Image, ImageDraw, ImageFont
from rich.logging import RichHandler
from tqdm import tqdm

PLATES = (
    "01_bacia_corrente_overview.png",
    "02_case_audit_764629_sicar.png",
    "03_expansion_and_land_conversion.png",
    "04_zoom_desmatamento_764417.png",
    "05_zoom_conflito_764952.png",
    "06_dinamica_seca_2025_2026.png",
)

SLIDE_W = 1080
SLIDE_H = 1350

# Normalized crop boxes matching ABNT A4 Landscape geometry in 06_generate_maps.py
MAIN_MAP_BOX = (14.5 / 297.0, 14.0 / 210.0, 199.0 / 297.0, 196.0 / 210.0)
# Slide 1 crops below the North arrow medallion (medallion bottom Y = 34.2 mm)
SLIDE1_MAP_BOX = (18.0 / 297.0, 35.5 / 210.0, 195.0 / 297.0, 193.0 / 210.0)
# Right inset (37.0x30.5 mm) trimmed horizontally by ~8.2% per side to match MAIN_MAP_BOX (1.014) 1:1
RIGHT_INSET_ALIGNED_BOX = (254.5 / 297.0, 12.2 / 210.0, 285.5 / 297.0, 41.8 / 210.0)


def _setup_logger() -> logging.Logger:
    logger = logging.getLogger("matopiba.delivery_pack")
    if not logger.handlers:
        handler = RichHandler(rich_tracebacks=True, show_time=True, show_path=False)
        handler.setFormatter(logging.Formatter("%(message)s", datefmt="[%X]"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger


LOGGER = _setup_logger()


def _load_font(size_px: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/TTF/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
        ]
    )
    for fp in candidates:
        if Path(fp).is_file():
            return ImageFont.truetype(fp, size=size_px)
    return ImageFont.load_default()


def _crop_norm(img: Image.Image, norm_box: tuple[float, float, float, float]) -> Image.Image:
    w, h = img.size
    return img.crop((int(w * norm_box[0]), int(h * norm_box[1]), int(w * norm_box[2]), int(h * norm_box[3])))


def _fit_contain(img: Image.Image, max_w: int, max_h: int) -> Image.Image:
    scale = min(max_w / img.width, max_h / img.height)
    new_size = (max(1, int(round(img.width * scale))), max(1, int(round(img.height * scale))))
    return img.resize(new_size, Image.Resampling.LANCZOS)


def _fit_cover(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    scale = max(target_w / img.width, target_h / img.height)
    nw = max(target_w, int(round(img.width * scale)))
    nh = max(target_h, int(round(img.height * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    left = (nw - target_w) // 2
    top = (nh - target_h) // 2
    return resized.crop((left, top, left + target_w, top + target_h))


def _draw_wrapped_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    xy: tuple[int, int],
    font: ImageFont.ImageFont,
    fill: str,
    max_chars: int,
    line_spacing: int = 12,
) -> int:
    x, y = xy
    for line in textwrap.wrap(text, width=max_chars):
        draw.text((x, y), line, font=font, fill=fill)
        bbox = draw.textbbox((x, y), line, font=font)
        y = bbox[3] + line_spacing
    return y


def _draw_badge(draw: ImageDraw.ImageDraw, text: str, xy: tuple[int, int], bg: str, fg: str) -> None:
    font = _load_font(22, bold=True)
    x, y = xy
    tb = draw.textbbox((0, 0), text, font=font)
    pw, ph = (tb[2] - tb[0]) + 34, (tb[3] - tb[1]) + 20
    draw.rounded_rectangle([x, y, x + pw, y + ph], radius=10, fill=bg)
    draw.text((x + 17, y + 8), text, font=font, fill=fg)


def export_combined_pdf(assets_dir: Path, out_pdf: Path) -> Path:
    """Export all 6 300 DPI PNG plates into a single A4 Landscape PDF."""
    pages: list[Image.Image] = []
    for name in tqdm(PLATES, desc="Montando PDF A4 Paisagem", unit="prancha"):
        p = assets_dir / name
        if not p.is_file():
            raise FileNotFoundError(f"Prancha ausente para PDF: {p}. Rode pixi run maps antes.")
        with Image.open(p) as im:
            pages.append(im.convert("RGB"))

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    pages[0].save(
        out_pdf,
        "PDF",
        resolution=300.0,
        save_all=True,
        append_images=pages[1:],
    )
    LOGGER.info("PDF consolidado exportado: %s (%d pranchas)", out_pdf, len(pages))
    return out_pdf


def build_social_carousel(assets_dir: Path, out_dir: Path) -> list[Path]:
    """Generate 4 mobile-first 1080x1350 px carousel slides."""
    out_dir.mkdir(parents=True, exist_ok=True)
    p2 = Image.open(assets_dir / PLATES[1]).convert("RGB")
    p4 = Image.open(assets_dir / PLATES[3]).convert("RGB")
    p6 = Image.open(assets_dir / PLATES[5]).convert("RGB")

    f_h1 = _load_font(54, bold=True)
    f_h2 = _load_font(42, bold=True)
    f_kpi = _load_font(48, bold=True)
    f_body = _load_font(30, bold=False)
    f_small = _load_font(24, bold=False)

    created: list[Path] = []

    # Slide 01 — Capa (Folha 02 crop: 9 pivôs sem outorga no CAR)
    s1 = Image.new("RGB", (SLIDE_W, SLIDE_H), "#0F172A")
    d1 = ImageDraw.Draw(s1)
    _draw_badge(d1, "AUDITORIA GEOAI • RIO CORRENTE (BA)", (60, 56), "#DC2626", "#FFFFFF")
    y_next = _draw_wrapped_text(
        d1,
        "9 pivôs ativos. Demanda de 2.523 m³/h. Outorga registrada: ZERO.",
        (60, 128),
        f_h1,
        "#F8FAFC",
        max_chars=28,
        line_spacing=10,
    )
    map_crop_2 = _fit_cover(_crop_norm(p2, SLIDE1_MAP_BOX), 960, 820)
    s1.paste(map_crop_2, (60, y_next + 26))
    d1.rectangle([60, y_next + 26, 1020, y_next + 846], outline="#FACC15", width=4)
    d1.text((60, 1270), "Sentinel-2 RGB + SICAR/CEFIR • Ottobacia 764629 | Deslize ->", font=f_small, fill="#94A3B8")
    out1 = out_dir / "slide_01_capa.png"
    s1.save(out1, optimize=True)
    created.append(out1)

    # Slide 02 — ESG (Folha 04 Antes MapBiomas 10m 2021 vs Depois Sentinel-2)
    s2 = Image.new("RGB", (SLIDE_W, SLIDE_H), "#0F172A")
    d2 = ImageDraw.Draw(s2)
    _draw_badge(d2, "EVIDÊNCIA ESG • OTTOBACIA 764417", (60, 56), "#E11D48", "#FFFFFF")
    y2 = _draw_wrapped_text(
        d2,
        "1.659,7 ha de Cerrado suprimidos pós-2021 (MapBiomas 10m + PRODES/INPE).",
        (60, 128),
        f_h1,
        "#F8FAFC",
        max_chars=28,
        line_spacing=10,
    )
    wc_before = _fit_cover(_crop_norm(p4, RIGHT_INSET_ALIGNED_BOX), 462, 462)
    s2_after = _fit_cover(_crop_norm(p4, MAIN_MAP_BOX), 462, 462)
    box_y = y2 + 44
    s2.paste(wc_before, (60, box_y))
    s2.paste(s2_after, (558, box_y))
    d2.rectangle([60, box_y, 522, box_y + 462], outline="#22C55E", width=4)
    d2.rectangle([558, box_y, 1020, box_y + 462], outline="#E11D48", width=4)
    _draw_badge(d2, "ANTES (MapBiomas 2021)", (76, box_y + 18), "#15803D", "#FFFFFF")
    _draw_badge(d2, "DEPOIS (Sentinel-2)", (574, box_y + 18), "#E11D48", "#FFFFFF")
    _draw_wrapped_text(
        d2,
        "13 pivôs implantados sobre vegetação nativa geram +4.166,1 m³/h de demanda adicional.",
        (60, box_y + 506),
        f_body,
        "#CBD5E1",
        max_chars=44,
        line_spacing=10,
    )
    d2.text((60, 1270), "Correntina / BA • MapBiomas 10m (Col. 4) + PRODES Cerrado + YOLOv11l-seg", font=f_small, fill="#94A3B8")
    out2 = out_dir / "slide_02_esg.png"
    s2.save(out2, optimize=True)
    created.append(out2)

    # Slide 03 — Escala Interanual + Sobrecarga 764952
    s3 = Image.new("RGB", (SLIDE_W, SLIDE_H), "#0F172A")
    d3 = ImageDraw.Draw(s3)
    _draw_badge(d3, "DINÂMICA INTERANUAL • 2025 → 2026", (60, 56), "#D97706", "#FFFFFF")
    d3.text((60, 128), "Pressão hídrica dispara na seca", font=f_h2, fill="#F8FAFC")

    # 2 High-Contrast KPI Cards
    d3.rounded_rectangle([60, 200, 525, 420], radius=16, fill="#1E293B", outline="#E11D48", width=3)
    d3.text((86, 226), "+109.082 m³/h", font=f_kpi, fill="#FB7185")
    d3.text((86, 326), "Salto líquido de demanda\n2025 → 2026 (272 reativados)", font=f_small, fill="#E2E8F0")

    d3.rounded_rectangle([555, 200, 1020, 420], radius=16, fill="#1E293B", outline="#F59E0B", width=3)
    d3.text((581, 232), "Sobrecarga 6,16x", font=_load_font(34, bold=True), fill="#FBBF24")
    d3.text((581, 315), "Déficit crítico na Ottobacia\n764952 (-5.156 m³/h)", font=f_small, fill="#E2E8F0")

    map_crop_6 = _fit_contain(_crop_norm(p6, MAIN_MAP_BOX), 960, 760)
    mx = (SLIDE_W - map_crop_6.width) // 2
    s3.paste(map_crop_6, (mx, 455))
    d3.text((60, 1270), "360 novos pivôs + 272 reativados • Bacia BHO 764 (34.712,7 km²)", font=f_small, fill="#94A3B8")
    out3 = out_dir / "slide_03_escala.png"
    s3.save(out3, optimize=True)
    created.append(out3)

    # Slide 04 — Entrega Dossiê Técnico (sem expor números da bacia) + CTA
    s4 = Image.new("RGB", (SLIDE_W, SLIDE_H), "#0F172A")
    d4 = ImageDraw.Draw(s4)
    _draw_badge(d4, "6 PRANCHAS TÉCNICAS • DADOS AUDITADOS", (60, 56), "#059669", "#FFFFFF")
    y4_head = _draw_wrapped_text(
        d4,
        "O que entregamos no Dossiê Técnico (ABNT / 300 DPI)",
        (60, 128),
        f_h1,
        "#F8FAFC",
        max_chars=28,
        line_spacing=10,
    )

    pillars = [
        (
            "#38BDF8",
            "1. Varredura GeoAI em Sentinel-2 (ativos vs. pousio)",
            "Segmentação de pivôs em 10 m com classificação operacional física via NDVI.",
        ),
        (
            "#F59E0B",
            "2. Cruzamento Fundiário SICAR/CEFIR + Outorgas INEMA/CNARH",
            "Auditoria em domínio duplo (superficial e aquífero) vinculada à matrícula CAR.",
        ),
        (
            "#E11D48",
            "3. Laudos Periciais por Imóvel e Ottobacia (Crédito & ESG)",
            "Evidência antes/depois (MapBiomas 10m + PRODES) e balanço hídrico local pronto para decisão.",
        ),
    ]
    py = y4_head + 28
    f_pillar_t = _load_font(30, bold=True)
    f_pillar_d = _load_font(25, bold=False)
    for accent_c, p_title, p_desc in pillars:
        d4.rounded_rectangle([60, py, 1020, py + 172], radius=14, fill="#1E293B", outline="#334155", width=2)
        d4.rounded_rectangle([60, py, 74, py + 172], radius=6, fill=accent_c)
        yt = _draw_wrapped_text(d4, p_title, (96, py + 22), f_pillar_t, "#F8FAFC", max_chars=46, line_spacing=6)
        _draw_wrapped_text(d4, p_desc, (96, yt + 6), f_pillar_d, "#CBD5E1", max_chars=56, line_spacing=6)
        py += 196

    d4.rounded_rectangle([60, 910, 1020, 1225], radius=18, fill="#064E3B", outline="#10B981", width=3)
    y_cta = _draw_wrapped_text(
        d4,
        "Atua com crédito rural, outorga ou compliance na Bahia?",
        (92, 945),
        _load_font(38, bold=True),
        "#F8FAFC",
        max_chars=36,
        line_spacing=10,
    )
    _draw_wrapped_text(
        d4,
        "Envie uma mensagem direta para receber o dossiê completo (6 pranchas) ou discutir auditorias na sua região.",
        (92, y_cta + 18),
        f_body,
        "#A7F3D0",
        max_chars=44,
        line_spacing=10,
    )
    d4.text((60, 1270), "Maryna • Engenheira Agrônoma | GeoAI & Recursos Hídricos", font=f_small, fill="#94A3B8")
    out4 = out_dir / "slide_04_prova.png"
    s4.save(out4, optimize=True)
    created.append(out4)

    LOGGER.info("Carrossel social gerado em %s (%d slides 1080x1350)", out_dir, len(created))
    return created


def main() -> None:
    parser = argparse.ArgumentParser(description="Export 6-plate PDF + 1080x1350 social carousel.")
    parser.add_argument("--assets-dir", type=Path, default=Path("assets"))
    parser.add_argument("--out-pdf", type=Path, default=Path("assets/matopiba_pivot_audit_bho764_completo.pdf"))
    parser.add_argument("--carousel-dir", type=Path, default=Path("assets/social_carousel"))
    args = parser.parse_args()

    export_combined_pdf(args.assets_dir, args.out_pdf)
    build_social_carousel(args.assets_dir, args.carousel_dir)


if __name__ == "__main__":
    main()
