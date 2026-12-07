"""Module 07 — Interannual Temporal Diff (Seca 2025 vs. Seca 2026).

Cross-references 2026 audited center pivots against the 2025 baseline via
``shapely.STRtree`` (best ``IoU >= 0.25`` matching), classifies operational
dynamics (``NOVO_2026``, ``REATIVADO_2026``, ``DESATIVADO_POUSIO``,
``PERSISTENTE_ATIVO``, ``PERSISTENTE_POUSIO``), computes Ottobacia Level 6
deltas, and exports GeoPackage + CSV + Rich summary tables.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table
from shapely import STRtree
from tqdm import tqdm

CRS_METRIC = "EPSG:31983"

DINAMICA_ORDER = (
    "NOVO_2026",
    "REATIVADO_2026",
    "PERSISTENTE_ATIVO",
    "DESATIVADO_POUSIO",
    "PERSISTENTE_POUSIO",
)


def _setup_logger(level: str = "INFO") -> logging.Logger:
    logger = logging.getLogger("matopiba.temporal_diff")
    if not logger.handlers:
        handler = RichHandler(rich_tracebacks=True, show_time=True, show_path=False)
        handler.setFormatter(logging.Formatter("%(message)s", datefmt="[%X]"))
        logger.addHandler(handler)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False
    return logger


LOGGER = _setup_logger()
CONSOLE = Console()


def _is_active(status_op: object) -> bool:
    return str(status_op or "").strip().upper() in ("ATIVO_IRRIGANDO", "ATIVO")


def _fmt_br(val: float, decimals: int = 1) -> str:
    if pd.isna(val):
        return "-"
    s = f"{float(val):,.{decimals}f}"
    return s.replace(",", "_").replace(".", ",").replace("_", ".")


def _fmt_signed_br(val: float, decimals: int = 1) -> str:
    if pd.isna(val):
        return "-"
    sign = "+" if float(val) > 0 else ""
    return f"{sign}{_fmt_br(float(val), decimals)}"


def compute_pivot_temporal_diff(
    pivos_2025: gpd.GeoDataFrame,
    pivos_2026: gpd.GeoDataFrame,
    iou_threshold: float = 0.25,
) -> gpd.GeoDataFrame:
    """Match 2026 pivots against 2025 baseline via STRtree (max IoU >= threshold)."""
    p25 = pivos_2025.to_crs(CRS_METRIC).reset_index(drop=True)
    p26 = pivos_2026.to_crs(CRS_METRIC).reset_index(drop=True)

    geoms_25 = list(p25.geometry.values)
    tree_25 = STRtree(geoms_25) if geoms_25 else None

    st_op_25 = p25["status_operacional"].tolist() if "status_operacional" in p25.columns else [""] * len(p25)
    st_aud_25 = p25["status_auditoria"].tolist() if "status_auditoria" in p25.columns else ["NA"] * len(p25)
    ndvi_25 = pd.to_numeric(p25["ndvi_mean"], errors="coerce").to_numpy() if "ndvi_mean" in p25.columns else np.full(len(p25), np.nan)
    dem_25 = (
        pd.to_numeric(p25["demanda_estimada_m3_h"], errors="coerce").fillna(0.0).to_numpy()
        if "demanda_estimada_m3_h" in p25.columns
        else np.zeros(len(p25), dtype=float)
    )

    dinamica_list: list[str] = []
    iou_max_list: list[float] = []
    ndvi_25_matched: list[float] = []
    delta_ndvi_list: list[float] = []
    dem_25_matched: list[float] = []
    delta_dem_list: list[float] = []
    st_op_25_matched: list[str] = []
    st_aud_25_matched: list[str] = []
    st_aud_26_list: list[str] = []

    for row in tqdm(
        p26.itertuples(index=False),
        total=len(p26),
        desc="Matching pivôs 2026 vs. 2025 (STRtree)",
        unit="pivô",
    ):
        g26 = row.geometry
        act26 = _is_active(getattr(row, "status_operacional", ""))
        ndvi26_val = float(getattr(row, "ndvi_mean", np.nan)) if pd.notna(getattr(row, "ndvi_mean", np.nan)) else np.nan
        dem26_val = float(getattr(row, "demanda_estimada_m3_h", 0.0) or 0.0)
        aud26_val = str(getattr(row, "status_auditoria", "NA") or "NA")

        best_idx = -1
        best_iou = 0.0
        if tree_25 is not None and g26 is not None and not g26.is_empty:
            cand_idxs = tree_25.query(g26, predicate="intersects")
            for idx in cand_idxs:
                g25 = geoms_25[int(idx)]
                if g25 is None or g25.is_empty:
                    continue
                inter = g26.intersection(g25).area
                if inter <= 0.0:
                    continue
                union = g26.area + g25.area - inter
                iou = inter / union if union > 0.0 else 0.0
                if iou > best_iou:
                    best_iou = iou
                    best_idx = int(idx)

        if best_idx < 0 or best_iou < iou_threshold:
            dinamica_list.append("NOVO_2026")
            iou_max_list.append(round(best_iou, 4))
            ndvi_25_matched.append(np.nan)
            delta_ndvi_list.append(np.nan)
            dem_25_matched.append(0.0)
            delta_dem_list.append(round(dem26_val, 3))
            st_op_25_matched.append("NAO_EXISTIA")
            st_aud_25_matched.append("NAO_EXISTIA")
            st_aud_26_list.append(aud26_val)
        else:
            act25 = _is_active(st_op_25[best_idx])
            if not act25 and act26:
                din = "REATIVADO_2026"
            elif act25 and not act26:
                din = "DESATIVADO_POUSIO"
            elif act25 and act26:
                din = "PERSISTENTE_ATIVO"
            else:
                din = "PERSISTENTE_POUSIO"

            n25 = float(ndvi_25[best_idx]) if pd.notna(ndvi_25[best_idx]) else np.nan
            d25 = float(dem_25[best_idx])
            d_ndvi = (ndvi26_val - n25) if (pd.notna(ndvi26_val) and pd.notna(n25)) else np.nan
            d_dem = dem26_val - d25

            dinamica_list.append(din)
            iou_max_list.append(round(best_iou, 4))
            ndvi_25_matched.append(round(n25, 4) if pd.notna(n25) else np.nan)
            delta_ndvi_list.append(round(d_ndvi, 4) if pd.notna(d_ndvi) else np.nan)
            dem_25_matched.append(round(d25, 3))
            delta_dem_list.append(round(d_dem, 3))
            st_op_25_matched.append(str(st_op_25[best_idx] or "NA"))
            st_aud_25_matched.append(str(st_aud_25[best_idx] or "NA"))
            st_aud_26_list.append(aud26_val)

    out = p26.copy()
    out["dinamica_2025_2026"] = dinamica_list
    out["iou_2025_max"] = iou_max_list
    out["ndvi_mean_2025"] = ndvi_25_matched
    out["delta_ndvi_mean"] = delta_ndvi_list
    out["demanda_2025_m3_h"] = dem_25_matched
    out["delta_demanda_m3_h"] = delta_dem_list
    out["status_operacional_2025"] = st_op_25_matched
    out["status_auditoria_2025"] = st_aud_25_matched
    out["status_auditoria_2026"] = st_aud_26_list

    assert len(out) == len(p26), f"Invariante 1:1 violada ({len(out)} != {len(p26)})"
    return out


def compute_ottobacia_temporal_diff(
    otto_2025: gpd.GeoDataFrame,
    otto_2026: gpd.GeoDataFrame,
    pivos_diff: gpd.GeoDataFrame,
) -> gpd.GeoDataFrame:
    """Compute Level-6 Ottobacia interannual deltas (2025 -> 2026)."""
    o25 = otto_2025.to_crs(CRS_METRIC).copy()
    o26 = otto_2026.to_crs(CRS_METRIC).copy()
    o25["cobacia"] = o25["cobacia"].astype(str)
    o26["cobacia"] = o26["cobacia"].astype(str)

    cols_25 = [
        "cobacia",
        "total_pivos",
        "pivos_ativos",
        "demanda_estimada_m3_h",
        "vazao_outorgada_m3_h",
        "balanco_hidrico_m3_h",
    ]
    avail_25 = [c for c in cols_25 if c in o25.columns]
    df_25 = o25[avail_25].drop_duplicates(subset=["cobacia"]).rename(
        columns={
            "total_pivos": "pivos_total_2025",
            "pivos_ativos": "pivos_ativos_2025",
            "demanda_estimada_m3_h": "demanda_2025_m3_h",
            "vazao_outorgada_m3_h": "vazao_outorgada_2025_m3_h",
            "balanco_hidrico_m3_h": "balanco_2025_m3_h",
        }
    )

    merged = o26.merge(df_25, on="cobacia", how="left")

    # Count new 2026 / reactivated / deactivated pivots per Ottobacia
    if "cobacia" in pivos_diff.columns:
        p_cob = pivos_diff.copy()
        p_cob["cobacia"] = p_cob["cobacia"].astype(str)
        novos_map = p_cob[p_cob["dinamica_2025_2026"] == "NOVO_2026"].groupby("cobacia").size()
        reat_map = p_cob[p_cob["dinamica_2025_2026"] == "REATIVADO_2026"].groupby("cobacia").size()
        desat_map = p_cob[p_cob["dinamica_2025_2026"] == "DESATIVADO_POUSIO"].groupby("cobacia").size()
        merged["delta_novos_2026"] = merged["cobacia"].map(novos_map).fillna(0).astype(int)
        merged["reativados_2026"] = merged["cobacia"].map(reat_map).fillna(0).astype(int)
        merged["desativados_pousio_2026"] = merged["cobacia"].map(desat_map).fillna(0).astype(int)
    else:
        merged["delta_novos_2026"] = 0
        merged["reativados_2026"] = 0
        merged["desativados_pousio_2026"] = 0

    merged["pivos_total_2025"] = pd.to_numeric(merged.get("pivos_total_2025", 0), errors="coerce").fillna(0).astype(int)
    merged["pivos_total_2026"] = pd.to_numeric(merged.get("total_pivos", 0), errors="coerce").fillna(0).astype(int)
    merged["delta_pivos_total"] = merged["pivos_total_2026"] - merged["pivos_total_2025"]

    merged["pivos_ativos_2025"] = pd.to_numeric(merged.get("pivos_ativos_2025", 0), errors="coerce").fillna(0).astype(int)
    merged["pivos_ativos_2026"] = pd.to_numeric(merged.get("pivos_ativos", 0), errors="coerce").fillna(0).astype(int)
    merged["delta_pivos_ativos"] = merged["pivos_ativos_2026"] - merged["pivos_ativos_2025"]

    merged["demanda_2025_m3_h"] = pd.to_numeric(merged.get("demanda_2025_m3_h", 0.0), errors="coerce").fillna(0.0)
    merged["demanda_2026_m3_h"] = pd.to_numeric(merged.get("demanda_estimada_m3_h", 0.0), errors="coerce").fillna(0.0)
    merged["delta_demanda_m3_h"] = (merged["demanda_2026_m3_h"] - merged["demanda_2025_m3_h"]).round(2)

    merged["balanco_2025_m3_h"] = pd.to_numeric(merged.get("balanco_2025_m3_h", 0.0), errors="coerce").fillna(0.0)
    merged["balanco_2026_m3_h"] = pd.to_numeric(merged.get("balanco_hidrico_m3_h", 0.0), errors="coerce").fillna(0.0)
    merged["delta_balanco_m3_h"] = (merged["balanco_2026_m3_h"] - merged["balanco_2025_m3_h"]).round(2)

    assert len(merged) == len(o26), f"Invariante 1:1 Ottobacias violada ({len(merged)} != {len(o26)})"
    return gpd.GeoDataFrame(merged, geometry="geometry", crs=CRS_METRIC)


def print_rich_summary(pivos_diff: gpd.GeoDataFrame, otto_diff: gpd.GeoDataFrame) -> None:
    """Print Rich summary tables for pivot dynamics and Top 10 demand growth Ottobacias."""
    tbl_dyn = Table(title="DINÂMICA INTERANUAL DE PIVÔS (SECA 2025 → SECA 2026)", show_lines=True)
    tbl_dyn.add_column("Classe (dinamica_2025_2026)", style="bold")
    tbl_dyn.add_column("Pivôs", justify="right")
    tbl_dyn.add_column("Área 2026 (ha)", justify="right")
    tbl_dyn.add_column("Demanda 2026 (m³/h)", justify="right")
    tbl_dyn.add_column("Δ Demanda 25→26 (m³/h)", justify="right")

    style_map = {
        "NOVO_2026": "bold magenta",
        "REATIVADO_2026": "bold yellow",
        "PERSISTENTE_ATIVO": "green",
        "DESATIVADO_POUSIO": "cyan",
        "PERSISTENTE_POUSIO": "dim",
    }

    for cls in DINAMICA_ORDER:
        sub = pivos_diff[pivos_diff["dinamica_2025_2026"] == cls]
        n_cls = len(sub)
        area_cls = float(pd.to_numeric(sub["area_ha"], errors="coerce").fillna(0.0).sum()) if "area_ha" in sub.columns else 0.0
        dem26_cls = float(pd.to_numeric(sub["demanda_estimada_m3_h"], errors="coerce").fillna(0.0).sum())
        ddem_cls = float(pd.to_numeric(sub["delta_demanda_m3_h"], errors="coerce").fillna(0.0).sum())
        tbl_dyn.add_row(
            f"[{style_map.get(cls, 'white')}]{cls}[/]",
            f"{n_cls:,}".replace(",", "."),
            _fmt_br(area_cls, 1),
            _fmt_br(dem26_cls, 1),
            _fmt_signed_br(ddem_cls, 1),
        )

    tot_area = float(pd.to_numeric(pivos_diff["area_ha"], errors="coerce").fillna(0.0).sum()) if "area_ha" in pivos_diff.columns else 0.0
    tot_dem26 = float(pd.to_numeric(pivos_diff["demanda_estimada_m3_h"], errors="coerce").fillna(0.0).sum())
    tot_ddem = float(pd.to_numeric(pivos_diff["delta_demanda_m3_h"], errors="coerce").fillna(0.0).sum())
    tbl_dyn.add_row(
        "[bold white]TOTAL (2026)[/]",
        f"[bold]{len(pivos_diff):,}[/]".replace(",", "."),
        f"[bold]{_fmt_br(tot_area, 1)}[/]",
        f"[bold]{_fmt_br(tot_dem26, 1)}[/]",
        f"[bold]{_fmt_signed_br(tot_ddem, 1)}[/]",
    )
    CONSOLE.print(tbl_dyn)

    top10 = otto_diff.sort_values("delta_demanda_m3_h", ascending=False).head(10)
    tbl_top = Table(title="TOP 10 OTTOBACIAS (NÍVEL 6) — MAIOR AUMENTO DE PROCURA HÍDRICA (2025 → 2026)", show_lines=True)
    tbl_top.add_column("Cobacia", style="bold cyan")
    tbl_top.add_column("N4", justify="center")
    tbl_top.add_column("Δ Pivôs", justify="right")
    tbl_top.add_column("Δ Ativos", justify="right")
    tbl_top.add_column("Novos 26", justify="right")
    tbl_top.add_column("Dem. 2025 (m³/h)", justify="right")
    tbl_top.add_column("Dem. 2026 (m³/h)", justify="right")
    tbl_top.add_column("Δ Demanda (m³/h)", justify="right", style="bold red")
    tbl_top.add_column("Δ Balanço (m³/h)", justify="right")

    for r in top10.itertuples(index=False):
        tbl_top.add_row(
            str(r.cobacia),
            str(getattr(r, "cobacia_n4", str(r.cobacia)[:4])),
            f"{int(r.delta_pivos_total):+d}",
            f"{int(r.delta_pivos_ativos):+d}",
            str(int(r.delta_novos_2026)),
            _fmt_br(float(r.demanda_2025_m3_h), 1),
            _fmt_br(float(r.demanda_2026_m3_h), 1),
            _fmt_signed_br(float(r.delta_demanda_m3_h), 1),
            _fmt_signed_br(float(r.delta_balanco_m3_h), 1),
        )
    CONSOLE.print(tbl_top)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Comparativo interanual Seca 2025 vs. Seca 2026 na Bacia do Rio Corrente (BHO 764)."
    )
    parser.add_argument(
        "--baseline-gpkg",
        type=Path,
        default=Path("data/outputs/baseline_2025/correntina_pivot_audit.gpkg"),
        help="GeoPackage baseline da Seca 2025.",
    )
    parser.add_argument(
        "--campaign-gpkg",
        type=Path,
        default=Path("data/outputs/campaign_2026/correntina_pivot_audit_2026.gpkg"),
        help="GeoPackage da campanha Seca 2026.",
    )
    parser.add_argument(
        "--out-gpkg",
        type=Path,
        default=Path("data/outputs/temporal_diff_2025_2026.gpkg"),
        help="GeoPackage de saída com pivos_dinamica_2025_2026 e ottobacias_delta_2025_2026.",
    )
    parser.add_argument(
        "--out-csv",
        type=Path,
        default=Path("data/outputs/temporal_diff_ottobacias_2025_2026.csv"),
        help="CSV de saída com variação por Ottobacia Nível 6.",
    )
    parser.add_argument(
        "--iou-threshold",
        type=float,
        default=0.25,
        help="Limiar mínimo de IoU para pareamento de pivôs 2026 vs. 2025 (padrão: 0.25).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    if not args.baseline_gpkg.is_file():
        raise FileNotFoundError(f"Baseline 2025 não encontrado: {args.baseline_gpkg}")
    if not args.campaign_gpkg.is_file():
        raise FileNotFoundError(f"Campanha 2026 não encontrada: {args.campaign_gpkg}")

    LOGGER.info("Carregando Baseline 2025: %s", args.baseline_gpkg)
    pivos_2025 = gpd.read_file(args.baseline_gpkg, layer="pivos_auditados", engine="pyogrio")
    otto_2025 = gpd.read_file(args.baseline_gpkg, layer="ottobacias_balanco", engine="pyogrio")

    LOGGER.info("Carregando Campanha 2026: %s", args.campaign_gpkg)
    pivos_2026 = gpd.read_file(args.campaign_gpkg, layer="pivos_auditados", engine="pyogrio")
    otto_2026 = gpd.read_file(args.campaign_gpkg, layer="ottobacias_balanco", engine="pyogrio")

    LOGGER.info(
        "Pivôs carregados: 2025=%d | 2026=%d | Ottobacias: 2025=%d | 2026=%d",
        len(pivos_2025),
        len(pivos_2026),
        len(otto_2025),
        len(otto_2026),
    )

    pivos_diff = compute_pivot_temporal_diff(pivos_2025, pivos_2026, iou_threshold=args.iou_threshold)
    otto_diff = compute_ottobacia_temporal_diff(otto_2025, otto_2026, pivos_diff)

    args.out_gpkg.parent.mkdir(parents=True, exist_ok=True)
    if args.out_gpkg.exists():
        args.out_gpkg.unlink()
    pivos_diff.to_file(args.out_gpkg, layer="pivos_dinamica_2025_2026", driver="GPKG", engine="pyogrio")
    otto_diff.to_file(args.out_gpkg, layer="ottobacias_delta_2025_2026", driver="GPKG", engine="pyogrio", mode="a")
    LOGGER.info("GeoPackage temporal exportado: %s", args.out_gpkg)

    args.out_csv.parent.mkdir(parents=True, exist_ok=True)
    csv_cols = [c for c in otto_diff.columns if c != "geometry"]
    otto_diff[csv_cols].sort_values("delta_demanda_m3_h", ascending=False).to_csv(args.out_csv, index=False)
    LOGGER.info("CSV temporal por Ottobacia exportado: %s", args.out_csv)

    print_rich_summary(pivos_diff, otto_diff)


if __name__ == "__main__":
    main()
