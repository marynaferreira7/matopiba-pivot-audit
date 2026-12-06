"""Module 06 — Publication-grade Executive Cartographic Plates (300 DPI) for MATOPIBA Pivot Audit.

Generates two dark-theme (#0f172a) EPSG:31983 figures in ``assets/``:
  1. ``assets/01_bacia_corrente_overview.png`` — Macro view of Rio Corrente Basin (BHO 764)
     with YlOrRd choropleth of active unpermitted demand, superficial/subterranean permits,
     audited center pivots, and 25 km metric scalebar.
  2. ``assets/02_case_audit_764629_sicar.png`` — Forensic Sentinel-2 True Color RGB zoom on
     Ottobacia ``764629`` with SICAR/CEFIR dashed gold boundaries, hollow pivot contours
     (showing real irrigated green vegetation), per-pivot NDVI labels, LGPD-masked CAR ID
     technical box, and 2 km metric scalebar.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import geopandas as gpd
import matplotlib
import matplotlib.colors as mcolors
import matplotlib.lines as mlines
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import numpy as np
import pyogrio
import rasterio
from rasterio.windows import Window
from rasterio.windows import bounds as window_bounds
from rasterio.windows import from_bounds
from shapely.geometry import box

from src.utils.geo_io import load_config, setup_rich_logging
from src.utils.radiometry import TrueColorConfig, build_true_color_from_stack

matplotlib.use("Agg")

LOGGER = setup_rich_logging("matopiba.maps")

BG_DARK = "#0f172a"
PANEL_DARK = "#1e293b"
GRID_COLOR = "#334155"
TEXT_LIGHT = "#f8fafc"
TEXT_MUTED = "#cbd5e1"

STATUS_STYLES: dict[str, tuple[str, str]] = {
    "REGULAR_DIRETO": ("#10b981", "Regular Direto (<= 500 m)"),
    "REGULAR_ADUCAO_MESMO_CAR": ("#00cc99", "Regular Adução Mesmo CAR"),
    "POSSIVEL_ADUCAO_CURTA": ("#38bdf8", "Possível Adução Curta (0.5–2 km)"),
    "POSSIVEL_ADUCAO_LONGA": ("#f59e0b", "Possível Adução Longa (2–5 km)"),
    "OUTORGA_VENCIDA_PROXIMA": ("#a855f7", "Outorga Vencida Próxima (<= 3 km)"),
    "FORTE_INDICIO_SEM_OUTORGA": ("#ef4444", "Forte Indício Sem Outorga (> 5 km & CAR)"),
}


def _mask_car_code(cod_imovel: str) -> str:
    """Mask the middle of a SICAR/CAR hash for LGPD compliance (e.g., BA-2909307-11E1****CE92)."""
    code = str(cod_imovel).strip()
    parts = code.split("-")
    if len(parts) >= 3 and len(parts[-1]) > 8:
        h = parts[-1]
        parts[-1] = f"{h[:4]}****{h[-4:]}"
        return "-".join(parts)
    if len(code) > 12:
        return f"{code[:8]}****{code[-4:]}"
    return code


def _format_utm_axes(ax: plt.Axes) -> None:
    """Format EPSG:31983 metric coordinates in clean dark-theme styling."""
    ax.set_facecolor(BG_DARK)
    ax.tick_params(colors=TEXT_MUTED, labelsize=8)
    for spine in ax.spines.values():
        spine.set_edgecolor(GRID_COLOR)
        spine.set_linewidth(0.9)
    ax.xaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"{x / 1000.0:,.0f} km"))
    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda y, _: f"{y / 1000.0:,.0f} km"))
    ax.grid(True, color=GRID_COLOR, linestyle=":", linewidth=0.5, alpha=0.45)
    ax.set_xlabel("Leste UTM — SIRGAS 2000 / Zona 23S (EPSG:31983)", color=TEXT_MUTED, fontsize=8.5, labelpad=6)
    ax.set_ylabel("Norte UTM — SIRGAS 2000 / Zona 23S (EPSG:31983)", color=TEXT_MUTED, fontsize=8.5, labelpad=6)


def _add_metric_scalebar(
    ax: plt.Axes,
    length_km: float,
    x_frac: float = 0.04,
    y_frac: float = 0.05,
) -> None:
    """Draw a true metric scalebar in EPSG:31983 meters with a dark backing pill."""
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    dx = x1 - x0
    dy = y1 - y0
    length_m = float(length_km) * 1000.0

    sb_x0 = x0 + dx * x_frac
    sb_y = y0 + dy * y_frac
    sb_h = dy * 0.012
    pad_x = dx * 0.015
    pad_y = dy * 0.015

    bg = mpatches.FancyBboxPatch(
        (sb_x0 - pad_x, sb_y - pad_y),
        length_m + 2.0 * pad_x,
        sb_h + dy * 0.036 + pad_y,
        boxstyle="round,pad=0.0,rounding_size=" + str(min(dx, dy) * 0.008),
        facecolor="#020617",
        edgecolor=GRID_COLOR,
        linewidth=0.8,
        alpha=0.82,
        zorder=20,
    )
    ax.add_patch(bg)

    half = length_m / 2.0
    ax.add_patch(mpatches.Rectangle((sb_x0, sb_y), half, sb_h, facecolor=TEXT_LIGHT, edgecolor=TEXT_LIGHT, lw=0.6, zorder=21))
    ax.add_patch(mpatches.Rectangle((sb_x0 + half, sb_y), half, sb_h, facecolor="#475569", edgecolor=TEXT_LIGHT, lw=0.6, zorder=21))

    label_km = f"{int(length_km)} km" if float(length_km).is_integer() else f"{length_km:.1f} km"
    ax.text(sb_x0, sb_y + sb_h + dy * 0.008, "0", color=TEXT_LIGHT, fontsize=7.5, ha="center", va="bottom", zorder=22)
    ax.text(sb_x0 + half, sb_y + sb_h + dy * 0.008, f"{length_km / 2.0:g}", color=TEXT_MUTED, fontsize=7.5, ha="center", va="bottom", zorder=22)
    ax.text(sb_x0 + length_m, sb_y + sb_h + dy * 0.008, label_km, color=TEXT_LIGHT, fontsize=8.0, fontweight="bold", ha="center", va="bottom", zorder=22)


def _add_north_arrow(ax: plt.Axes, x_frac: float = 0.96, y_frac: float = 0.95) -> None:
    """Draw a minimalist white North arrow (N ▲) in the upper-right corner."""
    ax.text(
        x_frac,
        y_frac,
        "N\n▲",
        transform=ax.transAxes,
        color=TEXT_LIGHT,
        fontsize=10.5,
        fontweight="bold",
        ha="center",
        va="top",
        linespacing=0.9,
        bbox={"boxstyle": "round,pad=0.32", "facecolor": "#020617", "edgecolor": GRID_COLOR, "alpha": 0.80, "lw": 0.8},
        zorder=25,
    )


def _read_layer_if_exists(gpkg_path: Path, layer: str, crs_metric: str) -> gpd.GeoDataFrame:
    """Safely load a named layer from a GeoPackage if present."""
    if not gpkg_path.is_file():
        return gpd.GeoDataFrame(geometry=[], crs=crs_metric)
    avail = {str(r[0]) for r in pyogrio.list_layers(gpkg_path)}
    if layer not in avail:
        return gpd.GeoDataFrame(geometry=[], crs=crs_metric)
    gdf = gpd.read_file(gpkg_path, layer=layer, engine="pyogrio")
    if gdf.crs is None or str(gdf.crs).upper() != crs_metric.upper():
        gdf = gdf.to_crs(crs_metric)
    return gdf


def plot_basin_overview_plate(
    otto: gpd.GeoDataFrame,
    pivots: gpd.GeoDataFrame,
    outorgas: gpd.GeoDataFrame,
    output_path: Path,
) -> Path:
    """Prancha 1 (300 DPI): Visão Macro da Bacia do Rio Corrente (BHO 764)."""
    fig, ax = plt.subplots(figsize=(14, 10.5), dpi=300, facecolor=BG_DARK)
    _format_utm_axes(ax)

    # 1. Fundo das 531 sub-bacias + rampa YlOrRd para demanda_sem_outorga_m3_h > 0
    if not otto.empty:
        otto.plot(ax=ax, facecolor=PANEL_DARK, edgecolor=GRID_COLOR, linewidth=0.35, zorder=1)
        dem_col = "demanda_sem_outorga_m3_h" if "demanda_sem_outorga_m3_h" in otto.columns else "area_ativa_sem_outorga_ha"
        crit_otto = otto[otto[dem_col].fillna(0.0) > 0.0].copy()
        if not crit_otto.empty:
            vmax = max(float(crit_otto[dem_col].max()), 1.0)
            norm = mcolors.Normalize(vmin=0.0, vmax=vmax)
            cmap = plt.get_cmap("YlOrRd")
            crit_otto.plot(
                ax=ax,
                column=dem_col,
                cmap=cmap,
                norm=norm,
                edgecolor="#475569",
                linewidth=0.4,
                alpha=0.82,
                zorder=2,
            )
            sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
            sm.set_array([])
            cbar = fig.colorbar(sm, ax=ax, fraction=0.028, pad=0.02, shrink=0.72)
            cbar.set_label("Demanda Ativa Sem Outorga por Ottobacia (m³/h)", color=TEXT_LIGHT, fontsize=9, labelpad=8)
            cbar.ax.yaxis.set_tick_params(color=TEXT_MUTED, labelsize=8)
            plt.setp(cbar.ax.get_yticklabels(), color=TEXT_LIGHT)
            cbar.outline.set_edgecolor(GRID_COLOR)

        # Contorno externo da Bacia 764
        basin_outline = gpd.GeoSeries([otto.geometry.union_all()], crs=otto.crs)
        basin_outline.boundary.plot(ax=ax, color="#e2e8f0", linewidth=1.4, zorder=3)

    # 2. Pivôs auditados: Pousio/Inativo em cinza discreto + 6 categorias jurídicas APENAS em ATIVO_IRRIGANDO
    legend_handles: list[Any] = []
    if not pivots.empty:
        is_active = pivots["status_operacional"].astype(str).isin(("ATIVO_IRRIGANDO", "ATIVO"))
        piv_inativos = pivots[~is_active]
        piv_ativos = pivots[is_active]

        if not piv_inativos.empty:
            piv_inativos.plot(ax=ax, facecolor="#64748b", edgecolor="#475569", linewidth=0.35, alpha=0.55, zorder=4)
            legend_handles.append(
                mpatches.Patch(facecolor="#64748b", edgecolor="#475569", alpha=0.70, label=f"Pivô em Pousio / Inativo ({len(piv_inativos)})")
            )

        for status_key, (color_hex, label) in STATUS_STYLES.items():
            sub = piv_ativos[piv_ativos["status_auditoria"] == status_key]
            if sub.empty:
                continue
            sub.plot(ax=ax, facecolor=color_hex, edgecolor=color_hex, linewidth=0.45, alpha=0.92, zorder=5)
            legend_handles.append(
                mpatches.Patch(facecolor=color_hex, edgecolor=color_hex, label=f"{label} ({len(sub)})")
            )

    # 3. Outorgas vigentes: Subterrâneas (triângulo ciano) vs Superficiais (círculo amarelo-limão c/ borda preta)
    if not outorgas.empty:
        sub_out = outorgas[outorgas["tipo_captacao"].astype(str).str.upper() == "SUBTERRANEA"]
        sup_out = outorgas[outorgas["tipo_captacao"].astype(str).str.upper() == "SUPERFICIAL"]
        if not sub_out.empty:
            sub_out.plot(ax=ax, marker="^", color="#22d3ee", edgecolor="#020617", linewidth=0.35, markersize=20, alpha=0.85, zorder=6)
            legend_handles.append(
                mlines.Line2D([], [], color="none", marker="^", markerfacecolor="#22d3ee", markeredgecolor="#020617", markersize=7, label=f"Outorga Subterrânea Vigente ({len(sub_out)})")
            )
        if not sup_out.empty:
            sup_out.plot(ax=ax, marker="o", color="#fde047", edgecolor="#020617", linewidth=0.55, markersize=24, alpha=0.95, zorder=7)
            legend_handles.append(
                mlines.Line2D([], [], color="none", marker="o", markerfacecolor="#fde047", markeredgecolor="#020617", markersize=7, label=f"Outorga Superficial Vigente ({len(sup_out)})")
            )

    if not otto.empty:
        minx, miny, maxx, maxy = otto.total_bounds
        pad_x = (maxx - minx) * 0.04
        pad_y = (maxy - miny) * 0.05
        ax.set_xlim(minx - pad_x, maxx + pad_x)
        ax.set_ylim(miny - pad_y, maxy + pad_y)

    ax.set_aspect("equal")
    _add_metric_scalebar(ax, length_km=25.0, x_frac=0.03, y_frac=0.04)
    _add_north_arrow(ax, x_frac=0.96, y_frac=0.95)

    if legend_handles:
        leg = ax.legend(
            handles=legend_handles,
            loc="lower right",
            frameon=True,
            facecolor="#020617",
            edgecolor=GRID_COLOR,
            framealpha=0.88,
            fontsize=8.0,
            title="Camadas Auditadas (2025)",
            title_fontsize=8.5,
        )
        plt.setp(leg.get_title(), color=TEXT_LIGHT, fontweight="bold")
        for txt in leg.get_texts():
            txt.set_color(TEXT_LIGHT)

    ax.set_title(
        "Auditoria Hídrica & Fundiária — Bacia do Rio Corrente (BHO 764 | 34.712,7 km²)\n"
        "YOLOv11l-seg + ESA WorldCover 10m + Outorgas Vigentes (ANA/INEMA) + SICAR/CEFIR-BA",
        color=TEXT_LIGHT,
        fontsize=12.5,
        fontweight="bold",
        pad=14,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=300, bbox_inches="tight", facecolor=BG_DARK)
    plt.close(fig)
    LOGGER.info("Prancha 1 exportada (300 DPI) -> %s", output_path)
    return output_path


def plot_sicar_case_zoom_plate(
    otto: gpd.GeoDataFrame,
    pivots: gpd.GeoDataFrame,
    imoveis_car: gpd.GeoDataFrame,
    rgb_vrt_path: Path,
    cfg: dict[str, Any],
    output_path: Path,
    target_cobacia: str = "764629",
    margin_m: float = 2200.0,
) -> Path:
    """Prancha 2 (300 DPI): Zoom Pericial Sentinel-2 RGB + SICAR na Ottobacia 764629."""
    # Seleciona automaticamente o imóvel CAR crítico na cobacia 764629 (FORTE_INDICIO_SEM_OUTORGA)
    piv_target = pivots[
        (pivots["cobacia"].astype(str) == target_cobacia)
        & (pivots["status_auditoria"] == "FORTE_INDICIO_SEM_OUTORGA")
    ].copy()
    if piv_target.empty:
        piv_target = pivots[pivots["status_auditoria"] == "FORTE_INDICIO_SEM_OUTORGA"].copy()
    if piv_target.empty:
        raise RuntimeError("Nenhum pivô em FORTE_INDICIO_SEM_OUTORGA encontrado para gerar a Prancha 2.")

    target_car_row = None
    if not imoveis_car.empty and "cod_imovel_car" in piv_target.columns:
        cand_codes = set(piv_target["cod_imovel_car"].astype(str)) - {"SEM_CADASTRO_CAR", "NA"}
        sub_cars = imoveis_car[imoveis_car["cod_imovel"].astype(str).isin(cand_codes)].copy()
        if not sub_cars.empty:
            sub_cars = sub_cars.sort_values(
                ["demanda_ativa_sem_outorga_m3_h", "pivos_ativos_sem_outorga"], ascending=[False, False]
            )
            target_car_row = sub_cars.iloc[0]

    target_car_code: str | None = None
    if target_car_row is not None:
        focus_geom = target_car_row.geometry
        target_car_code = str(target_car_row["cod_imovel"])
        car_code_masked = _mask_car_code(target_car_code)
        car_mun = str(target_car_row.get("municipio", "Correntina"))
        car_area_ha = float(target_car_row.get("num_area", focus_geom.area / 10_000.0))
        car_n_at = int(target_car_row.get("pivos_ativos", 0))
        car_q_out = float(target_car_row.get("vazao_vigente_no_car_m3_h", 0.0))
        car_dem = float(target_car_row.get("demanda_ativa_sem_outorga_m3_h", 0.0))
    else:
        focus_geom = piv_target.geometry.union_all()
        car_code_masked = "SEM_CADASTRO_CAR"
        car_mun = "Bacia 764"
        car_area_ha = float(focus_geom.area / 10_000.0)
        car_n_at = int(piv_target["status_operacional"].isin(("ATIVO_IRRIGANDO", "ATIVO")).sum())
        car_q_out = 0.0
        car_dem = float(piv_target["demanda_estimada_m3_h"].sum())

    minx, miny, maxx, maxy = focus_geom.bounds
    view_minx, view_miny = minx - margin_m, miny - margin_m
    view_maxx, view_maxy = maxx + margin_m, maxy + margin_m
    view_box = box(view_minx, view_miny, view_maxx, view_maxy)

    # Lê a janela Sentinel-2 RGB aplicando exatamente clip [100, 2500] + gamma 1/1.8 (offset = 0.0)
    tc_cfg = TrueColorConfig.from_config(cfg)
    with rasterio.open(rgb_vrt_path) as src:
        win = from_bounds(view_minx, view_miny, view_maxx, view_maxy, transform=src.transform)
        win = win.round_offsets().round_lengths().intersection(Window(0, 0, src.width, src.height))
        stack = src.read([1, 2, 3], window=win)
        rgb_uint8 = build_true_color_from_stack(stack, tc_cfg, boa_offset_dn=0.0)
        img_minx, img_miny, img_maxx, img_maxy = window_bounds(win, src.transform)

    fig, ax = plt.subplots(figsize=(12.5, 10.5), dpi=300, facecolor=BG_DARK)
    _format_utm_axes(ax)

    ax.imshow(
        rgb_uint8,
        extent=[img_minx, img_maxx, img_miny, img_maxy],
        origin="upper",
        interpolation="bilinear",
        zorder=1,
    )

    # Ottobacias em linha pontilhada discreta
    if not otto.empty:
        otto_clip = otto[otto.geometry.intersects(view_box)]
        if not otto_clip.empty:
            otto_clip.boundary.plot(ax=ax, color="#cbd5e1", linestyle=":", linewidth=1.1, alpha=0.70, zorder=2)

    # Imóveis CAR: vizinhos bem sutis e matrícula CAR alvo com preenchimento amarelo translúcido + borda viva
    if not imoveis_car.empty:
        car_clip = imoveis_car[imoveis_car.geometry.intersects(view_box)]
        if not car_clip.empty:
            if target_car_code is not None:
                car_neighbors = car_clip[car_clip["cod_imovel"].astype(str) != target_car_code]
                car_focus = car_clip[car_clip["cod_imovel"].astype(str) == target_car_code]
                if not car_neighbors.empty:
                    car_neighbors.boundary.plot(ax=ax, color="#fef08a", linestyle="--", linewidth=0.8, alpha=0.35, zorder=3)
                if not car_focus.empty:
                    car_focus.plot(ax=ax, facecolor="#fde047", edgecolor="none", alpha=0.10, zorder=3.2)
                    car_focus.boundary.plot(ax=ax, color="#fde047", linestyle="--", linewidth=2.4, alpha=0.98, zorder=3.5)
            else:
                car_clip.boundary.plot(ax=ax, color="#fde047", linestyle="--", linewidth=2.0, alpha=0.95, zorder=3)

    # Pivôs 100% VAZADOS: Pousio em cinza tracejado fino + cores jurídicas APENAS em ATIVO_IRRIGANDO
    piv_clip = pivots[pivots.geometry.intersects(view_box)].copy()
    legend_handles: list[Any] = [
        mpatches.Patch(facecolor="#fde047", edgecolor="#fde047", linestyle="--", linewidth=1.8, alpha=0.35, label="Matrícula CAR Auditada (Alvo)"),
        mlines.Line2D([], [], color="#fef08a", linestyle="--", linewidth=0.9, alpha=0.55, label="Imóveis CAR Vizinhos"),
        mlines.Line2D([], [], color="#cbd5e1", linestyle=":", linewidth=1.2, label="Limite Ottobacia BHO Nível 6"),
    ]
    if not piv_clip.empty:
        is_at_clip = piv_clip["status_operacional"].astype(str).isin(("ATIVO_IRRIGANDO", "ATIVO"))
        piv_in_clip = piv_clip[~is_at_clip]
        piv_at_clip = piv_clip[is_at_clip]

        if not piv_in_clip.empty:
            piv_in_clip.boundary.plot(ax=ax, color="#cbd5e1", linestyle="--", linewidth=1.1, alpha=0.85, zorder=4)
            legend_handles.append(
                mlines.Line2D([], [], color="#cbd5e1", linestyle="--", linewidth=1.2, label=f"Pivô em Pousio / Pós-Colheita ({len(piv_in_clip)})")
            )

        for status_key, (color_hex, label) in STATUS_STYLES.items():
            sub = piv_at_clip[piv_at_clip["status_auditoria"] == status_key]
            if sub.empty:
                continue
            if status_key == "FORTE_INDICIO_SEM_OUTORGA" and target_car_code is not None and "cod_imovel_car" in sub.columns:
                in_focus = sub["cod_imovel_car"].astype(str) == target_car_code
                sub_target = sub[in_focus]
                sub_neigh = sub[~in_focus]
                if not sub_target.empty:
                    sub_target.boundary.plot(ax=ax, color="#ef4444", linewidth=2.6, zorder=5.5)
                    legend_handles.append(
                        mlines.Line2D([], [], color="#ef4444", linewidth=2.6, label=f"Sem Outorga — Matrícula Alvo ({len(sub_target)})")
                    )
                if not sub_neigh.empty:
                    sub_neigh.boundary.plot(ax=ax, color="#fb7185", linestyle="-.", linewidth=1.7, alpha=0.90, zorder=5.0)
                    legend_handles.append(
                        mlines.Line2D([], [], color="#fb7185", linestyle="-.", linewidth=1.7, label=f"Sem Outorga — Matrículas Vizinhas ({len(sub_neigh)})")
                    )
            else:
                sub.boundary.plot(ax=ax, color=color_hex, linewidth=2.1, zorder=5)
                legend_handles.append(
                    mlines.Line2D([], [], color=color_hex, linewidth=2.2, label=f"{label} ({len(sub)})")
                )

        # Rótulo NDVI compacto APENAS nos pivôs ATIVO_IRRIGANDO em FORTE_INDICIO_SEM_OUTORGA dentro da margem segura
        pad_x_safe = (view_maxx - view_minx) * 0.03
        pad_y_safe = (view_maxy - view_miny) * 0.03
        infr_at = piv_at_clip[piv_at_clip["status_auditoria"] == "FORTE_INDICIO_SEM_OUTORGA"]
        for row in infr_at.itertuples(index=False):
            ndvi_val = getattr(row, "ndvi_mean", np.nan)
            if not np.isfinite(ndvi_val):
                continue
            pt = row.geometry.representative_point()
            if not (view_minx + pad_x_safe <= pt.x <= view_maxx - pad_x_safe and view_miny + pad_y_safe <= pt.y <= view_maxy - pad_y_safe):
                continue
            is_row_focus = target_car_code is not None and str(getattr(row, "cod_imovel_car", "")) == target_car_code
            edge_c = "#ef4444" if is_row_focus else "#fb7185"
            ax.text(
                pt.x,
                pt.y,
                f"{ndvi_val:.2f}",
                color="#ffffff",
                fontsize=6.5,
                fontweight="bold",
                ha="center",
                va="center",
                bbox={"boxstyle": "round,pad=0.12", "facecolor": "#020617", "edgecolor": edge_c, "alpha": 0.78, "lw": 0.7},
                zorder=6,
            )

    ax.set_xlim(view_minx, view_maxx)
    ax.set_ylim(view_miny, view_maxy)
    ax.set_aspect("equal")

    # Caixa técnica compacta no canto superior esquerdo (zero colisão com Seta Norte à direita)
    info_text = (
        f"ESTUDO DE CASO PERICIAL — OTTOBACIA {target_cobacia}\n"
        f"Matrícula CAR (LGPD): {car_code_masked}\n"
        f"Município: {car_mun}  |  Área CAR: {car_area_ha:,.1f} ha\n"
        f"Pivôs Ativos na Seca: {car_n_at}  |  Outorgas no CAR: {car_q_out:,.1f} m³/h\n"
        f"Demanda Ativa Estimada (NDVI-Kc): {car_dem:,.1f} m³/h\n"
        f"Diagnóstico: Forte indício sem outorga vinculada à matrícula"
    )
    ax.text(
        0.02,
        0.98,
        info_text,
        transform=ax.transAxes,
        color=TEXT_LIGHT,
        fontsize=7.6,
        va="top",
        ha="left",
        family="monospace",
        bbox={"boxstyle": "round,pad=0.45", "facecolor": "#020617", "edgecolor": "#fde047", "alpha": 0.88, "lw": 1.1},
        zorder=15,
    )

    _add_metric_scalebar(ax, length_km=2.0, x_frac=0.03, y_frac=0.04)
    _add_north_arrow(ax, x_frac=0.955, y_frac=0.965)

    leg = ax.legend(
        handles=legend_handles,
        loc="lower right",
        frameon=True,
        facecolor="#020617",
        edgecolor=GRID_COLOR,
        framealpha=0.88,
        fontsize=8.0,
    )
    for txt in leg.get_texts():
        txt.set_color(TEXT_LIGHT)

    ax.set_title(
        f"Zoom Pericial Sentinel-2 L2A True Color (2025) + SICAR/CEFIR — Ottobacia {target_cobacia}\n"
        "Polígonos Vazados Revelando Lavoura Irrigada Ativa | Números Internos = NDVI Médio dos Pivôs Ativos",
        color=TEXT_LIGHT,
        fontsize=11.8,
        fontweight="bold",
        pad=14,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=300, bbox_inches="tight", facecolor=BG_DARK)
    plt.close(fig)
    LOGGER.info("Prancha 2 exportada (300 DPI) -> %s", output_path)
    return output_path


def generate_executive_maps(cfg: dict[str, Any]) -> list[Path]:
    """Gera automaticamente as duas pranchas cartográficas em 300 DPI na pasta ``assets/``."""
    crs_metric = str(cfg["project"]["crs_metric"])
    paths = cfg["paths"]
    audit_gpkg = Path(paths["audit_gpkg"])
    if not audit_gpkg.is_file():
        raise FileNotFoundError(
            f"GeoPackage de auditoria não encontrado em {audit_gpkg}. Execute --step analyze primeiro."
        )

    rgb_vrt = Path(paths.get("correntina_true_color_rgb_vrt", "data/interim/s2_infer/correntina_true_color_rgb.vrt"))
    if not rgb_vrt.is_file():
        rgb_vrt = Path(paths["inference_mosaic_vrt"])

    otto = _read_layer_if_exists(audit_gpkg, "ottobacias_balanco", crs_metric)
    pivots = _read_layer_if_exists(audit_gpkg, "pivos_auditados", crs_metric)
    outorgas = _read_layer_if_exists(audit_gpkg, "outorgas_irrigacao", crs_metric)
    imoveis_car = _read_layer_if_exists(audit_gpkg, "imoveis_car_auditados", crs_metric)

    assets_dir = Path("assets")
    plate1 = plot_basin_overview_plate(
        otto=otto,
        pivots=pivots,
        outorgas=outorgas,
        output_path=assets_dir / "01_bacia_corrente_overview.png",
    )
    plate2 = plot_sicar_case_zoom_plate(
        otto=otto,
        pivots=pivots,
        imoveis_car=imoveis_car,
        rgb_vrt_path=rgb_vrt,
        cfg=cfg,
        output_path=assets_dir / "02_case_audit_764629_sicar.png",
        target_cobacia="764629",
        margin_m=2200.0,
    )
    return [plate1, plate2]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gera pranchas cartográficas executivas (300 DPI) em assets/."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/project_config.yaml"),
        help="Caminho para configs/project_config.yaml.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = load_config(args.config)
    generate_executive_maps(cfg)


if __name__ == "__main__":
    main()
