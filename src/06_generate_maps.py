"""Module 06 — Headless PyQGIS Cartographic Plates (A4 Landscape 297x210 mm, 300 DPI, ABNT/IBGE).

Replicates the editorial architecture, ABNT/IBGE margin seal, horizontal coordinate grid,
dual localization insets with QgsLayoutItemMapOverview, native quantitative synthesis table,
and medallion North arrow from ``04b_pyqgis_build_layouts.py`` inside Conda ``qgis_ltr``.

Outputs:
  1. ``assets/01_bacia_corrente_overview.png`` — Rio Corrente Basin (BHO 764) macro audit map (01 / 06).
  2. ``assets/02_case_audit_764629_sicar.png`` — Forensic Sentinel-2 RGB + SICAR zoom on 764629 (02 / 06).
  3. ``assets/03_expansion_and_land_conversion.png`` — Post-ANA expansion (2022–2025) & Cerrado conversion (03 / 06).
  4. ``assets/04_zoom_desmatamento_764417.png`` — Forensic zoom on post-2021 native conversion in 764417 (04 / 06).
  5. ``assets/05_zoom_conflito_764952.png`` — Forensic water conflict zoom on 764952 (05 / 06).
  6. ``assets/06_dinamica_seca_2025_2026.png`` — Interannual dynamics Seca 2025 vs. Seca 2026 (06 / 06).
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import time

# ---------------------------------------------------------------------------
# 1. Headless Conda QGIS Environment Setup BEFORE importing qgis.*
# ---------------------------------------------------------------------------
CONDA_PREFIX = "/home/maryna/anaconda3/envs/qgis_ltr"
os.environ.pop("PYTHONHOME", None)
os.environ["PROJ_DATA"] = f"{CONDA_PREFIX}/share/proj"
os.environ["PROJ_LIB"] = f"{CONDA_PREFIX}/share/proj"
os.environ["GDAL_DATA"] = f"{CONDA_PREFIX}/share/gdal"
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

for _qgis_py in (
    f"{CONDA_PREFIX}/share/qgis/python",
    f"{CONDA_PREFIX}/share/qgis/python/plugins",
):
    if _qgis_py not in sys.path:
        sys.path.insert(0, _qgis_py)

from qgis.PyQt.QtCore import QLocale, QPointF, Qt
from qgis.PyQt.QtGui import QColor, QFont, QPolygonF
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsContrastEnhancement,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsLabelingEngineSettings,
    QgsLayoutExporter,
    QgsLayoutItem,
    QgsLayoutItemLabel,
    QgsLayoutItemLegend,
    QgsLayoutItemMap,
    QgsLayoutItemMapGrid,
    QgsLayoutItemMapOverview,
    QgsLayoutItemPage,
    QgsLayoutItemPicture,
    QgsLayoutItemPolyline,
    QgsLayoutItemScaleBar,
    QgsLayoutItemShape,
    QgsLayoutMeasurement,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsLegendRenderer,
    QgsLegendStyle,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsMultiBandColorRenderer,
    QgsPalettedRasterRenderer,
    QgsPalLayerSettings,
    QgsPrintLayout,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsRuleBasedRenderer,
    QgsScaleBarSettings,
    QgsSimpleLineSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)

# ---------------------------------------------------------------------------
# 2. ABNT/IBGE A4 Landscape Millimetric Geometry (297 x 210 mm)
# ---------------------------------------------------------------------------
CRS_METRIC = "EPSG:31983"
CRS_GEO = "EPSG:4674"

PAGE_W = 297.0
PAGE_H = 210.0

# Outer ABNT Frame: X=6..291 (W=285), Y=6..204 (H=198) | Sidebar Divider X=205 mm
MAIN_MAP_X = 13.5
MAIN_MAP_Y = 13.0
MAIN_MAP_W = 186.5
MAIN_MAP_H = 184.0

COL_X = 205.0
COL_W = 86.0
COL_CENTER_X = COL_X + COL_W / 2.0  # 248.0 mm
SCALEBAR_Y = 150.2

# Minimalist ABNT North Arrow SVG (two-tone crisp arrow with white halo)
NORTH_ARROW_CLEAN_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 138">
  <text x="50" y="30" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="27" font-weight="bold" fill="#0F172A" stroke="#FFFFFF" stroke-width="6" paint-order="stroke">N</text>
  <polygon points="50,38 23,120 50,98 77,120" fill="none" stroke="#FFFFFF" stroke-width="7" stroke-linejoin="round"/>
  <polygon points="50,38 23,120 50,98" fill="#0F172A" stroke="#0F172A" stroke-width="2.2" stroke-linejoin="round"/>
  <polygon points="50,38 77,120 50,98" fill="#FFFFFF" stroke="#0F172A" stroke-width="2.2" stroke-linejoin="round"/>
</svg>
"""


# ---------------------------------------------------------------------------
# 3. Safe PyQGIS 3.44 / Qt5 Enum & Formatting Helpers
# ---------------------------------------------------------------------------
def _enum(obj, *names):
    for name in names:
        cur = obj
        ok = True
        for part in name.split("."):
            if hasattr(cur, part):
                cur = getattr(cur, part)
            else:
                ok = False
                break
        if ok:
            return cur
    raise AttributeError(f"Enum nao encontrado em {obj}: {names}")


MM_UNIT = _enum(Qgis, "LayoutUnit.Millimeters") if hasattr(Qgis, "LayoutUnit") else QgsUnitTypes.LayoutMillimeters
DIST_KM = _enum(Qgis, "DistanceUnit.Kilometers") if hasattr(Qgis, "DistanceUnit") else QgsUnitTypes.DistanceKilometers
ALIGN_LEFT = _enum(Qt, "AlignmentFlag.AlignLeft", "AlignLeft")
ALIGN_CENTER = _enum(Qt, "AlignmentFlag.AlignHCenter", "AlignHCenter")
ALIGN_RIGHT = _enum(Qt, "AlignmentFlag.AlignRight", "AlignRight")
ALIGN_TOP = _enum(Qt, "AlignmentFlag.AlignTop", "AlignTop")
ALIGN_VCENTER = _enum(Qt, "AlignmentFlag.AlignVCenter", "AlignVCenter")
EXPORT_SUCCESS = _enum(QgsLayoutExporter, "ExportResult.Success", "Success")
REF_UPPER_LEFT = _enum(QgsLayoutItem, "ReferencePoint.UpperLeft", "UpperLeft")


def fmt_br(val: float, decimals: int = 1) -> str:
    s = f"{float(val):,.{decimals}f}"
    return s.replace(",", "_").replace(".", ",").replace("_", ".")


def fmt_int(val: int) -> str:
    return f"{int(val):,}".replace(",", ".")


def mask_car_code(cod_imovel: str) -> str:
    """Mask the middle of a SICAR hash for LGPD compliance (e.g., BA-2909307-11E1****5B12)."""
    code = str(cod_imovel).strip()
    parts = code.split("-")
    if len(parts) >= 3 and len(parts[-1]) > 8:
        h = parts[-1]
        parts[-1] = f"{h[:4]}****{h[-4:]}"
        return "-".join(parts)
    if len(code) > 12:
        return f"{code[:8]}****{code[-4:]}"
    return code


def _make_text_format(
    size_pt: float,
    color_hex: str = "#0F172A",
    bold: bool = False,
    italic: bool = False,
    buffer_mm: float = 0.0,
    buffer_color_hex: str = "#FFFFFF",
    buffer_alpha: int = 240,
    letter_spacing: float = 0.0,
) -> QgsTextFormat:
    fmt = QgsTextFormat()
    font = QFont("DejaVu Sans")
    font.setPointSizeF(size_pt)
    font.setBold(bold)
    font.setItalic(italic)
    if letter_spacing > 0.0:
        font.setLetterSpacing(QFont.AbsoluteSpacing, letter_spacing)
    fmt.setFont(font)
    fmt.setSize(size_pt)
    fmt.setColor(QColor(color_hex))
    if buffer_mm > 0.0:
        buf = QgsTextBufferSettings()
        buf.setEnabled(True)
        buf.setSize(buffer_mm)
        bc = QColor(buffer_color_hex)
        bc.setAlpha(buffer_alpha)
        buf.setColor(bc)
        fmt.setBuffer(buf)
    return fmt


# ---------------------------------------------------------------------------
# 4. Editorial Primitives (Frames, Headers, Native Stats Table, Legend, Scale)
# ---------------------------------------------------------------------------
def _add_rect(
    layout: QgsPrintLayout,
    x: float,
    y: float,
    w: float,
    h: float,
    fill_hex: str | None = None,
    stroke_hex: str = "#0F172A",
    stroke_mm: float = 0.25,
) -> QgsLayoutItemShape:
    shape = QgsLayoutItemShape(layout)
    shape.setShapeType(_enum(QgsLayoutItemShape, "Shape.Rectangle", "Rectangle"))
    shape.attemptMove(QgsLayoutPoint(x, y, MM_UNIT))
    shape.attemptResize(QgsLayoutSize(w, h, MM_UNIT))
    props = {
        "color": fill_hex if fill_hex else "0,0,0,0",
        "style": "solid" if fill_hex else "no",
        "outline_color": stroke_hex,
        "outline_width": str(stroke_mm),
        "outline_width_unit": "MM",
    }
    if stroke_mm <= 0.0:
        props["outline_style"] = "no"
    shape.setSymbol(QgsFillSymbol.createSimple(props))
    layout.addLayoutItem(shape)
    return shape


def _add_line(
    layout: QgsPrintLayout,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    stroke_hex: str = "#0F172A",
    stroke_mm: float = 0.28,
) -> QgsLayoutItemPolyline:
    poly = QPolygonF([QPointF(x1, y1), QPointF(x2, y2)])
    line = QgsLayoutItemPolyline(poly, layout)
    line.setSymbol(
        QgsLineSymbol.createSimple(
            {"color": stroke_hex, "width": str(stroke_mm), "width_unit": "MM", "line_style": "solid"}
        )
    )
    layout.addLayoutItem(line)
    return line


def _add_label(
    layout: QgsPrintLayout,
    text: str,
    x: float,
    y: float,
    w: float,
    h: float,
    size_pt: float = 8.0,
    bold: bool = False,
    italic: bool = False,
    color_hex: str = "#0F172A",
    halign=ALIGN_LEFT,
    valign=ALIGN_VCENTER,
    margin_x: float = 1.0,
    margin_y: float = 0.2,
    html_mode: bool = False,
    letter_spacing: float = 0.0,
) -> QgsLayoutItemLabel:
    lbl = QgsLayoutItemLabel(layout)
    if html_mode:
        lbl.setMode(_enum(QgsLayoutItemLabel, "Mode.ModeHtml", "ModeHtml"))
    lbl.setText(text)
    fmt = _make_text_format(size_pt, color_hex, bold=bold, italic=italic, letter_spacing=letter_spacing)
    if hasattr(lbl, "setTextFormat"):
        lbl.setTextFormat(fmt)
    else:
        lbl.setFont(fmt.font())
        lbl.setFontColor(QColor(color_hex))
    lbl.setHAlign(halign)
    lbl.setVAlign(valign)
    lbl.setMarginX(0.0 if html_mode else margin_x)
    lbl.setMarginY(0.0 if html_mode else margin_y)
    lbl.attemptMove(QgsLayoutPoint(x, y, MM_UNIT))
    lbl.attemptResize(QgsLayoutSize(w, h, MM_UNIT))
    layout.addLayoutItem(lbl)
    return lbl


def _add_block_header(layout: QgsPrintLayout, title: str, x: float, y: float, w: float, h: float = 4.6) -> None:
    _add_rect(layout, x, y, w, h, fill_hex="#F1F5F9", stroke_hex="#CBD5E1", stroke_mm=0.18)
    _add_label(
        layout,
        title,
        x,
        y,
        w,
        h,
        size_pt=7.6,
        bold=True,
        color_hex="#0F172A",
        halign=ALIGN_CENTER,
        valign=ALIGN_VCENTER,
        margin_x=0.6,
        margin_y=0.0,
    )


def _add_native_stats_table(
    layout: QgsPrintLayout,
    x: float,
    y_start: float,
    w: float,
    rows_spec: list[tuple[str, str, str]],
    lbl_ratio: float = 0.54,
    val_pt: float = 7.8,
    lbl_pt: float = 7.6,
    row_h: float = 5.0,
) -> None:
    """4 native zebra-striped rows with crisp hairline dividers — zero clipping risk."""
    for idx, (lbl_txt, val_txt, val_color) in enumerate(rows_spec):
        ry = y_start + idx * row_h
        if idx % 2 == 0:
            _add_rect(layout, x, ry, w, row_h, fill_hex="#F8FAFC", stroke_hex="#F8FAFC", stroke_mm=0.0)
        _add_line(layout, x, ry + row_h, x + w, ry + row_h, stroke_hex="#CBD5E1", stroke_mm=0.15)
        _add_label(
            layout,
            lbl_txt,
            x=x + 0.3,
            y=ry,
            w=w * lbl_ratio,
            h=row_h,
            size_pt=lbl_pt,
            bold=False,
            color_hex="#1E293B",
            halign=ALIGN_LEFT,
            valign=ALIGN_VCENTER,
            margin_x=0.5,
            margin_y=0.0,
        )
        _add_label(
            layout,
            val_txt,
            x=x + w * (lbl_ratio - 0.04),
            y=ry,
            w=w * (1.0 - lbl_ratio + 0.04) - 0.3,
            h=row_h,
            size_pt=val_pt,
            bold=True,
            color_hex=val_color,
            halign=ALIGN_RIGHT,
            valign=ALIGN_VCENTER,
            margin_x=0.5,
            margin_y=0.0,
        )


def _add_medallion_north_arrow(
    layout: QgsPrintLayout,
    main_map: QgsLayoutItemMap,
    svg_path: Path,
) -> None:
    """Opaque white rounded medallion (16 x 19 mm) + label blocker + minimalist North arrow."""
    med_w = 16.0
    med_h = 19.0
    med_x = MAIN_MAP_X + MAIN_MAP_W - med_w - 2.2
    med_y = MAIN_MAP_Y + 2.2

    medallion = QgsLayoutItemShape(layout)
    medallion.setShapeType(_enum(QgsLayoutItemShape, "Shape.Rectangle", "Rectangle"))
    medallion.attemptMove(QgsLayoutPoint(med_x, med_y, MM_UNIT))
    medallion.attemptResize(QgsLayoutSize(med_w, med_h, MM_UNIT))
    if hasattr(medallion, "setCornerRadius"):
        medallion.setCornerRadius(QgsLayoutMeasurement(2.0, MM_UNIT))
    medallion.setSymbol(
        QgsFillSymbol.createSimple(
            {
                "color": "255,255,255,245",
                "style": "solid",
                "outline_color": "#CBD5E1",
                "outline_width": "0.22",
                "outline_width_unit": "MM",
            }
        )
    )
    layout.addLayoutItem(medallion)
    if hasattr(main_map, "setLabelBlockingItems"):
        main_map.setLabelBlockingItems([medallion])

    north_w = 10.2
    north_h = 13.8
    north_pic = QgsLayoutItemPicture(layout)
    north_pic.setPicturePath(str(svg_path))
    north_pic.setResizeMode(_enum(QgsLayoutItemPicture, "ResizeMode.Zoom", "Zoom"))
    north_pic.attemptMove(
        QgsLayoutPoint(med_x + 0.5 * (med_w - north_w), med_y + 0.5 * (med_h - north_h), MM_UNIT)
    )
    north_pic.attemptResize(QgsLayoutSize(north_w, north_h, MM_UNIT))
    layout.addLayoutItem(north_pic)


def _configure_geo_grid_horizontal(
    map_item: QgsLayoutItemMap,
    project: QgsProject,
    view_ext_utm: QgsRectangle,
    interval_deg: float,
    precision: int = 1,
    draw_lines: bool = True,
) -> QgsLayoutItemMapGrid:
    """Configure EPSG:4326 grid with 100% HORIZONTAL 8.5pt labels on Top, Bottom & Left, suppressing corner clashes."""
    ct = QgsCoordinateTransform(QgsCoordinateReferenceSystem(CRS_METRIC), QgsCoordinateReferenceSystem(CRS_GEO), project)
    geo_bb = ct.transformBoundingBox(view_ext_utm)
    gx_min, gx_max = geo_bb.xMinimum(), geo_bb.xMaximum()
    gy_min, gy_max = geo_bb.yMinimum(), geo_bb.yMaximum()
    tol_x = (gx_max - gx_min) * 0.06
    tol_y = (gy_max - gy_min) * 0.06

    grid = QgsLayoutItemMapGrid("Grade_Geo_4326", map_item)
    map_item.grids().addGrid(grid)
    grid.setEnabled(True)
    grid.setCrs(QgsCoordinateReferenceSystem(CRS_GEO))
    grid.setUnits(_enum(QgsLayoutItemMapGrid, "GridUnit.MapUnit", "MapUnit"))
    if draw_lines:
        grid.setStyle(_enum(QgsLayoutItemMapGrid, "GridStyle.Cross", "Cross"))
        grid.setCrossLength(2.2)
        grid.setGridLineColor(QColor("#64748B"))
        grid.setGridLineWidth(0.15)
    else:
        grid.setStyle(_enum(QgsLayoutItemMapGrid, "GridStyle.FrameAnnotationsOnly", "FrameAnnotationsOnly"))

    grid.setIntervalX(interval_deg)
    grid.setIntervalY(interval_deg)

    grid.setFrameStyle(_enum(QgsLayoutItemMapGrid, "FrameStyle.ExteriorTicks", "ExteriorTicks"))
    grid.setFrameWidth(1.0)
    grid.setFramePenSize(0.24)
    grid.setFramePenColor(QColor("#0F172A"))

    grid.setAnnotationEnabled(True)
    grid.setAnnotationFormat(_enum(QgsLayoutItemMapGrid, "AnnotationFormat.CustomFormat", "CustomFormat"))
    grid.setAnnotationExpression(
        "CASE "
        f"WHEN @grid_axis = 'x' AND ((@grid_number - {gx_min:.6f}) < {tol_x:.6f} "
        f"OR ({gx_max:.6f} - @grid_number) < {tol_x:.6f}) THEN '' "
        f"WHEN @grid_axis = 'y' AND ((@grid_number - {gy_min:.6f}) < {tol_y:.6f} "
        f"OR ({gy_max:.6f} - @grid_number) < {tol_y:.6f}) THEN '' "
        f"ELSE format_number(abs(@grid_number), {precision}, 'pt') || '°' || "
        "CASE WHEN @grid_axis = 'x' THEN CASE WHEN @grid_number < 0 THEN 'W' ELSE 'E' END "
        "ELSE CASE WHEN @grid_number < 0 THEN 'S' ELSE 'N' END END END"
    )

    grid_fmt = _make_text_format(7.5, "#1E293B", bold=False)
    if hasattr(grid, "setAnnotationTextFormat"):
        grid.setAnnotationTextFormat(grid_fmt)
    else:
        grid.setAnnotationFont(grid_fmt.font())
        grid.setAnnotationFontColor(QColor("#1E293B"))
    grid.setAnnotationPrecision(precision)
    grid.setAnnotationFrameDistance(0.8)

    top_s = _enum(QgsLayoutItemMapGrid, "BorderSide.Top", "Top")
    bot_s = _enum(QgsLayoutItemMapGrid, "BorderSide.Bottom", "Bottom")
    left_s = _enum(QgsLayoutItemMapGrid, "BorderSide.Left", "Left")
    right_s = _enum(QgsLayoutItemMapGrid, "BorderSide.Right", "Right")

    disp_lon = _enum(QgsLayoutItemMapGrid, "DisplayMode.LongitudeOnly", "LongitudeOnly")
    disp_lat = _enum(QgsLayoutItemMapGrid, "DisplayMode.LatitudeOnly", "LatitudeOnly")
    disp_off = _enum(QgsLayoutItemMapGrid, "DisplayMode.HideAll", "HideAll")
    dir_horiz = _enum(QgsLayoutItemMapGrid, "AnnotationDirection.Horizontal", "Horizontal")
    try:
        dir_vert = _enum(Qgis, "MapGridAnnotationDirection.Vertical")
    except AttributeError:
        dir_vert = _enum(QgsLayoutItemMapGrid, "AnnotationDirection.Vertical", "Vertical")
    pos_out = _enum(QgsLayoutItemMapGrid, "AnnotationPosition.OutsideMapFrame", "OutsideMapFrame")

    grid.setAnnotationDisplay(disp_lon, top_s)
    grid.setAnnotationDisplay(disp_lon, bot_s)
    grid.setAnnotationDisplay(disp_lat, left_s)
    grid.setAnnotationDisplay(disp_off, right_s)

    for side in (top_s, bot_s):
        grid.setAnnotationDirection(dir_horiz, side)
        grid.setAnnotationPosition(pos_out, side)
    grid.setAnnotationDirection(dir_vert, left_s)
    grid.setAnnotationPosition(pos_out, left_s)

    return grid


def _add_custom_legend(
    layout: QgsPrintLayout,
    x: float,
    y: float,
    w: float,
    h: float,
    layers: list,
    font_pt: float = 7.2,
    sym_w: float = 4.6,
    sym_h: float = 2.2,
    sym_margin_top: float = 0.35,
    column_count: int = 1,
    show_layer_titles: bool = True,
) -> QgsLayoutItemLegend:
    leg = QgsLayoutItemLegend(layout)
    leg.setAutoUpdateModel(False)
    leg.setTitle("")
    leg.setBackgroundEnabled(False)
    leg.setFrameEnabled(False)
    leg.setSymbolWidth(sym_w)
    leg.setSymbolHeight(sym_h)
    leg.rstyle(QgsLegendStyle.Symbol).setMargin(QgsLegendStyle.Right, 1.4)
    leg.setBoxSpace(0.0)
    leg.setColumnCount(column_count)
    leg.setColumnSpace(2.2)
    leg.setEqualColumnWidth(True)
    leg.setSplitLayer(column_count > 1)
    leg.setResizeToContents(True)

    st_title = _enum(QgsLegendStyle, "Style.Title", "Title")
    st_grp = _enum(QgsLegendStyle, "Style.Group", "Group")
    st_sub = _enum(QgsLegendStyle, "Style.Subgroup", "Subgroup")
    st_sym = _enum(QgsLegendStyle, "Style.SymbolLabel", "SymbolLabel")
    side_top = _enum(QgsLegendStyle, "Side.Top", "Top")
    side_bot = _enum(QgsLegendStyle, "Side.Bottom", "Bottom")

    for st_item, pt_sz, is_b in (
        (st_title, font_pt, True),
        (st_sub, font_pt, True),
        (st_sym, font_pt, False),
    ):
        tf = _make_text_format(pt_sz, "#0F172A", bold=is_b)
        try:
            leg.rstyle(st_item).setTextFormat(tf)
        except Exception:
            leg.setStyleFont(st_item, tf.font())

    try:
        for st_zero in (st_title, st_grp):
            leg.rstyle(st_zero).setMargin(side_top, 0.0)
            leg.rstyle(st_zero).setMargin(side_bot, 0.0)
        leg.rstyle(st_sub).setMargin(side_top, 0.2)
        leg.rstyle(st_sub).setMargin(side_bot, 0.8)
        leg.rstyle(st_sym).setMargin(side_top, sym_margin_top)
        leg.rstyle(st_sym).setMargin(side_bot, 0.2)
    except Exception:
        pass

    root_grp = leg.model().rootGroup()
    root_grp.clear()
    hidden_style = _enum(QgsLegendStyle, "Style.Hidden", "Hidden")
    for lyr in layers:
        if lyr is not None:
            node = root_grp.addLayer(lyr)
            if not show_layer_titles and node is not None:
                QgsLegendRenderer.setNodeLegendStyle(node, hidden_style)

    leg.updateLegend()
    leg.attemptMove(QgsLayoutPoint(x, y, MM_UNIT))
    leg.attemptResize(QgsLayoutSize(w, h, MM_UNIT))
    layout.addLayoutItem(leg)
    return leg


def _center_scalebar(
    sb: QgsLayoutItemScaleBar,
    scale: int,
    center_x: float = COL_CENTER_X,
    y: float = SCALEBAR_Y,
) -> None:
    """Center the black-and-white Single Box scalebar exactly beneath ESCALA 1:xxxx."""
    km_per_seg = float(sb.unitsPerSegment())
    n_seg_total = float(sb.numberOfSegments()) + (1.0 if sb.numberOfSegmentsLeft() > 0 else 0.0)
    bar_w_mm = (n_seg_total * km_per_seg * 1_000_000.0) / float(scale)
    left_num_half_mm = 1.4 if km_per_seg >= 10.0 else 1.0
    try:
        sb.setAlignment(
            _enum(Qgis, "ScaleBarAlignment.Left")
            if hasattr(Qgis, "ScaleBarAlignment")
            else _enum(QgsScaleBarSettings, "Alignment.AlignLeft", "AlignLeft")
        )
    except Exception:
        pass
    sb.setReferencePoint(REF_UPPER_LEFT)
    sb.update()
    item_x = center_x - (bar_w_mm / 2.0) - float(sb.boxContentSpace()) - left_num_half_mm
    sb.attemptMove(QgsLayoutPoint(item_x, y, MM_UNIT), useReferencePoint=True)


def _add_scalebar_block(
    layout: QgsPrintLayout,
    main_map: QgsLayoutItemMap,
    scale_int: int,
    units_per_seg_km: float,
    tech_html: str,
) -> None:
    """BLOCO 4 — ESCALA CENTRALIZADA E ESPECIFICACOES (Y=133.5..168.5, H=35 mm)."""
    _add_label(
        layout,
        f"ESCALA 1:{fmt_int(scale_int)}",
        COL_X,
        134.4,
        COL_W,
        4.6,
        size_pt=8.8,
        bold=True,
        color_hex="#0F172A",
        halign=ALIGN_CENTER,
        valign=ALIGN_VCENTER,
        margin_x=0.0,
    )

    sb = QgsLayoutItemScaleBar(layout)
    sb.setLinkedMap(main_map)
    sb.setStyle("Single Box")
    sb.setUnits(DIST_KM)
    sb.setUnitLabel("km")
    sb.setNumberOfSegments(2)
    sb.setNumberOfSegmentsLeft(2)
    sb.setUnitsPerSegment(units_per_seg_km)
    sb.setHeight(2.2)
    sb.setLabelBarSpace(1.0)
    sb.setBoxContentSpace(0.5)
    if hasattr(sb, "lineSymbol") and sb.lineSymbol() is not None:
        sb.lineSymbol().setWidth(0.24)
    else:
        sb.setLineWidth(0.24)
    sb_fmt = _make_text_format(7.2, "#0F172A", bold=True)
    if hasattr(sb, "setTextFormat"):
        sb.setTextFormat(sb_fmt)
    else:
        sb.setFont(sb_fmt.font())
        sb.setFontColor(QColor("#0F172A"))
    layout.addLayoutItem(sb)
    _center_scalebar(sb, scale=scale_int, center_x=COL_CENTER_X, y=139.6)

    _add_label(
        layout,
        tech_html,
        COL_X + 1.8,
        150.2,
        COL_W - 3.6,
        17.5,
        size_pt=7.2,
        html_mode=True,
    )


def _add_abnt_stamp(
    layout: QgsPrintLayout,
    recorte_txt: str,
    folha_txt: str,
    recorte_pt: float = 7.5,
) -> None:
    """BLOCO 5 — CARIMBO / SELO ABNT (Y=168.5..204.0, H=35.5 mm)."""
    _add_rect(layout, COL_X, 168.5, COL_W, 10.0, fill_hex="#F8FAFC", stroke_hex="#0F172A", stroke_mm=0.22)
    _add_line(layout, COL_X, 178.5, COL_X + COL_W, 178.5, stroke_hex="#0F172A", stroke_mm=0.22)
    _add_line(layout, COL_X, 187.5, COL_X + COL_W, 187.5, stroke_hex="#0F172A", stroke_mm=0.22)
    _add_line(layout, COL_X, 195.8, COL_X + COL_W, 195.8, stroke_hex="#0F172A", stroke_mm=0.22)
    _add_line(layout, COL_X + 51.0, 195.8, COL_X + 51.0, 204.0, stroke_hex="#0F172A", stroke_mm=0.22)

    _add_label(
        layout, "PROJETO", COL_X + 1.8, 168.9, COL_W - 3.6, 2.8,
        size_pt=5.5, bold=True, color_hex="#475569", halign=ALIGN_LEFT, valign=ALIGN_TOP, margin_x=0.3, margin_y=0.0,
    )
    _add_label(
        layout, "AUDITORIA HÍDRICA DE PIVÔS — GEOAI",
        COL_X + 1.8, 171.8, COL_W - 3.6, 6.4,
        size_pt=7.4, bold=True, color_hex="#0F172A", halign=ALIGN_LEFT, valign=ALIGN_VCENTER, margin_x=0.3, margin_y=0.0,
    )

    _add_label(
        layout, "RECORTE TERRITORIAL", COL_X + 1.8, 178.8, COL_W - 3.6, 2.5,
        size_pt=5.5, bold=True, color_hex="#475569", halign=ALIGN_LEFT, valign=ALIGN_TOP, margin_x=0.3, margin_y=0.0,
    )
    _add_label(
        layout, recorte_txt, COL_X + 1.8, 181.3, COL_W - 3.6, 6.0,
        size_pt=recorte_pt, bold=True, color_hex="#059669", halign=ALIGN_LEFT, valign=ALIGN_VCENTER,
        margin_x=0.3, margin_y=0.0, letter_spacing=0.12,
    )

    _add_label(
        layout, "AUTORIA", COL_X + 1.8, 187.9, COL_W - 3.6, 2.6,
        size_pt=5.5, bold=True, color_hex="#475569", halign=ALIGN_LEFT, valign=ALIGN_TOP, margin_x=0.3, margin_y=0.0,
    )
    _add_label(
        layout, "Maryna — Engenheira Agrônoma", COL_X + 1.8, 190.4, COL_W - 3.6, 5.0,
        size_pt=7.5, bold=True, color_hex="#0F172A", halign=ALIGN_LEFT, valign=ALIGN_VCENTER, margin_x=0.3, margin_y=0.0,
    )

    _add_label(
        layout, "DATA", COL_X + 1.8, 196.2, 48.0, 2.6,
        size_pt=5.5, bold=True, color_hex="#475569", halign=ALIGN_LEFT, valign=ALIGN_TOP, margin_x=0.3, margin_y=0.0,
    )
    _add_label(
        layout, "Dezembro / 2026", COL_X + 1.8, 198.7, 48.0, 4.9,
        size_pt=7.4, bold=True, color_hex="#0F172A", halign=ALIGN_LEFT, valign=ALIGN_VCENTER, margin_x=0.3, margin_y=0.0,
    )

    _add_label(
        layout, "FOLHA", COL_X + 52.5, 196.2, 32.0, 2.6,
        size_pt=5.5, bold=True, color_hex="#475569", halign=ALIGN_CENTER, valign=ALIGN_TOP, margin_x=0.3, margin_y=0.0,
    )
    _add_label(
        layout, folha_txt, COL_X + 52.5, 198.7, 32.0, 4.9,
        size_pt=8.4, bold=True, color_hex="#0F172A", halign=ALIGN_CENTER, valign=ALIGN_VCENTER, margin_x=0.3, margin_y=0.0,
    )


def _fit_extent_aspect(rect: QgsRectangle, map_w_mm: float = MAIN_MAP_W, map_h_mm: float = MAIN_MAP_H) -> QgsRectangle:
    aspect = map_w_mm / map_h_mm
    w = max(rect.width(), 100.0)
    h = max(rect.height(), 100.0)
    cx = rect.center().x()
    cy = rect.center().y()
    if (w / h) < aspect:
        half_h = 0.5 * h
        half_w = half_h * aspect
    else:
        half_w = 0.5 * w
        half_h = half_w / aspect
    return QgsRectangle(cx - half_w, cy - half_h, cx + half_w, cy + half_h)


def _export_png_300dpi(layout: QgsPrintLayout, out_png: Path) -> None:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    exporter = QgsLayoutExporter(layout)
    img_cfg = QgsLayoutExporter.ImageExportSettings()
    img_cfg.dpi = 300
    if hasattr(img_cfg, "appendGeoreference"):
        img_cfg.appendGeoreference = False
    if hasattr(img_cfg, "exportMetadata"):
        img_cfg.exportMetadata = False
    res = exporter.exportToImage(str(out_png), img_cfg)
    if res != EXPORT_SUCCESS:
        raise RuntimeError(f"PyQGIS PNG export failed ({res}): {out_png}")
    print(f"[PyQGIS] Prancha ABNT 300 DPI exportada -> {out_png}", flush=True)


# ---------------------------------------------------------------------------
# 5. Layer Loaders & Symbology Helpers
# ---------------------------------------------------------------------------
def _make_hollow_outline_symbol(
    color_hex: str,
    width_mm: float,
    line_style: str = "solid",
    halo_hex: str | None = None,
    halo_width_mm: float = 0.0,
    halo_alpha: int = 180,
) -> QgsFillSymbol:
    """Create 100% hollow (NoBrush) polygon outline symbol with optional dark halo underneath."""
    sym = QgsFillSymbol()
    sym.deleteSymbolLayer(0)
    if halo_hex and halo_width_mm > 0.0:
        hc = QColor(halo_hex)
        hc.setAlpha(halo_alpha)
        halo_sl = QgsSimpleLineSymbolLayer(hc, halo_width_mm)
        halo_sl.setPenStyle(Qt.SolidLine)
        sym.appendSymbolLayer(halo_sl)

    top_sl = QgsSimpleLineSymbolLayer(QColor(color_hex), width_mm)
    if line_style == "dash":
        top_sl.setPenStyle(Qt.DashLine)
    elif line_style == "dot":
        top_sl.setPenStyle(Qt.DotLine)
    else:
        top_sl.setPenStyle(Qt.SolidLine)
    sym.appendSymbolLayer(top_sl)
    return sym


def _load_gpkg(gpkg_path: Path, layer_name: str, display_name: str) -> QgsVectorLayer:
    uri = f"{gpkg_path}|layername={layer_name}"
    lyr = QgsVectorLayer(uri, display_name, "ogr")
    if not lyr.isValid():
        raise RuntimeError(f"Camada GeoPackage invalida ({display_name}): {uri}")
    return lyr


def _build_basin_outer_boundary(otto_lyr: QgsVectorLayer) -> QgsVectorLayer:
    geoms = [QgsGeometry(f.geometry()) for f in otto_lyr.getFeatures() if not f.geometry().isEmpty()]
    union_g = QgsGeometry.unaryUnion(geoms)
    mem = QgsVectorLayer(f"MultiPolygon?crs={CRS_METRIC}", "Limite Bacia 764", "memory")
    feat = QgsFeature()
    feat.setGeometry(union_g)
    mem.dataProvider().addFeatures([feat])
    mem.updateExtents()
    mem.setRenderer(QgsSingleSymbolRenderer(_make_hollow_outline_symbol("#0F172A", 0.65, line_style="solid")))
    return mem


def _build_macro_subbasins_inset_layer(otto_lyr: QgsVectorLayer, highlight_n4: set[str] | None = None) -> QgsVectorLayer:
    """Dissolve Level-6 Ottobacias by cobacia_n4 (7641..7649) for clean Inset Map rendering."""
    by_n4: dict[str, list[QgsGeometry]] = {}
    for f in otto_lyr.getFeatures():
        g = f.geometry()
        if g is None or g.isEmpty():
            continue
        c4 = str(f["cobacia_n4"] or str(f["cobacia"] or "")[:4])
        by_n4.setdefault(c4, []).append(QgsGeometry(g))

    mem = QgsVectorLayer(f"MultiPolygon?crs={CRS_METRIC}", "Macro Sub-bacias (N4)", "memory")
    dp = mem.dataProvider()
    from qgis.PyQt.QtCore import QVariant
    from qgis.core import QgsField

    dp.addAttributes([QgsField("cobacia_n4", QVariant.String)])
    mem.updateFields()
    feats = []
    for c4, glist in sorted(by_n4.items()):
        u = QgsGeometry.unaryUnion(glist)
        if not u.isMultipart():
            u.convertToMultiType()
        nf = QgsFeature(mem.fields())
        nf.setAttributes([c4])
        nf.setGeometry(u)
        feats.append(nf)
    dp.addFeatures(feats)
    mem.updateExtents()

    if highlight_n4:
        root = QgsRuleBasedRenderer.Rule(None)
        codes_sql = ", ".join(f"'{c}'" for c in sorted(highlight_n4))
        sym_hl = QgsFillSymbol.createSimple(
            {"color": "#FCA5A5", "outline_color": "#DC2626", "outline_width": "0.28", "outline_width_unit": "MM"}
        )
        sym_bg = QgsFillSymbol.createSimple(
            {"color": "#E2E8F0", "outline_color": "#64748B", "outline_width": "0.18", "outline_width_unit": "MM"}
        )
        root.appendChild(QgsRuleBasedRenderer.Rule(sym_hl, 0, 0, f"\"cobacia_n4\" IN ({codes_sql})", "Déficit (7647/7649)"))
        root.appendChild(QgsRuleBasedRenderer.Rule(sym_bg, 0, 0, f"\"cobacia_n4\" NOT IN ({codes_sql})", "Demais Sub-bacias"))
        mem.setRenderer(QgsRuleBasedRenderer(root))
    else:
        mem.setRenderer(
            QgsSingleSymbolRenderer(
                QgsFillSymbol.createSimple(
                    {"color": "#E2E8F0", "outline_color": "#64748B", "outline_width": "0.25", "outline_width_unit": "MM"}
                )
            )
        )

    pal = QgsPalLayerSettings()
    pal.fieldName = "cobacia_n4"
    pal.enabled = True
    if hasattr(pal, "centroidInside"):
        pal.centroidInside = True
    for pname in ("AroundPoint", "Horizontal", "OverPoint"):
        for enum_root in (getattr(Qgis, "LabelPlacement", None), QgsPalLayerSettings):
            if enum_root is None:
                continue
            try:
                pal.placement = _enum(enum_root, f"Placement.{pname}", pname)
                break
            except AttributeError:
                continue
        else:
            continue
        break
    if hasattr(pal, "displayAll"):
        pal.displayAll = False
    pal.setFormat(_make_text_format(4.2, "#0F172A", bold=True, buffer_mm=0.45, buffer_color_hex="#FFFFFF"))
    mem.setLabeling(QgsVectorLayerSimpleLabeling(pal))
    mem.setLabelsEnabled(True)
    return mem


def _build_inset_frame_box_layer(inputs_gpkg: Path, layer_name: str, display_name: str, color_hex: str, outline_hex: str) -> QgsVectorLayer:
    lyr = _load_gpkg(inputs_gpkg, layer_name, display_name)
    lyr.setRenderer(
        QgsSingleSymbolRenderer(
            QgsFillSymbol.createSimple(
                {"color": color_hex, "outline_color": outline_hex, "outline_width": "0.25", "outline_width_unit": "MM"}
            )
        )
    )
    lyr.setLabelsEnabled(False)
    return lyr


def _build_localizacao_insets(
    layout: QgsPrintLayout,
    main_map: QgsLayoutItemMap,
    lyr_left: list,
    ext_left: QgsRectangle,
    title_left: str,
    lyr_right: list,
    ext_right: QgsRectangle,
    title_right: str,
    bg_left_hex: str = "#F8FAFC",
    block_title: str = "LOCALIZAÇÃO",
    overview_target: str = "main",
) -> None:
    """BLOCO 1 — LOCALIZAÇÃO (Y=6.0..50.5, H=44.5 mm) replicating 04b_pyqgis_build_layouts.py."""
    _add_block_header(layout, block_title, COL_X, 6.0, COL_W, h=4.6)

    br_x = COL_X + 2.5          # 207.5 mm
    ins_y = 11.8
    ins_w = 37.0
    ins_h = 30.5                # Y = 11.8 .. 42.3 mm
    sc_x = br_x + ins_w + 7.0   # 251.5 mm

    insets_by_id: dict[str, QgsLayoutItemMap] = {}
    for mid, m_x, m_lyrs, m_ext, border_c, bg_hex in (
        ("Encarte_Esquerda", br_x, lyr_left, ext_left, "#334155", bg_left_hex),
        ("Encarte_Direita", sc_x, lyr_right, ext_right, "#064E3B", "#F8FAFC"),
    ):
        imap = QgsLayoutItemMap(layout)
        imap.setId(mid)
        imap.setAtlasDriven(False)
        imap.setFollowVisibilityPreset(False)
        imap.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))
        imap.setBackgroundEnabled(True)
        imap.setBackgroundColor(QColor(bg_hex))
        imap.setFrameEnabled(True)
        imap.setFrameStrokeWidth(QgsLayoutMeasurement(0.25, MM_UNIT))
        imap.setFrameStrokeColor(QColor(border_c))
        imap.setKeepLayerSet(True)
        imap.setLayers(m_lyrs)
        layout.addLayoutItem(imap)
        imap.attemptMove(QgsLayoutPoint(m_x, ins_y, MM_UNIT))
        imap.attemptResize(QgsLayoutSize(ins_w, ins_h, MM_UNIT))
        fitted = _fit_extent_aspect(m_ext, ins_w, ins_h)
        imap.setExtent(fitted)
        insets_by_id[mid] = imap

    if overview_target == "right_main":
        ov = QgsLayoutItemMapOverview("Articulacao_Zoom", insets_by_id["Encarte_Direita"])
        ov.setLinkedMap(main_map)
        ov.setFrameSymbol(
            QgsFillSymbol.createSimple(
                {"color": "0,0,0,0", "style": "no", "outline_color": "#DC2626", "outline_width": "0.35", "outline_width_unit": "MM"}
            )
        )
        insets_by_id["Encarte_Direita"].overviews().addOverview(ov)
    elif overview_target != "none":
        ov = QgsLayoutItemMapOverview("Articulacao_Principal", insets_by_id["Encarte_Esquerda"])
        ov.setLinkedMap(insets_by_id["Encarte_Direita"] if overview_target == "right" else main_map)
        ov.setFrameSymbol(
            QgsFillSymbol.createSimple(
                {"color": "0,0,0,0", "style": "no", "outline_color": "#DC2626", "outline_width": "0.35", "outline_width_unit": "MM"}
            )
        )
        insets_by_id["Encarte_Esquerda"].overviews().addOverview(ov)

    _add_label(
        layout, title_left, br_x, 43.4, ins_w, 5.2,
        size_pt=7.6, bold=True, color_hex="#334155", halign=ALIGN_CENTER, valign=ALIGN_VCENTER, margin_x=0.0,
    )
    _add_label(
        layout, title_right, sc_x, 43.4, ins_w, 5.2,
        size_pt=7.6, bold=True, color_hex="#064E3B", halign=ALIGN_CENTER, valign=ALIGN_VCENTER, margin_x=0.0,
    )


def _load_ibge_hydrography_layer(
    hidro_gpkg_path: Path,
    faint: bool = False,
) -> tuple[QgsVectorLayer | None, QgsVectorLayer | None]:
    """Load IBGE BC250 perennial hydrography with visual hierarchy (main rivers vs streams)."""
    if not hidro_gpkg_path.is_file():
        return None, None

    hidro = _load_gpkg(hidro_gpkg_path, "hidrografia_bho_764", "HIDROGRAFIA (IBGE BC250)")
    field_map = {fld.name().lower(): fld.name() for fld in hidro.fields()}
    name_col = field_map.get("nome") or field_map.get("nom_trecho")
    main_expr = f"\"{name_col}\" ILIKE 'Rio %'" if name_col else "$length >= 2500"

    main_rgba = "2,132,199,140" if faint else "2,132,199,217"
    main_w = "0.28" if faint else "0.38"
    sec_rgba = "125,211,252,75" if faint else "125,211,252,115"
    sec_w = "0.10" if faint else "0.12"

    root = QgsRuleBasedRenderer.Rule(None)
    sym_main = QgsLineSymbol.createSimple(
        {"color": main_rgba, "width": main_w, "width_unit": "MM", "line_style": "solid"}
    )
    sym_sec = QgsLineSymbol.createSimple(
        {"color": sec_rgba, "width": sec_w, "width_unit": "MM", "line_style": "solid"}
    )
    root.appendChild(QgsRuleBasedRenderer.Rule(sym_main, 0, 0, main_expr, "Rios Principais (IBGE BC250)"))
    sec_rule = QgsRuleBasedRenderer.Rule(sym_sec, 0, 0, "", "Drenagem Secundária")
    sec_rule.setIsElse(True)
    root.appendChild(sec_rule)
    hidro.setRenderer(QgsRuleBasedRenderer(root))
    hidro.setLabelsEnabled(False)

    leg_proxy = QgsVectorLayer(f"LineString?crs={CRS_METRIC}", "HIDROGRAFIA (IBGE BC250)", "memory")
    leg_root = QgsRuleBasedRenderer.Rule(None)
    leg_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsLineSymbol.createSimple({"color": "#0284C7", "width": "0.42", "width_unit": "MM", "line_style": "solid"}),
            0, 0, "TRUE", "Rios Principais (IBGE BC250)",
        )
    )
    leg_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsLineSymbol.createSimple({"color": "#7DD3FC", "width": "0.22", "width_unit": "MM", "line_style": "solid"}),
            0, 0, "TRUE", "Drenagem Secundária",
        )
    )
    leg_proxy.setRenderer(QgsRuleBasedRenderer(leg_root))
    return hidro, leg_proxy


def _load_or_fetch_br_ufs_layer(project: QgsProject) -> QgsVectorLayer | None:
    """Load Brazilian state boundaries (IBGE Malhas v3), caching locally for Inset 1."""
    uf_path = Path("data/raw/external/ibge_br_ufs.geojson")
    if not uf_path.is_file():
        url = "https://servicodados.ibge.gov.br/api/v3/malhas/paises/BR?formato=application/vnd.geo+json&qualidade=intermediaria&intrarregiao=UF"
        try:
            import urllib.request

            uf_path.parent.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(url, headers={"User-Agent": "matopiba-pivot-audit/1.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = resp.read()
            if data and b"FeatureCollection" in data:
                uf_path.write_bytes(data)
        except Exception as exc:
            print(f"[PyQGIS] Aviso: falha ao baixar malha UF IBGE ({exc}); usando fallback BHO.", flush=True)

    if not uf_path.is_file():
        return None

    uf_lyr = QgsVectorLayer(str(uf_path), "_br_ufs_bg", "ogr")
    if not uf_lyr.isValid():
        return None

    root = QgsRuleBasedRenderer.Rule(None)
    sym_ba = QgsFillSymbol.createSimple(
        {"color": "#CBD5E1", "outline_color": "#334155", "outline_width": "0.32", "outline_width_unit": "MM"}
    )
    sym_viz = QgsFillSymbol.createSimple(
        {"color": "#F8FAFC", "outline_color": "#94A3B8", "outline_width": "0.18", "outline_width_unit": "MM"}
    )
    root.appendChild(QgsRuleBasedRenderer.Rule(sym_ba, 0, 0, "to_string(\"codarea\") = '29'", "Bahia"))
    root.appendChild(QgsRuleBasedRenderer.Rule(sym_viz, 0, 0, "to_string(\"codarea\") <> '29'", "UFs Vizinhas"))
    uf_lyr.setRenderer(QgsRuleBasedRenderer(root))

    pal = QgsPalLayerSettings()
    pal.fieldName = (
        "CASE to_string(\"codarea\") "
        "WHEN '29' THEN 'BA' "
        "WHEN '52' THEN 'GO' "
        "WHEN '17' THEN 'TO' "
        "WHEN '22' THEN 'PI' "
        "WHEN '31' THEN 'MG' "
        "WHEN '26' THEN 'PE' "
        "ELSE '' END"
    )
    pal.isExpression = True
    pal.enabled = True
    if hasattr(pal, "centroidInside"):
        pal.centroidInside = True
    for pname in ("OverPoint", "Horizontal"):
        for enum_root in (getattr(Qgis, "LabelPlacement", None), QgsPalLayerSettings):
            if enum_root is None:
                continue
            try:
                pal.placement = _enum(enum_root, f"Placement.{pname}", pname)
                break
            except AttributeError:
                continue
    pal.setFormat(_make_text_format(5.5, "#475569", bold=True, buffer_mm=0.6, buffer_color_hex="#FFFFFF"))
    uf_lyr.setLabeling(QgsVectorLayerSimpleLabeling(pal))
    uf_lyr.setLabelsEnabled(True)
    return uf_lyr


def _style_otto_choropleth(otto_lyr: QgsVectorLayer) -> None:
    root = QgsRuleBasedRenderer.Rule(None)
    specs = [
        ("Sem conflito", "coalesce(\"demanda_sem_outorga_m3_h\", 0) <= 0", "#F1F5F9", "#CBD5E1", "0.14"),
        ("1–400 m³/h", "\"demanda_sem_outorga_m3_h\" > 0 AND \"demanda_sem_outorga_m3_h\" <= 400", "#FEF08A", "#94A3B8", "0.18"),
        ("400–1.000 m³/h", "\"demanda_sem_outorga_m3_h\" > 400 AND \"demanda_sem_outorga_m3_h\" <= 1000", "#FDBA74", "#94A3B8", "0.20"),
        ("> 1.000 (Crítico)", "\"demanda_sem_outorga_m3_h\" > 1000", "#DC2626", "#7F1D1D", "0.24"),
    ]
    for label, expr, fill_hex, out_hex, out_w in specs:
        sym = QgsFillSymbol.createSimple(
            {"color": fill_hex, "outline_color": out_hex, "outline_width": out_w, "outline_width_unit": "MM"}
        )
        root.appendChild(QgsRuleBasedRenderer.Rule(sym, 0, 0, expr, label))
    otto_lyr.setRenderer(QgsRuleBasedRenderer(root))


def _style_pivots_overview(piv_lyr: QgsVectorLayer) -> dict[str, int]:
    counts = {
        "total": 0,
        "inativos": 0,
        "REGULAR_DIRETO": 0,
        "REGULAR_ADUCAO_MESMO_CAR": 0,
        "POSSIVEL_ADUCAO_CURTA": 0,
        "POSSIVEL_ADUCAO_LONGA": 0,
        "OUTORGA_VENCIDA_PROXIMA": 0,
        "FORTE_INDICIO_SEM_OUTORGA": 0,
    }
    area_tot = 0.0
    for f in piv_lyr.getFeatures():
        counts["total"] += 1
        area_tot += float(f["area_ha"] or 0.0)
        st_op = str(f["status_operacional"] or "")
        st_aud = str(f["status_auditoria"] or "")
        if st_op not in ("ATIVO_IRRIGANDO", "ATIVO"):
            counts["inativos"] += 1
        elif st_aud in counts:
            counts[st_aud] += 1
    counts["area_tot_ha"] = int(round(area_tot))

    root = QgsRuleBasedRenderer.Rule(None)
    active_specs = [
        ("FORTE_INDICIO_SEM_OUTORGA", f"Sem outorga >5km ({counts['FORTE_INDICIO_SEM_OUTORGA']})", "#DC2626", "#991B1B"),
        ("OUTORGA_VENCIDA_PROXIMA", f"Outorga vencida ({counts['OUTORGA_VENCIDA_PROXIMA']})", "#9333EA", "#6B21A8"),
        ("POSSIVEL_ADUCAO_LONGA", f"Adução 2–5 km ({counts['POSSIVEL_ADUCAO_LONGA']})", "#D97706", "#B45309"),
        ("POSSIVEL_ADUCAO_CURTA", f"Adução 0,5–2 km ({counts['POSSIVEL_ADUCAO_CURTA']})", "#65A30D", "#4D7C0F"),
        ("REGULAR_ADUCAO_MESMO_CAR", f"Mesmo CAR ({counts['REGULAR_ADUCAO_MESMO_CAR']})", "#0D9488", "#0F766E"),
        ("REGULAR_DIRETO", f"Direto <=500m ({counts['REGULAR_DIRETO']})", "#16A34A", "#15803D"),
    ]
    for code, label, fill_hex, out_hex in active_specs:
        sym = QgsFillSymbol.createSimple(
            {"color": fill_hex, "outline_color": out_hex, "outline_width": "0.18", "outline_width_unit": "MM"}
        )
        expr = f"\"status_operacional\" IN ('ATIVO_IRRIGANDO', 'ATIVO') AND \"status_auditoria\" = '{code}'"
        root.appendChild(QgsRuleBasedRenderer.Rule(sym, 0, 0, expr, label))

    fallow_sym = QgsFillSymbol.createSimple(
        {"color": "148,163,184,120", "outline_color": "#64748B", "outline_width": "0.12", "outline_width_unit": "MM"}
    )
    root.appendChild(
        QgsRuleBasedRenderer.Rule(
            fallow_sym, 0, 0, "\"status_operacional\" NOT IN ('ATIVO_IRRIGANDO', 'ATIVO')", f"Pousio ({counts['inativos']})"
        )
    )
    piv_lyr.setRenderer(QgsRuleBasedRenderer(root))
    return counts


def _style_outorgas_overview(out_lyr: QgsVectorLayer) -> tuple[int, int]:
    n_sub = 0
    n_sup = 0
    for f in out_lyr.getFeatures():
        tc = str(f["tipo_captacao"] or "").upper()
        if tc == "SUBTERRANEA":
            n_sub += 1
        elif tc == "SUPERFICIAL":
            n_sup += 1

    root = QgsRuleBasedRenderer.Rule(None)
    sub_sym = QgsMarkerSymbol.createSimple(
        {
            "name": "triangle",
            "color": "#0284C7",
            "outline_color": "#FFFFFF",
            "outline_width": "0.22",
            "outline_width_unit": "MM",
            "size": "1.55",
            "size_unit": "MM",
        }
    )
    sup_sym = QgsMarkerSymbol.createSimple(
        {
            "name": "circle",
            "color": "#0E7490",
            "outline_color": "#FFFFFF",
            "outline_width": "0.24",
            "outline_width_unit": "MM",
            "size": "1.75",
            "size_unit": "MM",
        }
    )
    root.appendChild(
        QgsRuleBasedRenderer.Rule(sub_sym, 0, 0, "upper(\"tipo_captacao\") = 'SUBTERRANEA'", f"Subterrânea ({n_sub})")
    )
    root.appendChild(
        QgsRuleBasedRenderer.Rule(sup_sym, 0, 0, "upper(\"tipo_captacao\") = 'SUPERFICIAL'", f"Superficial ({n_sup})")
    )
    out_lyr.setRenderer(QgsRuleBasedRenderer(root))
    return n_sub, n_sup


# ---------------------------------------------------------------------------
# 6. Plate 1 — Visão Macro Bacia do Rio Corrente (BHO 764)
# ---------------------------------------------------------------------------
def build_plate1_overview(
    project: QgsProject,
    audit_gpkg: Path,
    inputs_gpkg: Path,
    hidro_gpkg: Path,
    north_svg_path: Path,
    out_png: Path,
) -> None:
    project.clear()
    project.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))

    otto = _load_gpkg(audit_gpkg, "ottobacias_balanco", "OTTOBACIAS (m³/h >5km)")
    pivots = _load_gpkg(audit_gpkg, "pivos_auditados", "PIVÔS AUDITADOS (SECA 2025)")
    outorgas = _load_gpkg(audit_gpkg, "outorgas_irrigacao", "OUTORGAS VIGENTES")
    hidro_p1, hidro_leg_p1 = _load_ibge_hydrography_layer(hidro_gpkg, faint=False)
    basin_border = _build_basin_outer_boundary(otto)

    macro_inset = _build_macro_subbasins_inset_layer(otto, highlight_n4=None)
    macro_outer_outline = _build_basin_outer_boundary(otto)
    macro_outer_outline.setRenderer(
        QgsSingleSymbolRenderer(_make_hollow_outline_symbol("#0F172A", 0.38, line_style="solid"))
    )
    uf_bg = _load_or_fetch_br_ufs_layer(project)
    bho_bg = None
    if uf_bg is None:
        bho_bg_path = Path("data/raw/external/geoft_bho_ach_otto_nivel_06.gpkg")
        if bho_bg_path.is_file():
            bho_bg = QgsVectorLayer(str(bho_bg_path), "_bho_regional_bg", "ogr")
            if bho_bg.isValid():
                bho_bg.setSubsetString("wts_cd_pfafstetterbasin LIKE '76%'")
                bho_bg.setRenderer(
                    QgsSingleSymbolRenderer(
                        QgsFillSymbol.createSimple(
                            {"color": "#E2E8F0", "outline_color": "#CBD5E1", "outline_width": "0.10", "outline_width_unit": "MM"}
                        )
                    )
                )
                bho_bg.setLabelsEnabled(False)
            else:
                bho_bg = None
    basin_inset_fill = _build_basin_outer_boundary(otto)
    basin_inset_fill.setRenderer(
        QgsSingleSymbolRenderer(
            QgsFillSymbol.createSimple(
                {"color": "#059669", "outline_color": "#064E3B", "outline_width": "0.32", "outline_width_unit": "MM"}
            )
        )
    )

    _style_otto_choropleth(otto)
    counts = _style_pivots_overview(pivots)
    n_sub, n_sup = _style_outorgas_overview(outorgas)

    for lyr in (otto, basin_border, hidro_p1, hidro_leg_p1, pivots, outorgas, macro_inset, macro_outer_outline, basin_inset_fill, uf_bg, bho_bg):
        if lyr is not None:
            project.addMapLayer(lyr, True)

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName("01_Bacia_Rio_Corrente_Overview")
    page = layout.pageCollection().page(0)
    page.setPageSize("A4", _enum(QgsLayoutItemPage, "Orientation.Landscape", "Landscape"))

    # ABNT External Border & Column Divider (Y dividers)
    _add_rect(layout, 0.0, 0.0, PAGE_W, PAGE_H, fill_hex="#FFFFFF", stroke_hex="#FFFFFF", stroke_mm=0.0)
    _add_rect(layout, 6.0, 6.0, 285.0, 198.0, fill_hex=None, stroke_hex="#000000", stroke_mm=0.45)
    _add_line(layout, COL_X, 6.0, COL_X, 204.0, stroke_hex="#000000", stroke_mm=0.38)
    for y_div in (50.5, 109.5, 133.5, 168.5):
        _add_line(layout, COL_X, y_div, COL_X + COL_W, y_div, stroke_hex="#0F172A", stroke_mm=0.28)

    # Left Map Frame
    main_map = QgsLayoutItemMap(layout)
    main_map.setId("Mapa_Principal")
    main_map.attemptMove(QgsLayoutPoint(MAIN_MAP_X, MAIN_MAP_Y, MM_UNIT))
    main_map.attemptResize(QgsLayoutSize(MAIN_MAP_W, MAIN_MAP_H, MM_UNIT))
    main_map.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))
    main_map.setKeepLayerSet(True)
    main_map.setLayers([lyr for lyr in (outorgas, pivots, hidro_p1, basin_border, otto) if lyr is not None])
    main_map.setFrameEnabled(True)
    main_map.setFrameStrokeWidth(QgsLayoutMeasurement(0.32, MM_UNIT))
    main_map.setFrameStrokeColor(QColor("#0F172A"))
    main_map.setBackgroundEnabled(True)
    main_map.setBackgroundColor(QColor("#F8FAFC"))

    ext = QgsRectangle(otto.extent())
    ext.scale(1.16)
    ext_fit = _fit_extent_aspect(ext, MAIN_MAP_W, MAIN_MAP_H)
    main_map.setExtent(ext_fit)
    layout.addLayoutItem(main_map)
    layout.setReferenceMap(main_map)

    _configure_geo_grid_horizontal(main_map, project, ext_fit, interval_deg=0.5, precision=1, draw_lines=True)
    _add_medallion_north_arrow(layout, main_map, north_svg_path)

    # BLOCO 1 — LOCALIZAÇÃO (Dual Insets: Bahia/Oeste BA + Macro Sub-bacias N4)
    if uf_bg is not None:
        ct_to_utm = QgsCoordinateTransform(QgsCoordinateReferenceSystem(CRS_GEO), QgsCoordinateReferenceSystem(CRS_METRIC), project)
        ext_west_ba = ct_to_utm.transformBoundingBox(QgsRectangle(-50.2, -19.0, -37.0, -7.8))
        bg_left = uf_bg
        title_left = "Oeste da Bahia (UF)"
    else:
        ext_west_ba = QgsRectangle(otto.extent())
        ext_west_ba.scale(3.2)
        bg_left = bho_bg
        title_left = "Contexto Regional BHO"

    ext_macro = QgsRectangle(otto.extent())
    ext_macro.scale(1.08)
    _build_localizacao_insets(
        layout=layout,
        main_map=main_map,
        lyr_left=[lyr for lyr in (basin_inset_fill, bg_left) if lyr is not None],
        ext_left=ext_west_ba,
        title_left=title_left,
        lyr_right=[macro_outer_outline, macro_inset],
        ext_right=ext_macro,
        title_right="Macro Sub-bacias (N4)",
        bg_left_hex="#DBEAFE" if uf_bg is not None else "#F8FAFC",
    )

    # BLOCO 2 — LEGENDA E CONVENÇÕES (Y=50.5..109.5, H=59.0 mm)
    _add_block_header(layout, "LEGENDA E CONVENÇÕES", COL_X, 50.5, COL_W, h=4.6)

    leg_specs = [
        ("PIVÔS AUDITADOS (SECA 2025)", [pivots], 56.8, 13.6),
        ("OUTORGAS VIGENTES", [outorgas], 77.4, 4.0),
        ("OTTOBACIAS (DEMANDA >5km)", [otto], 87.8, 7.2),
    ]
    if hidro_leg_p1 is not None:
        leg_specs.append(("HIDROGRAFIA (IBGE BC250)", [hidro_leg_p1], 101.6, 4.0))

    for sub_title, sub_lyrs, y_title, h_leg in leg_specs:
        _add_label(
            layout,
            sub_title,
            COL_X + 2.0,
            y_title,
            COL_W - 3.6,
            2.6,
            size_pt=6.7,
            bold=True,
            color_hex="#0F172A",
            halign=ALIGN_LEFT,
            valign=ALIGN_TOP,
            margin_x=0.0,
            margin_y=0.0,
        )
        _add_custom_legend(
            layout,
            x=COL_X + 2.0,
            y=y_title + 3.8,
            w=COL_W - 3.6,
            h=h_leg,
            layers=sub_lyrs,
            font_pt=6.3,
            sym_w=3.8,
            sym_h=1.8,
            sym_margin_top=0.45,
            column_count=2,
            show_layer_titles=False,
        )

    # BLOCO 3 — SÍNTESE QUANTITATIVA NATIVA (Y=109.5..133.5, H=24.0 mm)
    _add_block_header(layout, "SÍNTESE QUANTITATIVA", COL_X, 109.5, COL_W, h=4.4)
    rows_p1 = [
        ("Pivôs Auditados (Seca 2025)", f"{fmt_int(counts['total'])} ({fmt_br(counts['area_tot_ha']/1000.0, 1)}k ha)", "#0F172A"),
        ("Recuperação vs. ANA 2022", "99,0% (619/625)", "#059669"),
        ("Regulares no Mesmo CAR", f"{counts['REGULAR_ADUCAO_MESMO_CAR']} ativos", "#0D9488"),
        ("Ativos Sem Outorga (>5km)", f"{counts['FORTE_INDICIO_SEM_OUTORGA']} (12.884 m³/h)", "#DC2626"),
    ]
    _add_native_stats_table(layout, x=COL_X + 1.5, y_start=114.3, w=COL_W - 3.0, rows_spec=rows_p1, lbl_ratio=0.56, val_pt=7.7, lbl_pt=7.5, row_h=4.6)

    # BLOCO 4 — ESCALA E ESPECIFICAÇÕES (Y=133.5..168.5, H=35 mm)
    scale_val = int(round(main_map.scale() / 10_000.0) * 10_000)
    tech_html_p1 = f"""
    <div style="font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 6.9pt; line-height: 1.15; color: #1E293B;">
      <b>Projeção:</b> UTM Fuso 23S (SIRGAS 2000 / EPSG:31983)<br/>
      <b>Grade:</b> Coordenadas Geográficas (SIRGAS 2000 / EPSG:4674)<br/>
      <b>Outorgas:</b> {n_sup} Sup. + {n_sub} Sub. (355.348 m³/h) | 0 Fed. ativas<br/>
      <b>Base:</b> INEMA/BA + CNARH, Sentinel-2 (2025), SICAR, IBGE
    </div>
    """
    _add_scalebar_block(layout, main_map, scale_int=scale_val, units_per_seg_km=25.0, tech_html=tech_html_p1)

    # BLOCO 5 — CARIMBO ABNT
    _add_abnt_stamp(layout, recorte_txt="BACIA DO RIO CORRENTE (BHO 764 — BA)", folha_txt="01 / 06")

    layout.refresh()
    _center_scalebar_elem(layout, scale_val)
    _export_png_300dpi(layout, out_png)


def _center_scalebar_elem(layout: QgsPrintLayout, scale_val: int) -> None:
    for it in layout.items():
        if isinstance(it, QgsLayoutItemScaleBar):
            _center_scalebar(it, scale=scale_val, center_x=COL_CENTER_X, y=139.6)


# ---------------------------------------------------------------------------
# 7. Plate 2 — Zoom Pericial Sentinel-2 + SICAR (Ottobacia 764629)
# ---------------------------------------------------------------------------
def _apply_s2_true_color_renderer(raster_lyr: QgsRasterLayer, vmin: float = 120.0, vmax: float = 2350.0, gamma: float = 1.75) -> None:
    dp = raster_lyr.dataProvider()
    renderer = QgsMultiBandColorRenderer(dp, 1, 2, 3)
    stretch_alg = _enum(QgsContrastEnhancement, "ContrastEnhancementAlgorithm.StretchToMinimumMaximum", "StretchToMinimumMaximum")
    for setter, band_idx in (
        (renderer.setRedContrastEnhancement, 1),
        (renderer.setGreenContrastEnhancement, 2),
        (renderer.setBlueContrastEnhancement, 3),
    ):
        ce = QgsContrastEnhancement(dp.dataType(band_idx))
        ce.setContrastEnhancementAlgorithm(stretch_alg)
        ce.setMinimumValue(vmin)
        ce.setMaximumValue(vmax)
        setter(ce)
    raster_lyr.setRenderer(renderer)
    if raster_lyr.brightnessFilter() is not None:
        raster_lyr.brightnessFilter().setGamma(gamma)


def _apply_ndvi_pal_labels(piv_lyr: QgsVectorLayer, cobacia_filter: str | None = None) -> None:
    pal = QgsPalLayerSettings()
    cond = "\"status_operacional\" IN ('ATIVO_IRRIGANDO', 'ATIVO') AND \"ndvi_mean\" IS NOT NULL"
    if cobacia_filter:
        cond = f"\"cobacia\" = '{cobacia_filter}' AND {cond}"
    pal.fieldName = (
        f"CASE WHEN {cond} "
        "THEN format_number(\"ndvi_mean\", 2, 'pt') ELSE '' END"
    )
    pal.isExpression = True
    pal.enabled = True
    if hasattr(pal, "centroidInside"):
        pal.centroidInside = True
    for pname in ("OverPoint", "Horizontal"):
        for enum_root in (getattr(Qgis, "LabelPlacement", None), QgsPalLayerSettings):
            if enum_root is None:
                continue
            try:
                pal.placement = _enum(enum_root, f"Placement.{pname}", pname)
                break
            except AttributeError:
                continue

    pal.setFormat(
        _make_text_format(
            size_pt=8.5,
            color_hex="#FFFFFF",
            bold=True,
            buffer_mm=0.8,
            buffer_color_hex="#000000",
            buffer_alpha=245,
        )
    )
    piv_lyr.setLabeling(QgsVectorLayerSimpleLabeling(pal))
    piv_lyr.setLabelsEnabled(True)


def build_plate2_case_zoom(
    project: QgsProject,
    audit_gpkg: Path,
    rgb_vrt_path: Path,
    north_svg_path: Path,
    out_png: Path,
    target_cobacia: str = "764629",
    tight_buffer_m: float = 550.0,
) -> None:
    project.clear()
    project.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))

    eng = project.labelingEngineSettings()
    for flag_obj, flag_names in (
        (Qgis, ("LabelingFlag.DrawPartialLabels",)),
        (QgsLabelingEngineSettings, ("Flag.DrawPartialLabels", "DrawPartialLabels")),
    ):
        try:
            eng.setFlag(_enum(flag_obj, *flag_names), False)
            break
        except AttributeError:
            continue
    project.setLabelingEngineSettings(eng)

    s2_lyr = QgsRasterLayer(str(rgb_vrt_path), "Sentinel-2 L2A RGB (2025)")
    if not s2_lyr.isValid():
        raise RuntimeError(f"Raster VRT invalido: {rgb_vrt_path}")
    _apply_s2_true_color_renderer(s2_lyr, vmin=120.0, vmax=2350.0, gamma=1.75)

    otto = _load_gpkg(audit_gpkg, "ottobacias_balanco", "Ottobacia BHO N6")
    cars = _load_gpkg(audit_gpkg, "imoveis_car_auditados", "PERÍMETROS SICAR / CEFIR")
    pivots = _load_gpkg(audit_gpkg, "pivos_auditados", "PIVÔS AUDITADOS (CONTORNO)")

    cand_codes: set[str] = set()
    for f in pivots.getFeatures():
        if str(f["cobacia"] or "") == target_cobacia and str(f["status_auditoria"] or "") == "FORTE_INDICIO_SEM_OUTORGA":
            cc = str(f["cod_imovel_car"] or "")
            if cc and cc not in ("SEM_CADASTRO_CAR", "NA"):
                cand_codes.add(cc)

    target_car_feat = None
    best_dem = -1.0
    for f in cars.getFeatures():
        cc = str(f["cod_imovel"] or "")
        if cand_codes and cc not in cand_codes:
            continue
        dem_v = float(f["demanda_ativa_sem_outorga_m3_h"] or 0.0)
        if dem_v > best_dem:
            best_dem = dem_v
            target_car_feat = f

    if target_car_feat is None:
        raise RuntimeError(f"Nenhum imovel CAR critico encontrado na cobacia {target_cobacia}.")

    target_code = str(target_car_feat["cod_imovel"])
    target_code_masked = mask_car_code(target_code)
    car_mun = str(target_car_feat["municipio"] or "Correntina")
    car_area_ha = float(target_car_feat["num_area"] or (target_car_feat.geometry().area() / 10_000.0))
    car_n_at = int(target_car_feat["pivos_ativos"] or 0)
    car_q_out = float(target_car_feat["vazao_vigente_no_car_m3_h"] or 0.0)
    car_dem = float(target_car_feat["demanda_ativa_sem_outorga_m3_h"] or 0.0)
    car_geom = QgsGeometry(target_car_feat.geometry())

    # Tight zoom around target CAR + immediate neighboring active unpermitted pivots (+550m buffer)
    focus_rect = QgsRectangle(car_geom.boundingBox())
    search_zone = car_geom.buffer(2200.0, 8)
    for f in pivots.getFeatures():
        if str(f["status_operacional"] or "") not in ("ATIVO_IRRIGANDO", "ATIVO"):
            continue
        if str(f["status_auditoria"] or "") != "FORTE_INDICIO_SEM_OUTORGA":
            continue
        g = f.geometry()
        if g is not None and not g.isEmpty() and g.intersects(search_zone):
            focus_rect.combineExtentWith(g.boundingBox())
    focus_rect.grow(tight_buffer_m)
    view_ext = _fit_extent_aspect(focus_rect, MAIN_MAP_W, MAIN_MAP_H)

    # Count visible pivots in window
    view_geom = QgsGeometry.fromRect(view_ext)
    n_alvo_vis = 0
    n_viz_vis = 0
    n_pousio_vis = 0
    n_outros_vis = 0
    for f in pivots.getFeatures():
        g = f.geometry()
        if g is None or g.isEmpty() or not g.intersects(view_geom):
            continue
        st_op = str(f["status_operacional"] or "")
        st_aud = str(f["status_auditoria"] or "")
        cc = str(f["cod_imovel_car"] or "")
        if st_op not in ("ATIVO_IRRIGANDO", "ATIVO"):
            n_pousio_vis += 1
        elif st_aud == "FORTE_INDICIO_SEM_OUTORGA":
            if cc == target_code:
                n_alvo_vis += 1
            else:
                n_viz_vis += 1
        else:
            n_outros_vis += 1

    # Symbology: Ottobacia dotted, CARs NoBrush, Pivots NoBrush + native PAL NDVI labels
    otto.setRenderer(QgsSingleSymbolRenderer(_make_hollow_outline_symbol("#E2E8F0", 0.35, line_style="dot")))

    esc_code = target_code.replace("'", "''")
    car_root = QgsRuleBasedRenderer.Rule(None)
    car_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            _make_hollow_outline_symbol("#FACC15", 0.72, "dash", "#0F172A", 1.25, 195),
            0, 0, f"\"cod_imovel\" = '{esc_code}'", "CAR Alvo (LGPD)",
        )
    )
    car_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            _make_hollow_outline_symbol("#FFFFFF", 0.30, "dot"),
            0, 0, f"\"cod_imovel\" <> '{esc_code}'", "CARs Vizinhos",
        )
    )
    cars.setRenderer(QgsRuleBasedRenderer(car_root))

    piv_root = QgsRuleBasedRenderer.Rule(None)
    piv_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            _make_hollow_outline_symbol("#EF4444", 0.68, "solid", "#0F172A", 1.10, 175),
            0, 0,
            f"\"status_operacional\" IN ('ATIVO_IRRIGANDO', 'ATIVO') AND \"status_auditoria\" = 'FORTE_INDICIO_SEM_OUTORGA' AND \"cod_imovel_car\" = '{esc_code}'",
            f"Sem Outorga — Alvo ({n_alvo_vis})",
        )
    )
    if n_viz_vis > 0:
        piv_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                _make_hollow_outline_symbol("#FB7185", 0.50, "dash", "#0F172A", 0.85, 145),
                0, 0,
                f"\"status_operacional\" IN ('ATIVO_IRRIGANDO', 'ATIVO') AND \"status_auditoria\" = 'FORTE_INDICIO_SEM_OUTORGA' AND \"cod_imovel_car\" <> '{esc_code}'",
                f"Sem Outorga — Vizinhas ({n_viz_vis})",
            )
        )
    if n_outros_vis > 0:
        piv_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                _make_hollow_outline_symbol("#0D9488", 0.55, "solid"),
                0, 0,
                "\"status_operacional\" IN ('ATIVO_IRRIGANDO', 'ATIVO') AND \"status_auditoria\" <> 'FORTE_INDICIO_SEM_OUTORGA'",
                f"Ativos Regulares ({n_outros_vis})",
            )
        )
    if n_pousio_vis > 0:
        piv_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                _make_hollow_outline_symbol("#E2E8F0", 0.36, "dot"),
                0, 0,
                "\"status_operacional\" NOT IN ('ATIVO_IRRIGANDO', 'ATIVO')",
                f"Pousio ({n_pousio_vis})",
            )
        )
    pivots.setRenderer(QgsRuleBasedRenderer(piv_root))
    _apply_ndvi_pal_labels(pivots)

    # Inset layers for BLOCO 1 — LOCALIZAÇÃO (Bacia 764 + Ottobacia 764629)
    otto_inset = _load_gpkg(audit_gpkg, "ottobacias_balanco", "_inset_otto")
    o_root = QgsRuleBasedRenderer.Rule(None)
    o_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsFillSymbol.createSimple({"color": "#DC2626", "outline_color": "#7F1D1D", "outline_width": "0.28", "outline_width_unit": "MM"}),
            0, 0, f"\"cobacia\" = '{target_cobacia}'", f"Ottobacia {target_cobacia}",
        )
    )
    o_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsFillSymbol.createSimple({"color": "#E2E8F0", "outline_color": "#CBD5E1", "outline_width": "0.10", "outline_width_unit": "MM"}),
            0, 0, f"\"cobacia\" <> '{target_cobacia}'", "Bacia 764",
        )
    )
    otto_inset.setRenderer(QgsRuleBasedRenderer(o_root))

    otto_focus_inset = _load_gpkg(audit_gpkg, "ottobacias_balanco", "_inset_764629")
    otto_focus_inset.setSubsetString(f"\"cobacia\" = '{target_cobacia}'")
    otto_focus_inset.setRenderer(
        QgsSingleSymbolRenderer(
            QgsFillSymbol.createSimple({"color": "#F1F5F9", "outline_color": "#0F172A", "outline_width": "0.28", "outline_width_unit": "MM"})
        )
    )

    car_focus_inset = _load_gpkg(audit_gpkg, "imoveis_car_auditados", "_inset_car")
    car_focus_inset.setSubsetString(f"\"cod_imovel\" = '{esc_code}'")
    car_focus_inset.setRenderer(
        QgsSingleSymbolRenderer(
            QgsFillSymbol.createSimple({"color": "#FACC15", "outline_color": "#DC2626", "outline_width": "0.28", "outline_width_unit": "MM"})
        )
    )

    # Legend proxy layers (visible medium-gray #64748B/#475569 on white paper!)
    otto_leg = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", "Ottobacia BHO N6", "memory")
    otto_leg.setRenderer(QgsSingleSymbolRenderer(_make_hollow_outline_symbol("#475569", 0.45, line_style="dot")))

    cars_leg = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", "PERÍMETROS SICAR / CEFIR", "memory")
    car_leg_root = QgsRuleBasedRenderer.Rule(None)
    car_leg_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#CA8A04", 0.68, "dash"), 0, 0, "TRUE", "CAR Alvo (LGPD)"))
    car_leg_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#64748B", 0.40, "dot"), 0, 0, "TRUE", "CARs Vizinhos"))
    cars_leg.setRenderer(QgsRuleBasedRenderer(car_leg_root))

    piv_leg = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", "PIVÔS AUDITADOS (CONTORNO)", "memory")
    piv_leg_root = QgsRuleBasedRenderer.Rule(None)
    piv_leg_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#EF4444", 0.65, "solid"), 0, 0, "TRUE", f"Sem Outorga — Alvo ({n_alvo_vis})"))
    if n_viz_vis > 0:
        piv_leg_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#FB7185", 0.50, "dash"), 0, 0, "TRUE", f"Sem Outorga — Vizinhas ({n_viz_vis})"))
    if n_outros_vis > 0:
        piv_leg_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#0D9488", 0.55, "solid"), 0, 0, "TRUE", f"Ativos Regulares ({n_outros_vis})"))
    if n_pousio_vis > 0:
        piv_leg_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#64748B", 0.42, "dot"), 0, 0, "TRUE", f"Pousio ({n_pousio_vis})"))
    piv_leg.setRenderer(QgsRuleBasedRenderer(piv_leg_root))

    for lyr in (s2_lyr, otto, cars, pivots, otto_inset, otto_focus_inset, car_focus_inset, otto_leg, cars_leg, piv_leg):
        project.addMapLayer(lyr, True)

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName("02_Case_Audit_764629_SICAR")
    page = layout.pageCollection().page(0)
    page.setPageSize("A4", _enum(QgsLayoutItemPage, "Orientation.Landscape", "Landscape"))

    # ABNT Frame & Dividers
    _add_rect(layout, 0.0, 0.0, PAGE_W, PAGE_H, fill_hex="#FFFFFF", stroke_hex="#FFFFFF", stroke_mm=0.0)
    _add_rect(layout, 6.0, 6.0, 285.0, 198.0, fill_hex=None, stroke_hex="#000000", stroke_mm=0.45)
    _add_line(layout, COL_X, 6.0, COL_X, 204.0, stroke_hex="#000000", stroke_mm=0.38)
    for y_div in (50.5, 107.0, 133.5, 168.5):
        _add_line(layout, COL_X, y_div, COL_X + COL_W, y_div, stroke_hex="#0F172A", stroke_mm=0.28)

    main_map = QgsLayoutItemMap(layout)
    main_map.setId("Mapa_Principal")
    main_map.attemptMove(QgsLayoutPoint(MAIN_MAP_X, MAIN_MAP_Y, MM_UNIT))
    main_map.attemptResize(QgsLayoutSize(MAIN_MAP_W, MAIN_MAP_H, MM_UNIT))
    main_map.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))
    main_map.setKeepLayerSet(True)
    main_map.setLayers([pivots, cars, otto, s2_lyr])
    main_map.setFrameEnabled(True)
    main_map.setFrameStrokeWidth(QgsLayoutMeasurement(0.32, MM_UNIT))
    main_map.setFrameStrokeColor(QColor("#0F172A"))
    main_map.setBackgroundEnabled(True)
    main_map.setBackgroundColor(QColor("#0F172A"))
    main_map.setExtent(view_ext)
    layout.addLayoutItem(main_map)
    layout.setReferenceMap(main_map)

    ct = QgsCoordinateTransform(QgsCoordinateReferenceSystem(CRS_METRIC), QgsCoordinateReferenceSystem(CRS_GEO), project)
    geo_ext = ct.transformBoundingBox(view_ext)
    raw_step = max(geo_ext.width(), geo_ext.height()) / 3.5
    step_deg = 0.02 if raw_step <= 0.025 else (0.03 if raw_step <= 0.045 else 0.05)

    _configure_geo_grid_horizontal(main_map, project, view_ext, interval_deg=step_deg, precision=2, draw_lines=False)
    _add_medallion_north_arrow(layout, main_map, north_svg_path)

    # BLOCO 1 — LOCALIZAÇÃO (Bacia 764 + Ottobacia 764629)
    ext_b764 = QgsRectangle(otto_inset.extent())
    ext_b764.scale(1.08)
    ext_764629 = QgsRectangle(otto_focus_inset.extent())
    ext_764629.scale(1.18)
    _build_localizacao_insets(
        layout=layout,
        main_map=main_map,
        lyr_left=[otto_inset],
        ext_left=ext_b764,
        title_left="Bacia Rio Corrente",
        lyr_right=[car_focus_inset, otto_focus_inset],
        ext_right=ext_764629,
        title_right=f"Ottobacia {target_cobacia}",
    )

    # BLOCO 2 — LEGENDA E CONVENÇÕES (Y=50.5..107.0)
    _add_block_header(layout, "LEGENDA E CONVENÇÕES", COL_X, 50.5, COL_W, h=4.6)
    _add_custom_legend(
        layout,
        x=COL_X + 2.2,
        y=55.8,
        w=COL_W - 4.0,
        h=22.0,
        layers=[piv_leg],
        font_pt=7.0,
        sym_w=4.6,
        sym_h=2.1,
        sym_margin_top=0.80,
        column_count=1,
    )
    _add_custom_legend(
        layout,
        x=COL_X + 2.2,
        y=80.0,
        w=COL_W - 4.0,
        h=24.0,
        layers=[cars_leg, otto_leg],
        font_pt=7.0,
        sym_w=4.6,
        sym_h=2.1,
        sym_margin_top=0.80,
        column_count=1,
    )

    # BLOCO 3 — FICHA PERICIAL SICAR (Y=107.0..133.5)
    _add_block_header(layout, "FICHA PERICIAL SICAR / CEFIR", COL_X, 107.0, COL_W, h=4.6)
    rows_p2 = [
        ("Matrícula CAR", target_code_masked, "#0F172A"),
        ("Área / Pivôs Ativos", f"{fmt_br(car_area_ha, 1)} ha | {car_n_at} ativos", "#DC2626"),
        ("Outorgas no CAR", f"{fmt_br(car_q_out, 1)} m³/h", "#DC2626"),
        ("Demanda (NDVI-Kc)", f"{fmt_br(car_dem, 1)} m³/h", "#0F172A"),
    ]
    _add_native_stats_table(layout, x=COL_X + 1.5, y_start=112.4, w=COL_W - 3.0, rows_spec=rows_p2, lbl_ratio=0.40, val_pt=7.3)

    # BLOCO 4 — ESCALA E ESPECIFICAÇÕES (Y=133.5..168.5)
    scale_val = int(round(main_map.scale() / 1000.0) * 1000)
    tech_html_p2 = """
    <div style="font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 6.7pt; line-height: 1.15; color: #1E293B;">
      <b>Rótulos internos:</b> NDVI médio físico (B08/B04) nos ativos<br/>
      <b>Projeção:</b> UTM Fuso 23S (SIRGAS 2000 / EPSG:31983)<br/>
      <b>Grade:</b> Geográfica (SIRGAS 2000 / EPSG:4674)<br/>
      <b>Diagnóstico:</b> Forte indício sem outorga vinculada ao CAR
    </div>
    """
    _add_scalebar_block(layout, main_map, scale_int=scale_val, units_per_seg_km=1.0, tech_html=tech_html_p2)

    # BLOCO 5 — CARIMBO ABNT
    _add_abnt_stamp(layout, recorte_txt=f"OTTOBACIA {target_cobacia} — {car_mun.upper()} / BA", folha_txt="02 / 06")

    layout.refresh()
    _center_scalebar_elem(layout, scale_val)
    _export_png_300dpi(layout, out_png)


# ---------------------------------------------------------------------------
# 8. Plate 3 — Expansão Pós-ANA (2022–2025) & Conversão de Cerrado (ESG)
# ---------------------------------------------------------------------------
def build_plate3_expansion_esg(
    project: QgsProject,
    audit_gpkg: Path,
    hidro_gpkg: Path,
    rgb_vrt_path: Path,
    north_svg_path: Path,
    out_png: Path,
) -> None:
    project.clear()
    project.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))

    otto = _load_gpkg(audit_gpkg, "ottobacias_balanco", "Ottobacias BHO N6")
    otto.setRenderer(
        QgsSingleSymbolRenderer(
            QgsFillSymbol.createSimple(
                {"color": "#F8FAFC", "outline_color": "#E2E8F0", "outline_width": "0.12", "outline_width_unit": "MM"}
            )
        )
    )
    basin_border = _build_basin_outer_boundary(otto)
    hidro_p3, hidro_leg_p3 = _load_ibge_hydrography_layer(hidro_gpkg, faint=True)

    pivots = _load_gpkg(audit_gpkg, "pivos_auditados", "DINÂMICA DE EXPANSÃO (2022–2025)")
    n_ana = 0
    n_exp_cons = 0
    n_conv = 0
    conv_pts: list[tuple[float, float, float]] = []
    for f in pivots.getFeatures():
        is_new = int(f["novo_pos_ana"] or 0) == 1
        is_conv = int(f["conversao_nativa_pos2021"] or 0) == 1
        if is_conv:
            n_conv += 1
            g = f.geometry()
            if g is not None and not g.isEmpty():
                c = g.centroid().asPoint()
                conv_pts.append((float(c.x()), float(c.y()), float(f["area_ha"] or 0.0)))
        elif is_new:
            n_exp_cons += 1
        else:
            n_ana += 1

    # Main map pivot symbology (ESG magenta on top, Amber consolidated expansion, muted slate ANA 2022)
    piv_root = QgsRuleBasedRenderer.Rule(None)
    sym_conv = QgsFillSymbol.createSimple(
        {"color": "#E11D48", "outline_color": "#881337", "outline_width": "0.30", "outline_width_unit": "MM"}
    )
    sym_exp = QgsFillSymbol.createSimple(
        {"color": "#F59E0B", "outline_color": "#B45309", "outline_width": "0.15", "outline_width_unit": "MM"}
    )
    sym_ana = QgsFillSymbol.createSimple(
        {"color": "100,116,139,153", "outline_color": "100,116,139,180", "outline_width": "0.08", "outline_width_unit": "MM"}
    )
    piv_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            sym_conv, 0, 0, "coalesce(\"conversao_nativa_pos2021\", 0) = 1", f"Conversão nativa pós-2021 ({n_conv})"
        )
    )
    piv_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            sym_exp,
            0,
            0,
            "coalesce(\"novo_pos_ana\", 0) = 1 AND coalesce(\"conversao_nativa_pos2021\", 0) = 0",
            f"Expansão lavoura consolidada ({n_exp_cons})",
        )
    )
    piv_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            sym_ana, 0, 0, "coalesce(\"novo_pos_ana\", 0) = 0", f"Base consolidada ANA 2022 ({n_ana})"
        )
    )
    pivots.setRenderer(QgsRuleBasedRenderer(piv_root))

    # Locate densest 3.5 km hotspot of post-2021 native conversion pivots for Inset 2 (~6x6 km)
    hotspot_cx, hotspot_cy = 500000.0, 8450000.0
    if conv_pts:
        best_score = (-1, -1.0)
        best_cluster = conv_pts[:1]
        r2 = 3500.0 * 3500.0
        for cx, cy, _ in conv_pts:
            nbrs = [p for p in conv_pts if (p[0] - cx) ** 2 + (p[1] - cy) ** 2 <= r2]
            score = (len(nbrs), sum(p[2] for p in nbrs))
            if score > best_score:
                best_score = score
                best_cluster = nbrs
        hotspot_cx = sum(p[0] for p in best_cluster) / len(best_cluster)
        hotspot_cy = sum(p[1] for p in best_cluster) / len(best_cluster)
    hotspot_rect = QgsRectangle(hotspot_cx - 3000.0, hotspot_cy - 3000.0, hotspot_cx + 3000.0, hotspot_cy + 3000.0)

    # Inset layers: Left (Basin + magenta conversion dots/polygons) & Right (Sentinel-2 RGB + hollow contours)
    basin_inset_bg = _build_basin_outer_boundary(otto)
    basin_inset_bg.setRenderer(
        QgsSingleSymbolRenderer(
            QgsFillSymbol.createSimple(
                {"color": "#E2E8F0", "outline_color": "#334155", "outline_width": "0.28", "outline_width_unit": "MM"}
            )
        )
    )
    piv_conv_inset = _load_gpkg(audit_gpkg, "pivos_auditados", "_inset_conv_p3")
    piv_conv_inset.setSubsetString("coalesce(\"conversao_nativa_pos2021\", 0) = 1")
    piv_conv_inset.setRenderer(
        QgsSingleSymbolRenderer(
            QgsFillSymbol.createSimple(
                {"color": "#E11D48", "outline_color": "#881337", "outline_width": "0.18", "outline_width_unit": "MM"}
            )
        )
    )

    s2_lyr = QgsRasterLayer(str(rgb_vrt_path), "_s2_esg_zoom")
    if not s2_lyr.isValid():
        raise RuntimeError(f"Raster VRT invalido: {rgb_vrt_path}")
    _apply_s2_true_color_renderer(s2_lyr, vmin=120.0, vmax=2350.0, gamma=1.75)

    piv_zoom = _load_gpkg(audit_gpkg, "pivos_auditados", "_zoom_conv_outline")
    z_root = QgsRuleBasedRenderer.Rule(None)
    z_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            _make_hollow_outline_symbol("#E11D48", 0.65, "solid", "#0F172A", 1.05, 185),
            0, 0, "coalesce(\"conversao_nativa_pos2021\", 0) = 1", "Conversão Pós-2021",
        )
    )
    z_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            _make_hollow_outline_symbol("#F59E0B", 0.48, "solid", "#0F172A", 0.80, 150),
            0, 0, "coalesce(\"novo_pos_ana\", 0) = 1 AND coalesce(\"conversao_nativa_pos2021\", 0) = 0", "Expansão Lavoura",
        )
    )
    z_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            _make_hollow_outline_symbol("#CBD5E1", 0.28, "dot"),
            0, 0, "coalesce(\"novo_pos_ana\", 0) = 0", "Base ANA 2022",
        )
    )
    piv_zoom.setRenderer(QgsRuleBasedRenderer(z_root))

    # Legend proxy layers (crisp opaque swatches on white paper)
    piv_leg_p3 = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", "DINÂMICA DE EXPANSÃO (2022–2025)", "memory")
    pl_root = QgsRuleBasedRenderer.Rule(None)
    pl_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsFillSymbol.createSimple({"color": "#E11D48", "outline_color": "#881337", "outline_width": "0.28", "outline_width_unit": "MM"}),
            0, 0, "TRUE", f"Conversão nativa pós-2021 ({n_conv})",
        )
    )
    pl_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsFillSymbol.createSimple({"color": "#F59E0B", "outline_color": "#B45309", "outline_width": "0.18", "outline_width_unit": "MM"}),
            0, 0, "TRUE", f"Expansão lavoura consolidada ({n_exp_cons})",
        )
    )
    pl_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsFillSymbol.createSimple({"color": "#64748B", "outline_color": "#475569", "outline_width": "0.14", "outline_width_unit": "MM"}),
            0, 0, "TRUE", f"Base consolidada ANA 2022 ({n_ana})",
        )
    )
    piv_leg_p3.setRenderer(QgsRuleBasedRenderer(pl_root))

    basin_leg_p3 = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", "Limite da Bacia (BHO 764)", "memory")
    basin_leg_p3.setRenderer(QgsSingleSymbolRenderer(_make_hollow_outline_symbol("#0F172A", 0.50, "solid")))

    for lyr in (
        otto,
        basin_border,
        hidro_p3,
        hidro_leg_p3,
        pivots,
        basin_inset_bg,
        piv_conv_inset,
        s2_lyr,
        piv_zoom,
        piv_leg_p3,
        basin_leg_p3,
    ):
        if lyr is not None:
            project.addMapLayer(lyr, True)

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName("03_Expansion_And_Land_Conversion")
    page = layout.pageCollection().page(0)
    page.setPageSize("A4", _enum(QgsLayoutItemPage, "Orientation.Landscape", "Landscape"))

    # ABNT External Border & Column Divider
    _add_rect(layout, 0.0, 0.0, PAGE_W, PAGE_H, fill_hex="#FFFFFF", stroke_hex="#FFFFFF", stroke_mm=0.0)
    _add_rect(layout, 6.0, 6.0, 285.0, 198.0, fill_hex=None, stroke_hex="#000000", stroke_mm=0.45)
    _add_line(layout, COL_X, 6.0, COL_X, 204.0, stroke_hex="#000000", stroke_mm=0.38)
    for y_div in (50.5, 107.0, 133.5, 168.5):
        _add_line(layout, COL_X, y_div, COL_X + COL_W, y_div, stroke_hex="#0F172A", stroke_mm=0.28)

    # Left Map Frame (same extent & scale as Plate 1)
    main_map = QgsLayoutItemMap(layout)
    main_map.setId("Mapa_Principal")
    main_map.attemptMove(QgsLayoutPoint(MAIN_MAP_X, MAIN_MAP_Y, MM_UNIT))
    main_map.attemptResize(QgsLayoutSize(MAIN_MAP_W, MAIN_MAP_H, MM_UNIT))
    main_map.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))
    main_map.setKeepLayerSet(True)
    main_map.setLayers([lyr for lyr in (pivots, hidro_p3, basin_border, otto) if lyr is not None])
    main_map.setFrameEnabled(True)
    main_map.setFrameStrokeWidth(QgsLayoutMeasurement(0.32, MM_UNIT))
    main_map.setFrameStrokeColor(QColor("#0F172A"))
    main_map.setBackgroundEnabled(True)
    main_map.setBackgroundColor(QColor("#F8FAFC"))

    ext = QgsRectangle(otto.extent())
    ext.scale(1.16)
    ext_fit = _fit_extent_aspect(ext, MAIN_MAP_W, MAIN_MAP_H)
    main_map.setExtent(ext_fit)
    layout.addLayoutItem(main_map)
    layout.setReferenceMap(main_map)

    _configure_geo_grid_horizontal(main_map, project, ext_fit, interval_deg=0.5, precision=1, draw_lines=True)
    _add_medallion_north_arrow(layout, main_map, north_svg_path)

    # BLOCO 1 — LOCALIZAÇÃO / EVIDÊNCIA ESG (Dual Insets)
    ext_b764 = QgsRectangle(otto.extent())
    ext_b764.scale(1.08)
    _build_localizacao_insets(
        layout=layout,
        main_map=main_map,
        lyr_left=[piv_conv_inset, basin_inset_bg],
        ext_left=ext_b764,
        title_left="Foco de Conversão na Bacia",
        lyr_right=[piv_zoom, s2_lyr],
        ext_right=hotspot_rect,
        title_right="Zoom S2 — Supressão Pós-2021",
        block_title="LOCALIZAÇÃO / EVIDÊNCIA ESG",
        overview_target="right",
    )

    # BLOCO 2 — LEGENDA E CONVENÇÕES (Y=50.5..107.0)
    _add_block_header(layout, "LEGENDA E CONVENÇÕES", COL_X, 50.5, COL_W, h=4.6)

    p3_leg_specs = [
        ("DINÂMICA DE EXPANSÃO (2022–2025)", [piv_leg_p3], 57.6, 17.5),
    ]
    if hidro_leg_p3 is not None:
        p3_leg_specs.append(("HIDROGRAFIA & LIMITE DA BACIA", [hidro_leg_p3, basin_leg_p3], 80.5, 22.0))
    else:
        p3_leg_specs.append(("LIMITE DA BACIA", [basin_leg_p3], 80.5, 10.0))

    for sub_title, sub_lyrs, y_title, h_leg in p3_leg_specs:
        _add_label(
            layout,
            sub_title,
            COL_X + 2.2,
            y_title,
            COL_W - 4.0,
            2.8,
            size_pt=7.0,
            bold=True,
            color_hex="#0F172A",
            halign=ALIGN_LEFT,
            valign=ALIGN_TOP,
            margin_x=0.0,
            margin_y=0.0,
        )
        _add_custom_legend(
            layout,
            x=COL_X + 2.2,
            y=y_title + 4.2,
            w=COL_W - 4.0,
            h=h_leg,
            layers=sub_lyrs,
            font_pt=7.0,
            sym_w=4.6,
            sym_h=2.1,
            sym_margin_top=0.80,
            column_count=1,
            show_layer_titles=False,
        )

    # BLOCO 3 — SÍNTESE QUANTITATIVA DE EXPANSÃO (Y=107.0..133.5)
    _add_block_header(layout, "SÍNTESE DE EXPANSÃO (2022–2025)", COL_X, 107.0, COL_W, h=4.6)
    rows_p3 = [
        ("Área ANA (22) → YOLO (25)", "77,6k → 125,7k ha (+62,1%)", "#0F172A"),
        ("Pivôs Históricos (ANA 2022)", f"{fmt_int(n_ana)} equipamentos", "#475569"),
        ("Novos em Lavoura Consolidada", f"{fmt_int(n_exp_cons)} equipamentos", "#D97706"),
        ("Conversão Nativa (Pós-2021)", f"{fmt_int(n_conv)} equip. (ESG)", "#E11D48"),
    ]
    _add_native_stats_table(
        layout, x=COL_X + 1.5, y_start=112.4, w=COL_W - 3.0, rows_spec=rows_p3, lbl_ratio=0.52, val_pt=7.2, lbl_pt=7.0, row_h=5.0
    )

    # BLOCO 4 — ESCALA E ESPECIFICAÇÕES (Y=133.5..168.5)
    scale_val = int(round(main_map.scale() / 10_000.0) * 10_000)
    tech_html_p3 = """
    <div style="font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 6.8pt; line-height: 1.16; color: #1E293B;">
      <b>Projeção:</b> UTM Fuso 23S (SIRGAS 2000 / EPSG:31983)<br/>
      <b>Grade:</b> Coordenadas Geográficas (SIRGAS 2000 / EPSG:4674)<br/>
      <b>Referência ESG:</b> MapBiomas 10m (Col. 4) + PRODES Cerrado (INPE)<br/>
      <b>Sensores/Base:</b> Sentinel-2 (2025), ANA (2022), IBGE BC250
    </div>
    """
    _add_scalebar_block(layout, main_map, scale_int=scale_val, units_per_seg_km=25.0, tech_html=tech_html_p3)

    # BLOCO 5 — CARIMBO ABNT
    _add_abnt_stamp(
        layout,
        recorte_txt="EXPANSÃO IRRIGADA & CONVERSÃO DE SOLO (2022–2025)",
        folha_txt="03 / 06",
        recorte_pt=6.7,
    )

    layout.refresh()
    _center_scalebar_elem(layout, scale_val)
    _export_png_300dpi(layout, out_png)


# ---------------------------------------------------------------------------
# 9. Plate 4 — Zoom Pericial Desmatamento / Conversão Pós-2021 (Ottobacia 764417)
# ---------------------------------------------------------------------------
def build_plate4_deforestation_zoom(
    project: QgsProject,
    audit_gpkg: Path,
    rgb_vrt_path: Path,
    mapbiomas_tif_path: Path,
    north_svg_path: Path,
    out_png: Path,
    target_cobacia: str = "764417",
    buffer_m: float = 750.0,
) -> None:
    project.clear()
    project.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))

    eng = project.labelingEngineSettings()
    for flag_obj, flag_names in (
        (Qgis, ("LabelingFlag.DrawPartialLabels",)),
        (QgsLabelingEngineSettings, ("Flag.DrawPartialLabels", "DrawPartialLabels")),
    ):
        try:
            eng.setFlag(_enum(flag_obj, *flag_names), False)
            break
        except AttributeError:
            continue
    project.setLabelingEngineSettings(eng)

    s2_lyr = QgsRasterLayer(str(rgb_vrt_path), "Sentinel-2 L2A RGB (2025)")
    if not s2_lyr.isValid():
        raise RuntimeError(f"Raster VRT invalido: {rgb_vrt_path}")
    _apply_s2_true_color_renderer(s2_lyr, vmin=120.0, vmax=2350.0, gamma=1.75)

    otto = _load_gpkg(audit_gpkg, "ottobacias_balanco", "Ottobacia BHO N6")
    cars = _load_gpkg(audit_gpkg, "imoveis_car_auditados", "PERÍMETROS SICAR / CEFIR")
    pivots = _load_gpkg(audit_gpkg, "pivos_auditados", "PIVÔS AUDITADOS (CONTORNO)")

    otto_geom = None
    for f in otto.getFeatures():
        if str(f["cobacia"] or "") == target_cobacia:
            otto_geom = QgsGeometry(f.geometry())
            break
    if otto_geom is None or otto_geom.isEmpty():
        raise RuntimeError(f"Ottobacia {target_cobacia} nao encontrada em ottobacias_balanco.")

    focus_rect = QgsRectangle()
    focus_rect.setMinimal()
    for f in pivots.getFeatures():
        if str(f["cobacia"] or "") != target_cobacia:
            continue
        g = f.geometry()
        if g is not None and not g.isEmpty():
            focus_rect.combineExtentWith(g.boundingBox())
    if focus_rect.isEmpty():
        focus_rect = QgsRectangle(otto_geom.boundingBox())
    focus_rect.grow(buffer_m)
    view_ext = _fit_extent_aspect(focus_rect, MAIN_MAP_W, MAIN_MAP_H)
    view_ext = QgsRectangle(view_ext.xMinimum() - 550.0, view_ext.yMinimum(), view_ext.xMaximum() - 550.0, view_ext.yMaximum())
    view_geom = QgsGeometry.fromRect(view_ext)

    # Dynamic counts in visible extent + stats specifically inside target_cobacia
    n_conv_vis = 0
    n_exp_vis = 0
    n_ana_vis = 0
    n_conv_sub = 0
    area_conv_sub = 0.0
    dem_conv_sub = 0.0
    conv_car_codes: set[str] = set()

    for f in pivots.getFeatures():
        g = f.geometry()
        if g is None or g.isEmpty():
            continue
        is_conv = int(f["conversao_nativa_pos2021"] or 0) == 1
        is_new = int(f["novo_pos_ana"] or 0) == 1
        cob = str(f["cobacia"] or "")
        if cob == target_cobacia and is_conv:
            n_conv_sub += 1
            area_conv_sub += float(f["area_ha"] or 0.0)
            dem_conv_sub += float(f["demanda_estimada_m3_h"] or 0.0)
            cc = str(f["cod_imovel_car"] or "")
            if cc and cc not in ("SEM_CADASTRO_CAR", "NA"):
                conv_car_codes.add(cc)

        if g.intersects(view_geom):
            if is_conv:
                n_conv_vis += 1
            elif is_new:
                n_exp_vis += 1
            else:
                n_ana_vis += 1

    # Symbology: Ottobacia dotted, CARs highlighted on conversion parcels, Pivots hollow + NDVI labels
    otto.setRenderer(QgsSingleSymbolRenderer(_make_hollow_outline_symbol("#E2E8F0", 0.35, line_style="dot")))

    car_root = QgsRuleBasedRenderer.Rule(None)
    if conv_car_codes:
        codes_sql = ", ".join("'" + c.replace("'", "''") + "'" for c in sorted(conv_car_codes))
        car_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                _make_hollow_outline_symbol("#FACC15", 0.72, "dash", "#0F172A", 1.25, 195),
                0, 0, f"\"cod_imovel\" IN ({codes_sql})", "CAR c/ Conversão (LGPD)",
            )
        )
        car_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                _make_hollow_outline_symbol("#FFFFFF", 0.28, "dot"),
                0, 0, f"\"cod_imovel\" NOT IN ({codes_sql})", "CARs Vizinhos",
            )
        )
    else:
        car_root.appendChild(
            QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#FFFFFF", 0.28, "dot"), 0, 0, "TRUE", "CARs Vizinhos")
        )
    cars.setRenderer(QgsRuleBasedRenderer(car_root))

    piv_root = QgsRuleBasedRenderer.Rule(None)
    if n_conv_vis > 0:
        piv_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                _make_hollow_outline_symbol("#E11D48", 0.72, "solid", "#0F172A", 1.15, 185),
                0, 0, "coalesce(\"conversao_nativa_pos2021\", 0) = 1", f"Conversão Pós-2021 ({n_conv_vis})",
            )
        )
    if n_exp_vis > 0:
        piv_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                _make_hollow_outline_symbol("#F59E0B", 0.52, "dash", "#0F172A", 0.85, 150),
                0, 0,
                "coalesce(\"conversao_nativa_pos2021\", 0) = 0 AND coalesce(\"novo_pos_ana\", 0) = 1",
                f"Expansão Lavoura ({n_exp_vis})",
            )
        )
    if n_ana_vis > 0:
        piv_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                _make_hollow_outline_symbol("#E2E8F0", 0.34, "dot"),
                0, 0, "coalesce(\"novo_pos_ana\", 0) = 0", f"Base ANA 2022 ({n_ana_vis})",
            )
        )
    pivots.setRenderer(QgsRuleBasedRenderer(piv_root))
    _apply_ndvi_pal_labels(pivots)

    # Inset 1: 764417 position in Basin 764
    otto_inset = _load_gpkg(audit_gpkg, "ottobacias_balanco", "_inset_otto_p4")
    o_root = QgsRuleBasedRenderer.Rule(None)
    o_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsFillSymbol.createSimple({"color": "#E11D48", "outline_color": "#881337", "outline_width": "0.28", "outline_width_unit": "MM"}),
            0, 0, f"\"cobacia\" = '{target_cobacia}'", f"Ottobacia {target_cobacia}",
        )
    )
    o_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsFillSymbol.createSimple({"color": "#E2E8F0", "outline_color": "#CBD5E1", "outline_width": "0.10", "outline_width_unit": "MM"}),
            0, 0, f"\"cobacia\" <> '{target_cobacia}'", "Bacia 764",
        )
    )
    otto_inset.setRenderer(QgsRuleBasedRenderer(o_root))

    # Inset 2: ANTES (2021) — MapBiomas 10m (Col. 4) + magenta conversion outlines
    mb_lyr = None
    if mapbiomas_tif_path.is_file():
        mb_lyr = QgsRasterLayer(str(mapbiomas_tif_path), "MapBiomas 10m (2021)")
        if mb_lyr.isValid():
            mb_classes = [
                QgsPalettedRasterRenderer.Class(3, QColor("#1f8d49"), "Formação Florestal"),
                QgsPalettedRasterRenderer.Class(4, QColor("#7dc975"), "Formação Savânica"),
                QgsPalettedRasterRenderer.Class(11, QColor("#519799"), "Campo Alagado / Vereda"),
                QgsPalettedRasterRenderer.Class(12, QColor("#d6bc74"), "Formação Campestre"),
                QgsPalettedRasterRenderer.Class(15, QColor("#edde8e"), "Pastagem"),
                QgsPalettedRasterRenderer.Class(18, QColor("#c27ba0"), "Agricultura"),
                QgsPalettedRasterRenderer.Class(19, QColor("#c27ba0"), "Lavoura Temporária"),
                QgsPalettedRasterRenderer.Class(20, QColor("#c27ba0"), "Cana"),
                QgsPalettedRasterRenderer.Class(21, QColor("#ffefc3"), "Mosaico de Usos"),
                QgsPalettedRasterRenderer.Class(24, QColor("#d4271e"), "Área Urbana"),
                QgsPalettedRasterRenderer.Class(25, QColor("#db4d4f"), "Outras Áreas não Veg."),
                QgsPalettedRasterRenderer.Class(33, QColor("#2532e4"), "Rio / Lago"),
                QgsPalettedRasterRenderer.Class(39, QColor("#c27ba0"), "Soja"),
                QgsPalettedRasterRenderer.Class(40, QColor("#c27ba0"), "Arroz"),
                QgsPalettedRasterRenderer.Class(41, QColor("#c27ba0"), "Outras Lavouras Temp."),
                QgsPalettedRasterRenderer.Class(46, QColor("#c27ba0"), "Café"),
                QgsPalettedRasterRenderer.Class(47, QColor("#c27ba0"), "Citrus"),
                QgsPalettedRasterRenderer.Class(48, QColor("#c27ba0"), "Outras Lavouras Perenes"),
                QgsPalettedRasterRenderer.Class(62, QColor("#c27ba0"), "Algodão"),
            ]
            mb_lyr.setRenderer(QgsPalettedRasterRenderer(mb_lyr.dataProvider(), 1, mb_classes))
        else:
            mb_lyr = None

    piv_conv_wc = _load_gpkg(audit_gpkg, "pivos_auditados", "_p4_conv_wc")
    piv_conv_wc.setSubsetString("coalesce(\"conversao_nativa_pos2021\", 0) = 1")
    piv_conv_wc.setRenderer(QgsSingleSymbolRenderer(_make_hollow_outline_symbol("#E11D48", 0.55, "solid")))

    # Legend proxy layers (visible on white paper)
    piv_leg = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", "PIVÔS (CONTORNO)", "memory")
    pl_root = QgsRuleBasedRenderer.Rule(None)
    if n_conv_vis > 0:
        pl_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#E11D48", 0.68, "solid"), 0, 0, "TRUE", f"Conversão Pós-2021 ({n_conv_vis})"))
    if n_exp_vis > 0:
        pl_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#D97706", 0.52, "dash"), 0, 0, "TRUE", f"Expansão Lavoura ({n_exp_vis})"))
    if n_ana_vis > 0:
        pl_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#64748B", 0.38, "dot"), 0, 0, "TRUE", f"Base ANA 2022 ({n_ana_vis})"))
    piv_leg.setRenderer(QgsRuleBasedRenderer(pl_root))

    cars_leg = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", "SICAR / OTTOBACIA", "memory")
    cl_root = QgsRuleBasedRenderer.Rule(None)
    cl_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#CA8A04", 0.65, "dash"), 0, 0, "TRUE", "CAR c/ Conversão (LGPD)"))
    cl_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#64748B", 0.38, "dot"), 0, 0, "TRUE", "CARs Vizinhos / Ottobacia"))
    cars_leg.setRenderer(QgsRuleBasedRenderer(cl_root))

    mb_leg = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", "MAPBIOMAS 10m 2021", "memory")
    ml_root = QgsRuleBasedRenderer.Rule(None)
    for mb_hex, mb_lbl in (
        ("#1f8d49", "Florestal (3)"),
        ("#7dc975", "Savânica (4)"),
        ("#d6bc74", "Campestre (12)"),
        ("#edde8e", "Pastagem (15)"),
        ("#c27ba0", "Lavoura (18–41)"),
        ("#ffefc3", "Mosaico (21)"),
    ):
        ml_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                QgsFillSymbol.createSimple({"color": mb_hex, "outline_color": "#64748B", "outline_width": "0.14", "outline_width_unit": "MM"}),
                0, 0, "TRUE", mb_lbl,
            )
        )
    mb_leg.setRenderer(QgsRuleBasedRenderer(ml_root))

    for lyr in (s2_lyr, otto, cars, pivots, otto_inset, mb_lyr, piv_conv_wc, piv_leg, cars_leg, mb_leg):
        if lyr is not None:
            project.addMapLayer(lyr, True)

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName("04_Zoom_Desmatamento_764417")
    page = layout.pageCollection().page(0)
    page.setPageSize("A4", _enum(QgsLayoutItemPage, "Orientation.Landscape", "Landscape"))

    # ABNT Frame & Dividers
    _add_rect(layout, 0.0, 0.0, PAGE_W, PAGE_H, fill_hex="#FFFFFF", stroke_hex="#FFFFFF", stroke_mm=0.0)
    _add_rect(layout, 6.0, 6.0, 285.0, 198.0, fill_hex=None, stroke_hex="#000000", stroke_mm=0.45)
    _add_line(layout, COL_X, 6.0, COL_X, 204.0, stroke_hex="#000000", stroke_mm=0.38)
    for y_div in (50.5, 107.0, 133.5, 168.5):
        _add_line(layout, COL_X, y_div, COL_X + COL_W, y_div, stroke_hex="#0F172A", stroke_mm=0.28)

    main_map = QgsLayoutItemMap(layout)
    main_map.setId("Mapa_Principal")
    main_map.attemptMove(QgsLayoutPoint(MAIN_MAP_X, MAIN_MAP_Y, MM_UNIT))
    main_map.attemptResize(QgsLayoutSize(MAIN_MAP_W, MAIN_MAP_H, MM_UNIT))
    main_map.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))
    main_map.setKeepLayerSet(True)
    main_map.setLayers([pivots, cars, otto, s2_lyr])
    main_map.setFrameEnabled(True)
    main_map.setFrameStrokeWidth(QgsLayoutMeasurement(0.32, MM_UNIT))
    main_map.setFrameStrokeColor(QColor("#0F172A"))
    main_map.setBackgroundEnabled(True)
    main_map.setBackgroundColor(QColor("#0F172A"))
    main_map.setExtent(view_ext)
    layout.addLayoutItem(main_map)
    layout.setReferenceMap(main_map)

    ct = QgsCoordinateTransform(QgsCoordinateReferenceSystem(CRS_METRIC), QgsCoordinateReferenceSystem(CRS_GEO), project)
    geo_ext = ct.transformBoundingBox(view_ext)
    raw_step = max(geo_ext.width(), geo_ext.height()) / 3.5
    step_deg = 0.02 if raw_step <= 0.025 else (0.03 if raw_step <= 0.045 else 0.05)

    _configure_geo_grid_horizontal(main_map, project, view_ext, interval_deg=step_deg, precision=2, draw_lines=False)
    _add_medallion_north_arrow(layout, main_map, north_svg_path)

    # BLOCO 1 — LOCALIZAÇÃO / ANTES (2021)
    ext_b764 = QgsRectangle(otto_inset.extent())
    ext_b764.scale(1.08)
    right_lyrs = [piv_conv_wc, mb_lyr] if mb_lyr is not None else [piv_conv_wc, s2_lyr]
    _build_localizacao_insets(
        layout=layout,
        main_map=main_map,
        lyr_left=[otto_inset],
        ext_left=ext_b764,
        title_left=f"Ottobacia {target_cobacia} (BHO)",
        lyr_right=right_lyrs,
        ext_right=view_ext,
        title_right="ANTES — MapBiomas 10m (2021)",
        block_title="LOCALIZAÇÃO / ANTES (2021)",
        overview_target="main",
    )

    # BLOCO 2 — LEGENDA E CONVENÇÕES (Y=50.5..107.0)
    _add_block_header(layout, "LEGENDA E CONVENÇÕES", COL_X, 50.5, COL_W, h=4.6)
    p4_leg_specs = [
        ("PIVÔS AUDITADOS (CONTORNO)", [piv_leg], 56.8, 14.0, 1),
        ("PERÍMETROS SICAR / BHO", [cars_leg], 74.8, 10.5, 1),
        ("MAPBIOMAS 10m 2021 (ENCARTE)", [mb_leg], 89.2, 14.0, 2),
    ]
    for sub_title, sub_lyrs, y_title, h_leg, cols in p4_leg_specs:
        _add_label(
            layout, sub_title, COL_X + 2.0, y_title, COL_W - 3.6, 2.6,
            size_pt=6.7, bold=True, color_hex="#0F172A", halign=ALIGN_LEFT, valign=ALIGN_TOP, margin_x=0.0, margin_y=0.0,
        )
        _add_custom_legend(
            layout, x=COL_X + 2.0, y=y_title + 3.8, w=COL_W - 3.6, h=h_leg,
            layers=sub_lyrs, font_pt=6.4 if cols == 2 else 6.8, sym_w=4.0, sym_h=1.9,
            sym_margin_top=0.55, column_count=cols, show_layer_titles=False,
        )

    # BLOCO 3 — SÍNTESE PERICIAL (Y=107.0..133.5)
    _add_block_header(layout, f"SÍNTESE PERICIAL — {target_cobacia}", COL_X, 107.0, COL_W, h=4.6)
    masked_list = [mask_car_code(c) for c in sorted(conv_car_codes)]
    if len(masked_list) == 1:
        cars_val_txt = masked_list[0]
    elif len(masked_list) > 1:
        cars_val_txt = f"{masked_list[0]} (+{len(masked_list) - 1})"
    else:
        cars_val_txt = "Sem CAR vinculado"

    rows_p4 = [
        ("Área Convertida (Pós-2021)", f"{fmt_br(area_conv_sub, 1)} ha ({n_conv_sub} pivôs)", "#E11D48"),
        ("Demanda Adicional (NDVI)", f"{fmt_br(dem_conv_sub, 1)} m³/h", "#0F172A"),
        ("Matrículas CAR (LGPD)", cars_val_txt, "#CA8A04"),
        ("Referência Basal (Antes)", "MapBiomas 10m + PRODES", "#1f8d49"),
    ]
    _add_native_stats_table(
        layout, x=COL_X + 1.5, y_start=112.4, w=COL_W - 3.0, rows_spec=rows_p4, lbl_ratio=0.48, val_pt=7.1, lbl_pt=7.0, row_h=5.0
    )

    # BLOCO 4 — ESCALA E ESPECIFICAÇÕES (Y=133.5..168.5)
    scale_val = int(round(main_map.scale() / 1000.0) * 1000)
    seg_km = 1.0 if scale_val < 85_000 else 2.0
    tech_html_p4 = """
    <div style="font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 6.7pt; line-height: 1.15; color: #1E293B;">
      <b>Rótulos internos:</b> NDVI médio físico (B08/B04) nos ativos<br/>
      <b>Projeção:</b> UTM Fuso 23S (SIRGAS 2000 / EPSG:31983)<br/>
      <b>Grade:</b> Geográfica (SIRGAS 2000 / EPSG:4674)<br/>
      <b>Evidência ESG:</b> MapBiomas 10m (Col. 4) + PRODES Cerrado (INPE)
    </div>
    """
    _add_scalebar_block(layout, main_map, scale_int=scale_val, units_per_seg_km=seg_km, tech_html=tech_html_p4)

    # BLOCO 5 — CARIMBO ABNT
    _add_abnt_stamp(
        layout,
        recorte_txt=f"OTTOBACIA {target_cobacia} — CORRENTINA / BA (ESG)",
        folha_txt="04 / 06",
        recorte_pt=7.1,
    )

    layout.refresh()
    _center_scalebar_elem(layout, scale_val)
    _export_png_300dpi(layout, out_png)


# ---------------------------------------------------------------------------
# 10. Plate 5 — Zoom Pericial Conflito Hídrico (Ottobacia 764952)
# ---------------------------------------------------------------------------
def build_plate5_water_conflict_zoom(
    project: QgsProject,
    audit_gpkg: Path,
    hidro_gpkg: Path,
    rgb_vrt_path: Path,
    north_svg_path: Path,
    out_png: Path,
    target_cobacia: str = "764952",
    buffer_m: float = 800.0,
) -> None:
    project.clear()
    project.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))

    eng = project.labelingEngineSettings()
    for flag_obj, flag_names in (
        (Qgis, ("LabelingFlag.DrawPartialLabels",)),
        (QgsLabelingEngineSettings, ("Flag.DrawPartialLabels", "DrawPartialLabels")),
    ):
        try:
            eng.setFlag(_enum(flag_obj, *flag_names), False)
            break
        except AttributeError:
            continue
    project.setLabelingEngineSettings(eng)

    s2_lyr = QgsRasterLayer(str(rgb_vrt_path), "Sentinel-2 L2A RGB (2025)")
    if not s2_lyr.isValid():
        raise RuntimeError(f"Raster VRT invalido: {rgb_vrt_path}")
    _apply_s2_true_color_renderer(s2_lyr, vmin=120.0, vmax=2350.0, gamma=1.75)

    otto = _load_gpkg(audit_gpkg, "ottobacias_balanco", "Ottobacia BHO N6")
    cars = _load_gpkg(audit_gpkg, "imoveis_car_auditados", "PERÍMETROS SICAR / CEFIR")
    pivots = _load_gpkg(audit_gpkg, "pivos_auditados", "PIVÔS AUDITADOS (CONTORNO)")
    outorgas = _load_gpkg(audit_gpkg, "outorgas_irrigacao", "OUTORGAS VIGENTES")

    hidro_p5 = None
    if hidro_gpkg.is_file():
        hidro_p5 = _load_gpkg(hidro_gpkg, "hidrografia_bho_764", "Hidrografia IBGE BC250")
        hidro_p5.setRenderer(
            QgsSingleSymbolRenderer(
                QgsLineSymbol.createSimple({"color": "#06B6D4", "width": "0.42", "width_unit": "MM", "line_style": "solid"})
            )
        )
        hidro_p5.setLabelsEnabled(False)

    otto_geom = None
    otto_feat = None
    for f in otto.getFeatures():
        if str(f["cobacia"] or "") == target_cobacia:
            otto_feat = f
            otto_geom = QgsGeometry(f.geometry())
            break
    if otto_geom is None or otto_geom.isEmpty():
        raise RuntimeError(f"Ottobacia {target_cobacia} nao encontrada em ottobacias_balanco.")

    # Keep neighbor pivots visible with discrete outline; restrict counts/balance to target_cobacia
    out_field_map = {fld.name().lower(): fld.name() for fld in outorgas.fields()}
    flow_col = out_field_map.get("vazao_m3_h") or out_field_map.get("flow_m3_h") or out_field_map.get("vazao_outorgada_m3_h")

    out_sub = QgsVectorLayer(f"Point?crs={CRS_METRIC}", "OUTORGAS VIGENTES", "memory")
    out_dp = out_sub.dataProvider()
    out_dp.addAttributes(outorgas.fields().toList())
    out_sub.updateFields()

    out_feats_sub: list[QgsFeature] = []
    n_out_sub = 0
    q_out_sub = 0.0
    n_sub_vis = 0
    n_sup_vis = 0

    focus_rect = QgsRectangle()
    focus_rect.setMinimal()
    for f in pivots.getFeatures():
        if str(f["cobacia"] or "") != target_cobacia:
            continue
        g = f.geometry()
        if g is not None and not g.isEmpty():
            focus_rect.combineExtentWith(g.boundingBox())

    for f in outorgas.getFeatures():
        g = f.geometry()
        if g is None or g.isEmpty() or not g.intersects(otto_geom):
            continue
        nf = QgsFeature(out_sub.fields())
        nf.setAttributes(f.attributes())
        pt_g = QgsGeometry.fromPointXY(g.asMultiPoint()[0]) if g.isMultipart() else QgsGeometry(g)
        nf.setGeometry(pt_g)
        out_feats_sub.append(nf)
        focus_rect.combineExtentWith(pt_g.boundingBox())
        n_out_sub += 1
        if flow_col:
            q_out_sub += float(f[flow_col] or 0.0)
        tc = str(f["tipo_captacao"] or "").upper()
        if tc == "SUBTERRANEA":
            n_sub_vis += 1
        elif tc == "SUPERFICIAL":
            n_sup_vis += 1

    if out_feats_sub:
        out_dp.addFeatures(out_feats_sub)
        out_sub.updateExtents()

    if focus_rect.isEmpty():
        focus_rect = QgsRectangle(otto_geom.boundingBox())
    focus_rect.grow(buffer_m)
    view_ext = _fit_extent_aspect(focus_rect, MAIN_MAP_W, MAIN_MAP_H)

    # Dynamic counts strictly on target_cobacia (matching BALANÇO HÍDRICO table 1:1)
    audit_classes = [
        ("FORTE_INDICIO_SEM_OUTORGA", "Sem Outorga >5km", "#DC2626", 0.70),
        ("OUTORGA_VENCIDA_PROXIMA", "Outorga Vencida", "#9333EA", 0.65),
        ("POSSIVEL_ADUCAO_LONGA", "Adução 2–5 km", "#EA580C", 0.62),
        ("POSSIVEL_ADUCAO_CURTA", "Adução 0,5–2 km", "#FACC15", 0.58),
        ("REGULAR_ADUCAO_MESMO_CAR", "Mesmo CAR", "#0D9488", 0.58),
        ("REGULAR_DIRETO", "Direto <=500m", "#16A34A", 0.58),
    ]
    vis_counts: dict[str, int] = {c[0]: 0 for c in audit_classes}
    n_pousio_vis = 0
    n_at_sub = 0
    n_pousio_sub = 0
    dem_at_sub = 0.0

    for f in pivots.getFeatures():
        if str(f["cobacia"] or "") != target_cobacia:
            continue
        g = f.geometry()
        if g is None or g.isEmpty():
            continue
        st_op = str(f["status_operacional"] or "")
        st_aud = str(f["status_auditoria"] or "")
        is_pousio = st_op == "INATIVO_POUSIO" or st_op not in ("ATIVO_IRRIGANDO", "ATIVO")
        if is_pousio:
            n_pousio_sub += 1
            n_pousio_vis += 1
        else:
            n_at_sub += 1
            dem_at_sub += float(f["demanda_estimada_m3_h"] or 0.0)
            if st_aud in vis_counts:
                vis_counts[st_aud] += 1

    if otto_feat is not None and q_out_sub <= 0.0:
        try:
            q_out_sub = float(otto_feat["vazao_outorgada_m3_h"] or 0.0)
        except Exception:
            pass
    bal_sub = q_out_sub - dem_at_sub
    overload_str = f"{fmt_br(dem_at_sub / q_out_sub, 2)}x" if q_out_sub > 0 else "s/ outorga"

    # Symbology: highlight target Ottobacia 764952 perimeter in yellow/dark dashed
    otto_root = QgsRuleBasedRenderer.Rule(None)
    otto_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            _make_hollow_outline_symbol("#FACC15", 0.72, "dash", "#0F172A", 1.25, 195),
            0, 0, f"\"cobacia\" = '{target_cobacia}'", f"Ottobacia {target_cobacia} (Alvo)",
        )
    )
    otto_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            _make_hollow_outline_symbol("#E2E8F0", 0.30, "dot"),
            0, 0, f"\"cobacia\" <> '{target_cobacia}'", "Demais Ottobacias",
        )
    )
    otto.setRenderer(QgsRuleBasedRenderer(otto_root))
    cars.setRenderer(
        QgsSingleSymbolRenderer(_make_hollow_outline_symbol("255,255,255,150", 0.26, line_style="dot"))
    )

    piv_root = QgsRuleBasedRenderer.Rule(None)
    # Discrete outline for neighboring ottobacia pivots (outside 764952 balance)
    piv_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            _make_hollow_outline_symbol("#CBD5E1", 0.30, "dot"),
            0, 0, f"COALESCE(\"cobacia\", '') <> '{target_cobacia}'",
            "Ottobacia vizinha (fora do balanço)",
        )
    )
    # Mandatory rule: INATIVO_POUSIO always gray dashed, never red/orange
    if n_pousio_vis > 0:
        piv_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                _make_hollow_outline_symbol("#94A3B8", 0.42, "dash"),
                0, 0,
                f"\"cobacia\" = '{target_cobacia}' AND (\"status_operacional\" = 'INATIVO_POUSIO' OR \"status_operacional\" NOT IN ('ATIVO_IRRIGANDO', 'ATIVO'))",
                f"Inativo / Pousio ({n_pousio_vis})",
            )
        )
    for code, label, hex_c, lw in audit_classes:
        if vis_counts[code] > 0:
            piv_root.appendChild(
                QgsRuleBasedRenderer.Rule(
                    _make_hollow_outline_symbol(hex_c, lw, "solid", "#0F172A", lw + 0.42, 175),
                    0, 0,
                    f"\"cobacia\" = '{target_cobacia}' AND \"status_operacional\" IN ('ATIVO_IRRIGANDO', 'ATIVO') AND \"status_auditoria\" = '{code}'",
                    f"{label} ({vis_counts[code]})",
                )
            )
    pivots.setRenderer(QgsRuleBasedRenderer(piv_root))
    _apply_ndvi_pal_labels(pivots, cobacia_filter=target_cobacia)

    # Outorgas symbology + flow rate PAL labels (strictly on out_sub)
    out_root = QgsRuleBasedRenderer.Rule(None)
    sub_sym = QgsMarkerSymbol.createSimple(
        {"name": "triangle", "color": "#2563EB", "outline_color": "#FFFFFF", "outline_width": "0.30", "outline_width_unit": "MM", "size": "2.6", "size_unit": "MM"}
    )
    sup_sym = QgsMarkerSymbol.createSimple(
        {"name": "circle", "color": "#0891B2", "outline_color": "#FFFFFF", "outline_width": "0.30", "outline_width_unit": "MM", "size": "2.8", "size_unit": "MM"}
    )
    out_root.appendChild(QgsRuleBasedRenderer.Rule(sub_sym, 0, 0, "upper(\"tipo_captacao\") = 'SUBTERRANEA'", f"Subterrânea ({n_sub_vis})"))
    out_root.appendChild(QgsRuleBasedRenderer.Rule(sup_sym, 0, 0, "upper(\"tipo_captacao\") = 'SUPERFICIAL'", f"Superficial ({n_sup_vis})"))
    out_sub.setRenderer(QgsRuleBasedRenderer(out_root))

    if flow_col:
        pal_out = QgsPalLayerSettings()
        pal_out.fieldName = f"CASE WHEN \"{flow_col}\" IS NOT NULL AND \"{flow_col}\" > 0 THEN format_number(\"{flow_col}\", 0, 'pt') || ' m³/h' ELSE '' END"
        pal_out.isExpression = True
        pal_out.enabled = True
        pal_out.dist = 1.6
        pal_out.setFormat(_make_text_format(6.8, "#FFFFFF", bold=True, buffer_mm=0.75, buffer_color_hex="#0F172A", buffer_alpha=240))
        out_sub.setLabeling(QgsVectorLayerSimpleLabeling(pal_out))
        out_sub.setLabelsEnabled(True)

    # Insets: (1) 764952 in Basin 764, (2) Full 764952 polygon + explicit zoom rectangle layer
    otto_inset = _load_gpkg(audit_gpkg, "ottobacias_balanco", "_inset_otto_p5")
    o_root = QgsRuleBasedRenderer.Rule(None)
    o_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsFillSymbol.createSimple({"color": "#DC2626", "outline_color": "#7F1D1D", "outline_width": "0.28", "outline_width_unit": "MM"}),
            0, 0, f"\"cobacia\" = '{target_cobacia}'", f"Ottobacia {target_cobacia}",
        )
    )
    o_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsFillSymbol.createSimple({"color": "#E2E8F0", "outline_color": "#CBD5E1", "outline_width": "0.10", "outline_width_unit": "MM"}),
            0, 0, f"\"cobacia\" <> '{target_cobacia}'", "Bacia 764",
        )
    )
    otto_inset.setRenderer(QgsRuleBasedRenderer(o_root))

    otto_focus_inset = _load_gpkg(audit_gpkg, "ottobacias_balanco", "_inset_764952")
    otto_focus_inset.setSubsetString(f"\"cobacia\" = '{target_cobacia}'")
    otto_focus_inset.setRenderer(
        QgsSingleSymbolRenderer(
            QgsFillSymbol.createSimple({"color": "#F1F5F9", "outline_color": "#0F172A", "outline_width": "0.28", "outline_width_unit": "MM"})
        )
    )

    zoom_box_inset = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", "_inset_zoom_box_p5", "memory")
    zf = QgsFeature()
    zf.setGeometry(QgsGeometry.fromRect(view_ext))
    zoom_box_inset.dataProvider().addFeatures([zf])
    zoom_box_inset.updateExtents()
    zoom_box_inset.setRenderer(
        QgsSingleSymbolRenderer(_make_hollow_outline_symbol("#DC2626", 0.42, "solid", "#FACC15", 0.85, 225))
    )

    # Legend proxy layers (visible on white paper, omitting 0-count classes)
    piv_leg = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", "PIVÔS AUDITADOS", "memory")
    pl_root = QgsRuleBasedRenderer.Rule(None)
    for code, label, hex_c, lw in audit_classes:
        if vis_counts[code] > 0:
            pl_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol(hex_c, lw, "solid"), 0, 0, "TRUE", f"{label} ({vis_counts[code]})"))
    if n_pousio_vis > 0:
        pl_root.appendChild(QgsRuleBasedRenderer.Rule(_make_hollow_outline_symbol("#64748B", 0.42, "dash"), 0, 0, "TRUE", f"Inativo / Pousio ({n_pousio_vis})"))
    pl_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            _make_hollow_outline_symbol("#CBD5E1", 0.30, "dot"),
            0, 0, "TRUE", "Bacia vizinha (fora)",
        )
    )
    piv_leg.setRenderer(QgsRuleBasedRenderer(pl_root))

    out_leg = QgsVectorLayer(f"Point?crs={CRS_METRIC}", "OUTORGAS VIGENTES", "memory")
    ol_root = QgsRuleBasedRenderer.Rule(None)
    if n_sub_vis > 0:
        ol_root.appendChild(QgsRuleBasedRenderer.Rule(sub_sym.clone(), 0, 0, "TRUE", f"Subterrânea ({n_sub_vis})"))
    if n_sup_vis > 0:
        ol_root.appendChild(QgsRuleBasedRenderer.Rule(sup_sym.clone(), 0, 0, "TRUE", f"Superficial ({n_sup_vis})"))
    out_leg.setRenderer(QgsRuleBasedRenderer(ol_root))

    otto_alvo_leg = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", f"Ottobacia {target_cobacia} (Alvo)", "memory")
    otto_alvo_leg.setRenderer(
        QgsSingleSymbolRenderer(_make_hollow_outline_symbol("#CA8A04", 0.68, "dash"))
    )

    hidro_leg = QgsVectorLayer(f"LineString?crs={CRS_METRIC}", "Hidrografia IBGE BC250", "memory")
    hidro_leg.setRenderer(
        QgsSingleSymbolRenderer(QgsLineSymbol.createSimple({"color": "#06B6D4", "width": "0.45", "width_unit": "MM", "line_style": "solid"}))
    )

    for lyr in (
        s2_lyr,
        otto,
        hidro_p5,
        cars,
        pivots,
        out_sub,
        otto_inset,
        otto_focus_inset,
        zoom_box_inset,
        piv_leg,
        out_leg,
        otto_alvo_leg,
        hidro_leg,
    ):
        if lyr is not None:
            project.addMapLayer(lyr, True)

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName("05_Zoom_Conflito_764952")
    page = layout.pageCollection().page(0)
    page.setPageSize("A4", _enum(QgsLayoutItemPage, "Orientation.Landscape", "Landscape"))

    # ABNT Frame & Dividers
    _add_rect(layout, 0.0, 0.0, PAGE_W, PAGE_H, fill_hex="#FFFFFF", stroke_hex="#FFFFFF", stroke_mm=0.0)
    _add_rect(layout, 6.0, 6.0, 285.0, 198.0, fill_hex=None, stroke_hex="#000000", stroke_mm=0.45)
    _add_line(layout, COL_X, 6.0, COL_X, 204.0, stroke_hex="#000000", stroke_mm=0.38)
    for y_div in (50.5, 107.0, 133.5, 168.5):
        _add_line(layout, COL_X, y_div, COL_X + COL_W, y_div, stroke_hex="#0F172A", stroke_mm=0.28)

    main_map = QgsLayoutItemMap(layout)
    main_map.setId("Mapa_Principal")
    main_map.attemptMove(QgsLayoutPoint(MAIN_MAP_X, MAIN_MAP_Y, MM_UNIT))
    main_map.attemptResize(QgsLayoutSize(MAIN_MAP_W, MAIN_MAP_H, MM_UNIT))
    main_map.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))
    main_map.setKeepLayerSet(True)
    main_map.setLayers([lyr for lyr in (out_sub, pivots, cars, hidro_p5, otto, s2_lyr) if lyr is not None])
    main_map.setFrameEnabled(True)
    main_map.setFrameStrokeWidth(QgsLayoutMeasurement(0.32, MM_UNIT))
    main_map.setFrameStrokeColor(QColor("#0F172A"))
    main_map.setBackgroundEnabled(True)
    main_map.setBackgroundColor(QColor("#0F172A"))
    main_map.setExtent(view_ext)
    layout.addLayoutItem(main_map)
    layout.setReferenceMap(main_map)

    ct = QgsCoordinateTransform(QgsCoordinateReferenceSystem(CRS_METRIC), QgsCoordinateReferenceSystem(CRS_GEO), project)
    geo_ext = ct.transformBoundingBox(view_ext)
    raw_step = max(geo_ext.width(), geo_ext.height()) / 3.5
    step_deg = 0.02 if raw_step <= 0.025 else (0.03 if raw_step <= 0.045 else 0.05)

    _configure_geo_grid_horizontal(main_map, project, view_ext, interval_deg=step_deg, precision=2, draw_lines=False)
    _add_medallion_north_arrow(layout, main_map, north_svg_path)

    # BLOCO 1 — LOCALIZAÇÃO (Bacia 764 + Ottobacia 764952 c/ retângulo de zoom explícito)
    ext_b764 = QgsRectangle(otto_inset.extent())
    ext_b764.scale(1.08)
    ext_764952 = QgsRectangle(otto_focus_inset.extent())
    ext_764952.combineExtentWith(view_ext)
    ext_764952.scale(1.18)
    _build_localizacao_insets(
        layout=layout,
        main_map=main_map,
        lyr_left=[otto_inset],
        ext_left=ext_b764,
        title_left="Bacia Rio Corrente",
        lyr_right=[zoom_box_inset, otto_focus_inset],
        ext_right=ext_764952,
        title_right=f"Ottobacia {target_cobacia}",
        overview_target="none",
    )

    # BLOCO 2 — LEGENDA E CONVENÇÕES (Y=50.5..107.0)
    _add_block_header(layout, "LEGENDA E CONVENÇÕES", COL_X, 50.5, COL_W, h=4.6)
    _add_label(
        layout, "PIVÔS AUDITADOS (CONTORNO)", COL_X + 2.0, 56.5, COL_W - 3.6, 2.6,
        size_pt=6.7, bold=True, color_hex="#0F172A", halign=ALIGN_LEFT, valign=ALIGN_TOP, margin_x=0.0, margin_y=0.0,
    )
    _add_custom_legend(
        layout, x=COL_X + 2.0, y=60.3, w=COL_W - 3.6, h=19.5,
        layers=[piv_leg], font_pt=6.5, sym_w=4.2, sym_h=1.9, sym_margin_top=0.55, column_count=2, show_layer_titles=False,
    )

    _add_label(
        layout, "OUTORGAS, ALVO & HIDROGRAFIA", COL_X + 2.0, 81.5, COL_W - 3.6, 2.6,
        size_pt=6.7, bold=True, color_hex="#0F172A", halign=ALIGN_LEFT, valign=ALIGN_TOP, margin_x=0.0, margin_y=0.0,
    )
    out_hidro_lyrs = [lyr for lyr in (out_leg if (n_sub_vis + n_sup_vis) > 0 else None, otto_alvo_leg, hidro_leg) if lyr is not None]
    _add_custom_legend(
        layout, x=COL_X + 2.0, y=85.3, w=COL_W - 3.6, h=20.0,
        layers=out_hidro_lyrs, font_pt=6.5, sym_w=4.2, sym_h=1.9, sym_margin_top=0.55, column_count=1, show_layer_titles=False,
    )

    # BLOCO 3 — SÍNTESE DE CONFLITO HÍDRICO (Y=107.0..133.5)
    _add_block_header(layout, f"BALANÇO HÍDRICO — {target_cobacia}", COL_X, 107.0, COL_W, h=4.6)
    rows_p5 = [
        ("Demanda Ativa (NDVI-Kc)", f"{fmt_br(dem_at_sub, 1)} m³/h ({n_at_sub} pivôs)", "#DC2626"),
        ("Vazão Outorgada Vigente", f"{fmt_br(q_out_sub, 1)} m³/h ({n_out_sub} out.)", "#0284C7"),
        ("Déficit Hídrico (Sobrecarga)", f"{fmt_br(bal_sub, 1)} m³/h ({overload_str})", "#DC2626"),
        ("Pivôs em Pousio (Seca)", f"{n_pousio_sub} pivôs (0,0 m³/h)", "#64748B"),
    ]
    _add_native_stats_table(
        layout, x=COL_X + 1.5, y_start=112.4, w=COL_W - 3.0, rows_spec=rows_p5, lbl_ratio=0.47, val_pt=7.0, lbl_pt=6.9, row_h=5.0
    )

    # BLOCO 4 — ESCALA E ESPECIFICAÇÕES (Y=133.5..168.5)
    scale_val = int(round(main_map.scale() / 1000.0) * 1000)
    seg_km = 1.0 if scale_val < 65_000 else 2.0
    tech_html_p5 = """
    <div style="font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 6.7pt; line-height: 1.13; color: #1E293B;">
      <b>Rótulos:</b> NDVI físico (ativos) e vazão outorgada (m³/h)<br/>
      <b>Projeção:</b> UTM Fuso 23S (SIRGAS 2000 / EPSG:31983)<br/>
      <b>Grade:</b> Geográfica (SIRGAS 2000 / EPSG:4674)<br/>
      <b>Cobertura:</b> INEMA/BA + CNARH (0 out. fed. na BHO 764 +5km)<br/>
      <b>Sensores/Base:</b> Sentinel-2 (2025), ANA, INEMA, SICAR, IBGE
    </div>
    """
    _add_scalebar_block(layout, main_map, scale_int=scale_val, units_per_seg_km=seg_km, tech_html=tech_html_p5)

    # BLOCO 5 — CARIMBO ABNT
    _add_abnt_stamp(
        layout,
        recorte_txt=f"OTTOBACIA {target_cobacia} — CORRENTINA / BA (CONFLITO)",
        folha_txt="05 / 06",
        recorte_pt=6.8,
    )

    layout.refresh()
    _center_scalebar_elem(layout, scale_val)
    _export_png_300dpi(layout, out_png)


# ---------------------------------------------------------------------------
# 11. Plate 6 — Dinâmica Interanual Seca 2025 vs. Seca 2026 (BHO 764)
# ---------------------------------------------------------------------------
def build_plate6_temporal_diff_2025_2026(
    project: QgsProject,
    diff_gpkg: Path,
    hidro_gpkg: Path,
    rgb_2026_vrt_path: Path,
    north_svg_path: Path,
    out_png: Path,
    target_cobacia: str = "764267",
) -> None:
    if not diff_gpkg.is_file():
        raise FileNotFoundError(f"GeoPackage temporal nao encontrado: {diff_gpkg}. Rode 07_temporal_diff.py antes.")

    project.clear()
    project.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))

    otto = _load_gpkg(diff_gpkg, "ottobacias_delta_2025_2026", "OTTOBACIAS (Δ DEMANDA)")
    pivots = _load_gpkg(diff_gpkg, "pivos_dinamica_2025_2026", "DINÂMICA 2025 → 2026")
    basin_border = _build_basin_outer_boundary(otto)
    hidro_p6, _ = _load_ibge_hydrography_layer(hidro_gpkg, faint=True)

    # Stats computation across all 2026 pivots + hotspot cluster inside 764267
    dyn_stats: dict[str, dict[str, float]] = {
        k: {"n": 0, "area": 0.0, "ddem": 0.0}
        for k in ("NOVO_2026", "REATIVADO_2026", "PERSISTENTE_ATIVO", "DESATIVADO_POUSIO", "PERSISTENTE_POUSIO")
    }
    hotspot_cands: list[tuple[float, float, float]] = []
    tot_n = 0
    tot_area = 0.0
    tot_ddem = 0.0

    for f in pivots.getFeatures():
        dyn = str(f["dinamica_2025_2026"] or "")
        area_v = float(f["area_ha"] or 0.0)
        ddem_v = float(f["delta_demanda_m3_h"] or 0.0)
        tot_n += 1
        tot_area += area_v
        tot_ddem += ddem_v
        if dyn in dyn_stats:
            dyn_stats[dyn]["n"] += 1
            dyn_stats[dyn]["area"] += area_v
            dyn_stats[dyn]["ddem"] += ddem_v
        if str(f["cobacia"] or "") == target_cobacia and dyn in ("NOVO_2026", "REATIVADO_2026"):
            g = f.geometry()
            if g is not None and not g.isEmpty():
                c = g.centroid().asPoint()
                hotspot_cands.append((float(c.x()), float(c.y()), max(ddem_v, 0.0)))

    # Graduated Ottobacia renderer by delta_demanda_m3_h
    otto_root = QgsRuleBasedRenderer.Rule(None)
    otto_specs = [
        ("<= 0 m³/h", "coalesce(\"delta_demanda_m3_h\", 0) <= 0", "#F1F5F9", "#CBD5E1", "0.12"),
        ("0–2.000 m³/h", "\"delta_demanda_m3_h\" > 0 AND \"delta_demanda_m3_h\" <= 2000", "#FEF08A", "#94A3B8", "0.16"),
        ("2.000–8.000 m³/h", "\"delta_demanda_m3_h\" > 2000 AND \"delta_demanda_m3_h\" <= 8000", "#FB923C", "#94A3B8", "0.18"),
        ("> 8.000 (Crítico)", "\"delta_demanda_m3_h\" > 8000", "#B91C1C", "#7F1D1D", "0.24"),
    ]
    for lbl, expr, f_hex, o_hex, o_w in otto_specs:
        otto_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                QgsFillSymbol.createSimple({"color": f_hex, "outline_color": o_hex, "outline_width": o_w, "outline_width_unit": "MM"}),
                0, 0, expr, lbl,
            )
        )
    otto.setRenderer(QgsRuleBasedRenderer(otto_root))

    # Categorized pivot renderer by dinamica_2025_2026
    dyn_specs = [
        ("NOVO_2026", f"Novo 2026 ({int(dyn_stats['NOVO_2026']['n'])})", "#E11D48", "#881337", "0.24", "#E11D48"),
        ("REATIVADO_2026", f"Reativado 2026 ({int(dyn_stats['REATIVADO_2026']['n'])})", "#F59E0B", "#B45309", "0.18", "#F59E0B"),
        ("PERSISTENTE_ATIVO", f"Persist. Ativo ({int(dyn_stats['PERSISTENTE_ATIVO']['n'])})", "#10B981", "#047857", "0.14", "#10B981"),
        ("DESATIVADO_POUSIO", f"Desativado ({int(dyn_stats['DESATIVADO_POUSIO']['n'])})", "#0EA5E9", "#0369A1", "0.14", "#0EA5E9"),
        ("PERSISTENTE_POUSIO", f"Persist. Pousio ({int(dyn_stats['PERSISTENTE_POUSIO']['n'])})", "148,163,184,165", "#64748B", "0.10", "#94A3B8"),
    ]
    piv_root = QgsRuleBasedRenderer.Rule(None)
    for code, lbl, f_hex, o_hex, o_w, _ in dyn_specs:
        piv_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                QgsFillSymbol.createSimple({"color": f_hex, "outline_color": o_hex, "outline_width": o_w, "outline_width_unit": "MM"}),
                0, 0, f"\"dinamica_2025_2026\" = '{code}'", lbl,
            )
        )
    pivots.setRenderer(QgsRuleBasedRenderer(piv_root))

    # Legend proxy for pivots (crisp opaque swatches)
    piv_leg = QgsVectorLayer(f"Polygon?crs={CRS_METRIC}", "DINÂMICA 2025 → 2026", "memory")
    pl_root = QgsRuleBasedRenderer.Rule(None)
    for _, lbl, _, o_hex, o_w, solid_hex in dyn_specs:
        pl_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                QgsFillSymbol.createSimple({"color": solid_hex, "outline_color": o_hex, "outline_width": o_w, "outline_width_unit": "MM"}),
                0, 0, "TRUE", lbl,
            )
        )
    piv_leg.setRenderer(QgsRuleBasedRenderer(pl_root))

    # Inset 1: 764267 location in Basin 764
    otto_inset = _load_gpkg(diff_gpkg, "ottobacias_delta_2025_2026", "_inset_otto_p6")
    oi_root = QgsRuleBasedRenderer.Rule(None)
    oi_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsFillSymbol.createSimple({"color": "#E11D48", "outline_color": "#881337", "outline_width": "0.28", "outline_width_unit": "MM"}),
            0, 0, f"\"cobacia\" = '{target_cobacia}'", f"Ottobacia {target_cobacia}",
        )
    )
    oi_root.appendChild(
        QgsRuleBasedRenderer.Rule(
            QgsFillSymbol.createSimple({"color": "#E2E8F0", "outline_color": "#CBD5E1", "outline_width": "0.10", "outline_width_unit": "MM"}),
            0, 0, f"\"cobacia\" <> '{target_cobacia}'", "Bacia 764",
        )
    )
    otto_inset.setRenderer(QgsRuleBasedRenderer(oi_root))

    # Inset 2: Sentinel-2 2026 RGB + hollow colored dynamics over densest 764267 cluster
    if not rgb_2026_vrt_path.is_file():
        raise FileNotFoundError(f"VRT Sentinel-2 2026 nao encontrado: {rgb_2026_vrt_path}")
    s2_2026 = QgsRasterLayer(str(rgb_2026_vrt_path), "_s2_2026_rgb")
    if not s2_2026.isValid():
        raise RuntimeError(f"Raster VRT 2026 invalido: {rgb_2026_vrt_path}")
    _apply_s2_true_color_renderer(s2_2026, vmin=120.0, vmax=2350.0, gamma=1.75)

    piv_zoom = _load_gpkg(diff_gpkg, "pivos_dinamica_2025_2026", "_zoom_p6")
    pz_root = QgsRuleBasedRenderer.Rule(None)
    for code, lbl, _, _, _, solid_hex in dyn_specs:
        lw = 0.62 if code in ("NOVO_2026", "REATIVADO_2026") else 0.45
        halo_w = 0.95 if code in ("NOVO_2026", "REATIVADO_2026") else 0.72
        pz_root.appendChild(
            QgsRuleBasedRenderer.Rule(
                _make_hollow_outline_symbol(solid_hex, lw, "solid", "#0F172A", halo_w, 175),
                0, 0, f"\"dinamica_2025_2026\" = '{code}'", lbl,
            )
        )
    piv_zoom.setRenderer(QgsRuleBasedRenderer(pz_root))

    hotspot_cx, hotspot_cy = 480000.0, 8500000.0
    if hotspot_cands:
        best_sc = (-1, -1.0)
        best_nbrs = hotspot_cands[:1]
        r2 = 4000.0 * 4000.0
        for cx, cy, _ in hotspot_cands:
            nbrs = [p for p in hotspot_cands if (p[0] - cx) ** 2 + (p[1] - cy) ** 2 <= r2]
            sc = (len(nbrs), sum(p[2] for p in nbrs))
            if sc > best_sc:
                best_sc = sc
                best_nbrs = nbrs
        hotspot_cx = sum(p[0] for p in best_nbrs) / len(best_nbrs)
        hotspot_cy = sum(p[1] for p in best_nbrs) / len(best_nbrs)
    zoom_rect_764267 = QgsRectangle(hotspot_cx - 4200.0, hotspot_cy - 4200.0, hotspot_cx + 4200.0, hotspot_cy + 4200.0)

    for lyr in (otto, basin_border, hidro_p6, pivots, piv_leg, otto_inset, s2_2026, piv_zoom):
        if lyr is not None:
            project.addMapLayer(lyr, True)

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName("06_Dinamica_Seca_2025_2026")
    page = layout.pageCollection().page(0)
    page.setPageSize("A4", _enum(QgsLayoutItemPage, "Orientation.Landscape", "Landscape"))

    # ABNT External Border & Column Divider (Block 3 starts at Y=104.5 to accommodate 5 compact rows cleanly)
    _add_rect(layout, 0.0, 0.0, PAGE_W, PAGE_H, fill_hex="#FFFFFF", stroke_hex="#FFFFFF", stroke_mm=0.0)
    _add_rect(layout, 6.0, 6.0, 285.0, 198.0, fill_hex=None, stroke_hex="#000000", stroke_mm=0.45)
    _add_line(layout, COL_X, 6.0, COL_X, 204.0, stroke_hex="#000000", stroke_mm=0.38)
    for y_div in (50.5, 104.5, 133.5, 168.5):
        _add_line(layout, COL_X, y_div, COL_X + COL_W, y_div, stroke_hex="#0F172A", stroke_mm=0.28)

    # Left Map Frame (same macro extent 1:1.900.000 as Plate 1)
    main_map = QgsLayoutItemMap(layout)
    main_map.setId("Mapa_Principal")
    main_map.attemptMove(QgsLayoutPoint(MAIN_MAP_X, MAIN_MAP_Y, MM_UNIT))
    main_map.attemptResize(QgsLayoutSize(MAIN_MAP_W, MAIN_MAP_H, MM_UNIT))
    main_map.setCrs(QgsCoordinateReferenceSystem(CRS_METRIC))
    main_map.setKeepLayerSet(True)
    main_map.setLayers([lyr for lyr in (pivots, hidro_p6, basin_border, otto) if lyr is not None])
    main_map.setFrameEnabled(True)
    main_map.setFrameStrokeWidth(QgsLayoutMeasurement(0.32, MM_UNIT))
    main_map.setFrameStrokeColor(QColor("#0F172A"))
    main_map.setBackgroundEnabled(True)
    main_map.setBackgroundColor(QColor("#F8FAFC"))

    ext = QgsRectangle(otto.extent())
    ext.scale(1.16)
    ext_fit = _fit_extent_aspect(ext, MAIN_MAP_W, MAIN_MAP_H)
    main_map.setExtent(ext_fit)
    layout.addLayoutItem(main_map)
    layout.setReferenceMap(main_map)

    _configure_geo_grid_horizontal(main_map, project, ext_fit, interval_deg=0.5, precision=1, draw_lines=True)
    _add_medallion_north_arrow(layout, main_map, north_svg_path)

    # BLOCO 1 — LOCALIZAÇÃO (764267 na Bacia + Zoom S2 2026 em 764267)
    ext_b764 = QgsRectangle(otto_inset.extent())
    ext_b764.scale(1.08)
    _build_localizacao_insets(
        layout=layout,
        main_map=main_map,
        lyr_left=[otto_inset],
        ext_left=ext_b764,
        title_left=f"Ottobacia {target_cobacia} (BHO)",
        lyr_right=[piv_zoom, s2_2026],
        ext_right=zoom_rect_764267,
        title_right=f"Zoom S2 2026 — {target_cobacia}",
        block_title=f"LOCALIZAÇÃO / FOCO {target_cobacia}",
        overview_target="right",
    )

    # BLOCO 2 — LEGENDA E CONVENÇÕES (Y=50.5..104.5, H=54.0 mm)
    _add_block_header(layout, "LEGENDA E CONVENÇÕES", COL_X, 50.5, COL_W, h=4.6)
    p6_leg_specs = [
        ("DINÂMICA DOS PIVÔS (2025 → 2026)", [piv_leg], 57.0, 14.5),
        ("OTTOBACIAS (Δ DEMANDA HÍDRICA)", [otto], 81.5, 11.5),
    ]
    for sub_title, sub_lyrs, y_title, h_leg in p6_leg_specs:
        _add_label(
            layout, sub_title, COL_X + 2.0, y_title, COL_W - 3.6, 2.6,
            size_pt=6.7, bold=True, color_hex="#0F172A", halign=ALIGN_LEFT, valign=ALIGN_TOP, margin_x=0.0, margin_y=0.0,
        )
        _add_custom_legend(
            layout, x=COL_X + 2.0, y=y_title + 3.9, w=COL_W - 3.6, h=h_leg,
            layers=sub_lyrs, font_pt=6.3, sym_w=3.8, sym_h=1.8, sym_margin_top=0.50, column_count=2, show_layer_titles=False,
        )

    # BLOCO 3 — SÍNTESE INTERANUAL 2025 → 2026 (Y=104.5..133.5, 5 compact rows)
    _add_block_header(layout, "SÍNTESE INTERANUAL 2025 → 2026", COL_X, 104.5, COL_W, h=4.4)
    n_novos = int(dyn_stats["NOVO_2026"]["n"])
    ddem_novos = dyn_stats["NOVO_2026"]["ddem"]
    n_reat = int(dyn_stats["REATIVADO_2026"]["n"])
    ddem_reat = dyn_stats["REATIVADO_2026"]["ddem"]
    n_desat = int(dyn_stats["DESATIVADO_POUSIO"]["n"])
    ddem_desat = dyn_stats["DESATIVADO_POUSIO"]["ddem"]

    rows_p6 = [
        ("Total 2026", f"{fmt_int(tot_n)} pivôs | {fmt_br(tot_area / 1000.0, 1)}k ha", "#0F172A"),
        ("Novos 2026", f"{fmt_int(n_novos)} pivôs | +{fmt_br(ddem_novos, 0)} m³/h", "#E11D48"),
        ("Reativados 2026", f"{fmt_int(n_reat)} pivôs | +{fmt_br(ddem_reat, 0)} m³/h", "#D97706"),
        ("Desativados / Pousio", f"{fmt_int(n_desat)} pivôs | {fmt_br(ddem_desat, 0)} m³/h", "#0284C7"),
        ("Saldo de Demanda", f"{'+' if tot_ddem > 0 else ''}{fmt_br(tot_ddem, 0)} m³/h", "#B91C1C"),
    ]
    _add_native_stats_table(
        layout, x=COL_X + 1.5, y_start=109.4, w=COL_W - 3.0, rows_spec=rows_p6, lbl_ratio=0.45, val_pt=6.9, lbl_pt=6.9, row_h=4.6
    )

    # BLOCO 4 — ESCALA E ESPECIFICAÇÕES (Y=133.5..168.5)
    scale_val = int(round(main_map.scale() / 10_000.0) * 10_000)
    tech_html_p6 = """
    <div style="font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 7.1pt; line-height: 1.18; color: #1E293B;">
      <b>Projeção:</b> UTM Fuso 23S (SIRGAS 2000 / EPSG:31983)<br/>
      <b>Grade:</b> Coordenadas Geográficas (SIRGAS 2000 / EPSG:4674)<br/>
      <b>Matching Temporal:</b> STRtree IoU &ge; 0,25 (2025 vs. 2026)<br/>
      <b>Sensores/Base:</b> Sentinel-2 (2025/2026), ANA, INEMA, IBGE
    </div>
    """
    _add_scalebar_block(layout, main_map, scale_int=scale_val, units_per_seg_km=25.0, tech_html=tech_html_p6)

    # BLOCO 5 — CARIMBO ABNT
    _add_abnt_stamp(
        layout,
        recorte_txt="DINÂMICA INTERANUAL — SECA 2025 vs. SECA 2026",
        folha_txt="06 / 06",
        recorte_pt=6.7,
    )

    layout.refresh()
    _center_scalebar_elem(layout, scale_val)
    _export_png_300dpi(layout, out_png)


# ---------------------------------------------------------------------------
# 11. CLI Entrypoint (100% stdlib argument & path resolution)
# ---------------------------------------------------------------------------
def _resolve_paths_from_yaml_light(config_path: Path) -> tuple[Path, Path, Path]:
    audit_gpkg = Path("data/outputs/correntina_pivot_audit.gpkg")
    inputs_gpkg = Path("data/raw/correntina_inputs.gpkg")
    rgb_vrt = Path("data/interim/s2_infer/correntina_true_color_rgb.vrt")
    if config_path.is_file():
        for raw_line in config_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line.startswith("campaigns:"):
                break
            if line.startswith("audit_gpkg:"):
                audit_gpkg = Path(line.split(":", 1)[1].strip().strip('"').strip("'"))
            elif line.startswith("raw_gpkg:"):
                inputs_gpkg = Path(line.split(":", 1)[1].strip().strip('"').strip("'"))
            elif line.startswith("correntina_true_color_rgb_vrt:"):
                rgb_vrt = Path(line.split(":", 1)[1].strip().strip('"').strip("'"))
    if not rgb_vrt.is_file():
        fallback_vrt = Path("data/interim/s2_infer/s2_correntina_2025_rgbnir_epsg31983_10m.vrt")
        if fallback_vrt.is_file():
            rgb_vrt = fallback_vrt
    return audit_gpkg.resolve(), inputs_gpkg.resolve(), rgb_vrt.resolve()


def main() -> None:
    parser = argparse.ArgumentParser(description="PyQGIS Headless ABNT/IBGE A4 Landscape Plates (300 DPI).")
    parser.add_argument("--config", type=Path, default=Path("configs/project_config.yaml"))
    args = parser.parse_args()

    t0 = time.perf_counter()
    audit_gpkg, inputs_gpkg, rgb_vrt = _resolve_paths_from_yaml_light(args.config)
    hidro_gpkg = Path("data/raw/external/hidrografia_bho_764.gpkg").resolve()
    mapbiomas_tif = Path("data/raw/external/mapbiomas_10m_2021_bho764.tif").resolve()
    diff_gpkg = Path("data/outputs/temporal_diff_2025_2026.gpkg").resolve()
    rgb_2026_vrt = Path("data/interim/s2_infer_2026/correntina_2026_true_color_rgb.vrt").resolve()
    if not rgb_2026_vrt.is_file():
        fallback_2026 = Path("data/interim/s2_infer_2026/s2_correntina_2026_rgbnir_epsg31983_10m.vrt").resolve()
        if fallback_2026.is_file():
            rgb_2026_vrt = fallback_2026
    if not audit_gpkg.is_file():
        raise FileNotFoundError(f"GeoPackage de auditoria nao encontrado: {audit_gpkg}. Rode --step analyze antes.")

    assets_dir = Path("assets").resolve()
    assets_dir.mkdir(parents=True, exist_ok=True)
    north_svg_path = assets_dir / "_north_arrow_abnt.svg"
    north_svg_path.write_text(NORTH_ARROW_CLEAN_SVG, encoding="utf-8")

    QgsApplication.setPrefixPath(CONDA_PREFIX, True)
    qgs = QgsApplication([], False)
    qgs.initQgis()
    QLocale.setDefault(QLocale("pt_BR"))
    try:
        project = QgsProject.instance()
        build_plate1_overview(
            project=project,
            audit_gpkg=audit_gpkg,
            inputs_gpkg=inputs_gpkg,
            hidro_gpkg=hidro_gpkg,
            north_svg_path=north_svg_path,
            out_png=assets_dir / "01_bacia_corrente_overview.png",
        )
        if rgb_vrt.is_file():
            build_plate2_case_zoom(
                project=project,
                audit_gpkg=audit_gpkg,
                rgb_vrt_path=rgb_vrt,
                north_svg_path=north_svg_path,
                out_png=assets_dir / "02_case_audit_764629_sicar.png",
                target_cobacia="764629",
                tight_buffer_m=550.0,
            )
            build_plate3_expansion_esg(
                project=project,
                audit_gpkg=audit_gpkg,
                hidro_gpkg=hidro_gpkg,
                rgb_vrt_path=rgb_vrt,
                north_svg_path=north_svg_path,
                out_png=assets_dir / "03_expansion_and_land_conversion.png",
            )
            build_plate4_deforestation_zoom(
                project=project,
                audit_gpkg=audit_gpkg,
                rgb_vrt_path=rgb_vrt,
                mapbiomas_tif_path=mapbiomas_tif,
                north_svg_path=north_svg_path,
                out_png=assets_dir / "04_zoom_desmatamento_764417.png",
                target_cobacia="764417",
                buffer_m=750.0,
            )
            build_plate5_water_conflict_zoom(
                project=project,
                audit_gpkg=audit_gpkg,
                hidro_gpkg=hidro_gpkg,
                rgb_vrt_path=rgb_vrt,
                north_svg_path=north_svg_path,
                out_png=assets_dir / "05_zoom_conflito_764952.png",
                target_cobacia="764952",
                buffer_m=800.0,
            )
        else:
            print(
                f"[PyQGIS] Aviso: VRT Sentinel-2 2025 ausente ({rgb_vrt}); pulando Folhas 02-05 (PNGs existentes em assets/ preservados).",
                flush=True,
            )
        if diff_gpkg.is_file() and rgb_2026_vrt.is_file():
            build_plate6_temporal_diff_2025_2026(
                project=project,
                diff_gpkg=diff_gpkg,
                hidro_gpkg=hidro_gpkg,
                rgb_2026_vrt_path=rgb_2026_vrt,
                north_svg_path=north_svg_path,
                out_png=assets_dir / "06_dinamica_seca_2025_2026.png",
                target_cobacia="764267",
            )
        elif diff_gpkg.is_file():
            print(
                f"[PyQGIS] Aviso: VRT Sentinel-2 2026 ausente ({rgb_2026_vrt}); pulando Folha 06 (PNG existente em assets/ preservado).",
                flush=True,
            )
    finally:
        QgsProject.instance().clear()
        qgs.exitQgis()
        if north_svg_path.exists():
            north_svg_path.unlink()

    print(f"[PyQGIS] Concluido em {time.perf_counter() - t0:.2f}s -> {assets_dir}", flush=True)


if __name__ == "__main__":
    main()
