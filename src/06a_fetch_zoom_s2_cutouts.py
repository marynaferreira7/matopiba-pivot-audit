"""Module 06a — Surgical Sentinel-2 L2A RGB Cutouts for Cartographic Zoom Plates.

Downloads ONLY the clean dry-season MGRS tiles covering the 4 zoom windows of
Plates 02–05 (2025) plus the 764267 hotspot of Plate 06 (2026) via AWS Earth
Search STAC (``offset = 0``, local HTTP download + ``Content-Length`` check,
zero ``/vsicurl/``), clips & reprojects to 3-band ``[B04, B03, B02]`` ``uint16``
GeoTIFFs in ``EPSG:31983`` (10 m), and builds local VRTs for ``06_generate_maps.py``.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import shutil
import subprocess
from typing import Any

import geopandas as gpd
import numpy as np
from pyproj import Transformer
from pystac_client import Client
import rasterio
from rasterio.warp import Resampling, calculate_default_transform, reproject
import requests
from rich.logging import RichHandler
from shapely.geometry import box
from tqdm import tqdm

CRS_METRIC = "EPSG:31983"
CRS_GEO = "EPSG:4326"
STAC_URL = "https://earth-search.aws.element84.com/v1"
STAC_COLLECTION = "sentinel-2-l2a"
RGB_BANDS = ("red", "green", "blue")  # B04, B03, B02


def _setup_logger() -> logging.Logger:
    logger = logging.getLogger("matopiba.s2_cutouts")
    if not logger.handlers:
        handler = RichHandler(rich_tracebacks=True, show_time=True, show_path=False)
        handler.setFormatter(logging.Formatter("%(message)s", datefmt="[%X]"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger


LOGGER = _setup_logger()


def _download_verified_cog(url: str, dest: Path, timeout_s: int = 120) -> Path:
    """Download full COG via HTTP streaming with Content-Length + rasterio.open validation."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size > 100_000:
        try:
            with rasterio.open(dest) as src:
                _ = src.width, src.height
            return dest
        except Exception:
            dest.unlink(missing_ok=True)

    tmp_path = dest.with_suffix(".tmp")
    with requests.get(url, stream=True, timeout=timeout_s) as resp:
        resp.raise_for_status()
        expected = int(resp.headers.get("Content-Length") or 0)
        with tmp_path.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=4 * 1024 * 1024):
                if chunk:
                    fh.write(chunk)
        if expected > 0 and tmp_path.stat().st_size != expected:
            tmp_path.unlink(missing_ok=True)
            raise IOError(f"Download incompleto ({tmp_path.stat().st_size} != {expected}): {url}")

    with rasterio.open(tmp_path) as src:
        if src.width < 10 or src.height < 10:
            raise ValueError(f"Raster inválido ({src.width}x{src.height}): {url}")

    tmp_path.replace(dest)
    return dest


def _compute_cutout_bounds_utm(audit_gpkg: Path, diff_gpkg: Path) -> list[dict[str, Any]]:
    """Compute exact EPSG:31983 bounding boxes for the zoom plates from audited vectors."""
    pivots = gpd.read_file(audit_gpkg, layer="pivos_auditados", engine="pyogrio").to_crs(CRS_METRIC)
    cars = gpd.read_file(audit_gpkg, layer="imoveis_car_auditados", engine="pyogrio").to_crs(CRS_METRIC)
    otto = gpd.read_file(audit_gpkg, layer="ottobacias_balanco", engine="pyogrio").to_crs(CRS_METRIC)
    outorgas = gpd.read_file(audit_gpkg, layer="outorgas_irrigacao", engine="pyogrio").to_crs(CRS_METRIC)

    targets: list[dict[str, Any]] = []

    # 1. Plate 02: Ottobacia 764629 target CAR + neighboring critical pivots (+3.5 km)
    p629 = pivots[(pivots["cobacia"].astype(str) == "764629") & (pivots["status_auditoria"] == "FORTE_INDICIO_SEM_OUTORGA")]
    cand_cars = set(p629["cod_imovel_car"].dropna().astype(str)) - {"SEM_CADASTRO_CAR", "NA", ""}
    car_sub = cars[cars["cod_imovel"].astype(str).isin(cand_cars)] if cand_cars else cars.iloc[:0]
    if not car_sub.empty:
        best_car = car_sub.sort_values("demanda_ativa_sem_outorga_m3_h", ascending=False).iloc[0]
        b = best_car.geometry.buffer(3500.0).bounds
    else:
        b = p629.geometry.union_all().buffer(3500.0).bounds
    targets.append({"name": "764629_plate02", "year": "2025", "date_range": "2025-06-01/2025-09-30", "bounds": b})

    # 2. Plate 03: Densest post-2021 native conversion hotspot (e.g., 764243 / cluster) (+3.5 km)
    p_conv = pivots[pivots["conversao_nativa_pos2021"].fillna(0).astype(int) == 1].copy()
    if not p_conv.empty:
        cents = [(g.centroid.x, g.centroid.y, float(a or 0.0)) for g, a in zip(p_conv.geometry, p_conv["area_ha"])]
        best_score = (-1, -1.0)
        best_cluster = cents[:1]
        for cx, cy, _ in cents:
            nbrs = [p for p in cents if (p[0] - cx) ** 2 + (p[1] - cy) ** 2 <= 3500.0**2]
            sc = (len(nbrs), sum(p[2] for p in nbrs))
            if sc > best_score:
                best_score = sc
                best_cluster = nbrs
        hcx = sum(p[0] for p in best_cluster) / len(best_cluster)
        hcy = sum(p[1] for p in best_cluster) / len(best_cluster)
        b_p3 = (hcx - 4500.0, hcy - 4500.0, hcx + 4500.0, hcy + 4500.0)
    else:
        p243 = pivots[pivots["cobacia"].astype(str) == "764243"]
        b_p3 = p243.geometry.union_all().buffer(3500.0).bounds
    targets.append({"name": "hotspot_plate03", "year": "2025", "date_range": "2025-06-01/2025-09-30", "bounds": b_p3})

    # 3. Plate 04: Ottobacia 764417 pivots (+3.5 km to cover 550m west shift & aspect fit)
    p417 = pivots[pivots["cobacia"].astype(str) == "764417"]
    b_p4 = p417.geometry.union_all().buffer(3500.0).bounds
    targets.append({"name": "764417_plate04", "year": "2025", "date_range": "2025-06-01/2025-09-30", "bounds": b_p4})

    # 4. Plate 05: Ottobacia 764952 pivots + outorgas vigentes intersecting 764952 (+5.0 km)
    p952 = pivots[pivots["cobacia"].astype(str) == "764952"]
    otto952 = otto[otto["cobacia"].astype(str) == "764952"]
    geoms_952 = [g for g in p952.geometry if g is not None and not g.is_empty]
    if not otto952.empty:
        otto952_geom = otto952.geometry.union_all()
        out952 = outorgas[outorgas.geometry.intersects(otto952_geom)]
        geoms_952.extend(g for g in out952.geometry if g is not None and not g.is_empty)
    if not geoms_952 and not otto952.empty:
        geoms_952 = [otto952.geometry.union_all()]
    b_p5 = gpd.GeoSeries(geoms_952, crs=CRS_METRIC).union_all().buffer(5000.0).bounds
    targets.append({"name": "764952_plate05", "year": "2025", "date_range": "2025-06-01/2025-09-30", "bounds": b_p5})

    # 5. Plate 06 (optional if temporal_diff_2025_2026.gpkg exists): 764267 hotspot (2026)
    if diff_gpkg.is_file():
        p_diff = gpd.read_file(diff_gpkg, layer="pivos_dinamica_2025_2026", engine="pyogrio").to_crs(CRS_METRIC)
        p267 = p_diff[(p_diff["cobacia"].astype(str) == "764267") & (p_diff["dinamica_2025_2026"].isin(["NOVO_2026", "REATIVADO_2026"]))]
        if not p267.empty:
            cents26 = [(g.centroid.x, g.centroid.y, max(float(d or 0.0), 0.0)) for g, d in zip(p267.geometry, p267["delta_demanda_m3_h"])]
            best_sc = (-1, -1.0)
            best_cl = cents26[:1]
            for cx, cy, _ in cents26:
                nbrs = [p for p in cents26 if (p[0] - cx) ** 2 + (p[1] - cy) ** 2 <= 4000.0**2]
                sc = (len(nbrs), sum(p[2] for p in nbrs))
                if sc > best_sc:
                    best_sc = sc
                    best_cl = nbrs
            cx6 = sum(p[0] for p in best_cl) / len(best_cl)
            cy6 = sum(p[1] for p in best_cl) / len(best_cl)
            b_p6 = (cx6 - 5000.0, cy6 - 5000.0, cx6 + 5000.0, cy6 + 5000.0)
            targets.append({"name": "764267_plate06", "year": "2026", "date_range": "2026-06-01/2026-09-30", "bounds": b_p6})

    return targets


def _mgrs_tile_key(item: Any) -> str:
    """Extract distinct MGRS tile identifier from Earth Search STAC item."""
    grid_code = item.properties.get("grid:code")
    if grid_code:
        return str(grid_code)
    parts = str(item.id).split("_")
    return parts[1] if len(parts) > 1 else str(item.id)


def _fetch_best_items_by_mgrs(
    client: Client,
    bbox_wgs84: tuple[float, float, float, float],
    date_range: str,
) -> list[Any]:
    """Select the cleanest Sentinel-2 L2A scene for EACH distinct MGRS tile intersecting bbox."""
    for max_cc in (5.0, 20.0, 45.0):
        search = client.search(
            collections=[STAC_COLLECTION],
            bbox=list(bbox_wgs84),
            datetime=date_range,
            query={"eo:cloud_cover": {"lt": max_cc}},
            max_items=60,
        )
        items = list(search.items())
        if not items:
            continue
        best_by_tile: dict[str, Any] = {}
        for it in items:
            tile_k = _mgrs_tile_key(it)
            cc = float(it.properties.get("eo:cloud_cover", 99.0))
            prev = best_by_tile.get(tile_k)
            if prev is None or (cc, it.id) < (float(prev.properties.get("eo:cloud_cover", 99.0)), prev.id):
                best_by_tile[tile_k] = it
        if best_by_tile:
            return [best_by_tile[k] for k in sorted(best_by_tile.keys())]
    raise RuntimeError(f"Nenhuma cena Sentinel-2 encontrada para {bbox_wgs84} em {date_range}.")


def _mosaic_reproject_rgb_cutout(
    tile_band_sets: list[list[Path]],
    out_tif: Path,
    bounds_utm: tuple[float, float, float, float],
    res_m: float = 10.0,
) -> Path:
    """Reproject & mosaic all MGRS tiles [B04, B03, B02] to EPSG:31983 (10m, uint16, nodata=0)."""
    out_tif.parent.mkdir(parents=True, exist_ok=True)
    minx, miny, maxx, maxy = bounds_utm
    minx = np.floor(minx / res_m) * res_m
    miny = np.floor(miny / res_m) * res_m
    maxx = np.ceil(maxx / res_m) * res_m
    maxy = np.ceil(maxy / res_m) * res_m
    width = max(1, int(round((maxx - minx) / res_m)))
    height = max(1, int(round((maxy - miny) / res_m)))
    dst_transform = rasterio.transform.from_bounds(minx, miny, maxx, maxy, width, height)

    dst_stack = np.zeros((3, height, width), dtype=np.uint16)
    for band_paths in tile_band_sets:
        tile_stack = np.zeros((3, height, width), dtype=np.uint16)
        for idx, bpath in enumerate(band_paths):
            with rasterio.open(bpath) as src:
                src_arr = src.read(1)
                reproject(
                    source=src_arr,
                    destination=tile_stack[idx],
                    src_transform=src.transform,
                    src_crs=src.crs,
                    src_nodata=0,
                    dst_transform=dst_transform,
                    dst_crs=CRS_METRIC,
                    dst_nodata=0,
                    resampling=Resampling.bilinear,
                )
        fill_mask = (dst_stack == 0) & (tile_stack > 0)
        dst_stack[fill_mask] = tile_stack[fill_mask]

    nodata_frac = float((dst_stack[0] == 0).sum()) / float(dst_stack[0].size)
    assert nodata_frac < 0.01, (
        f"Buraco NoData ({nodata_frac:.2%}) em {out_tif.name}; tiles insuficientes para cobrir 100% do bbox."
    )

    profile = {
        "driver": "GTiff",
        "height": height,
        "width": width,
        "count": 3,
        "dtype": "uint16",
        "crs": CRS_METRIC,
        "transform": dst_transform,
        "nodata": 0,
        "compress": "deflate",
        "tiled": True,
    }
    with rasterio.open(out_tif, "w", **profile) as dst:
        dst.write(dst_stack)
        dst.set_band_description(1, "B04_Red")
        dst.set_band_description(2, "B03_Green")
        dst.set_band_description(3, "B02_Blue")
    LOGGER.info("Recorte %s salvo (NoData=%.3f%% | %dx%d px)", out_tif.name, nodata_frac * 100.0, width, height)
    return out_tif


def main() -> None:
    parser = argparse.ArgumentParser(description="Surgical Sentinel-2 L2A RGB cutouts for Plates 02–06.")
    parser.add_argument("--audit-gpkg", type=Path, default=Path("data/outputs/correntina_pivot_audit.gpkg"))
    parser.add_argument("--diff-gpkg", type=Path, default=Path("data/outputs/temporal_diff_2025_2026.gpkg"))
    parser.add_argument("--keep-temp-tiles", action="store_true", help="Manter tiles completos temporários após recorte.")
    args = parser.parse_args()

    if not args.audit_gpkg.is_file():
        raise FileNotFoundError(f"GeoPackage auditado não encontrado: {args.audit_gpkg}")

    targets = _compute_cutout_bounds_utm(args.audit_gpkg, args.diff_gpkg)
    to_wgs84 = Transformer.from_crs(CRS_METRIC, CRS_GEO, always_xy=True)
    client = Client.open(STAC_URL)

    tmp_tile_dir = Path("data/interim/s2_infer/_tmp_cutout_tiles")
    cutouts_2025: list[Path] = []
    cutouts_2026: list[Path] = []

    for tgt in tqdm(targets, desc="Recortes cirúrgicos Sentinel-2", unit="janela"):
        minx, miny, maxx, maxy = tgt["bounds"]
        w, s = to_wgs84.transform(minx, miny)
        e, n = to_wgs84.transform(maxx, maxy)
        items = _fetch_best_items_by_mgrs(client, (w, s, e, n), tgt["date_range"])
        LOGGER.info(
            "Janela %s (%s): %d tile(s) MGRS -> %s",
            tgt["name"],
            tgt["year"],
            len(items),
            ", ".join(f"{it.id} ({float(it.properties.get('eo:cloud_cover', 0.0)):.1f}%)" for it in items),
        )

        tile_band_sets: list[list[Path]] = []
        for item in items:
            band_files: list[Path] = []
            for bname in RGB_BANDS:
                href = item.assets[bname].href
                dest_tile = tmp_tile_dir / f"{item.id}_{bname}.tif"
                band_files.append(_download_verified_cog(href, dest_tile))
            tile_band_sets.append(band_files)

        if tgt["year"] == "2025":
            out_tif = Path("data/interim/s2_infer/cutouts") / f"cutout_{tgt['name']}.tif"
            _mosaic_reproject_rgb_cutout(tile_band_sets, out_tif, tgt["bounds"])
            cutouts_2025.append(out_tif)
        else:
            out_tif = Path("data/interim/s2_infer_2026/cutouts") / f"cutout_{tgt['name']}.tif"
            _mosaic_reproject_rgb_cutout(tile_band_sets, out_tif, tgt["bounds"])
            cutouts_2026.append(out_tif)

    if cutouts_2025:
        vrt_2025 = Path("data/interim/s2_infer/correntina_true_color_rgb.vrt")
        vrt_2025.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["gdalbuildvrt", "-overwrite", "-srcnodata", "0", "-vrtnodata", "0", str(vrt_2025), *[str(p) for p in cutouts_2025]],
            check=True,
        )
        LOGGER.info("VRT 2025 montado: %s (%d recortes)", vrt_2025, len(cutouts_2025))

    if cutouts_2026:
        vrt_2026 = Path("data/interim/s2_infer_2026/correntina_2026_true_color_rgb.vrt")
        vrt_2026.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["gdalbuildvrt", "-overwrite", "-srcnodata", "0", "-vrtnodata", "0", str(vrt_2026), *[str(p) for p in cutouts_2026]],
            check=True,
        )
        LOGGER.info("VRT 2026 montado: %s (%d recortes)", vrt_2026, len(cutouts_2026))

    if not args.keep_temp_tiles and tmp_tile_dir.exists():
        shutil.rmtree(tmp_tile_dir)
        LOGGER.info("Tiles temporários removidos (%s).", tmp_tile_dir)


if __name__ == "__main__":
    main()
