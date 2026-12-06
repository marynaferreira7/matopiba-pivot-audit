"""Module 02 — Download-Once AWS Earth Search S2 (True Color RGB + NIR) & 1-Class 480px Grid Dataset.

Architecture:
1. Query AWS Earth Search STAC (``sentinel-2-l2a``) for the exact ANA reference year
   (``train_date_range = 2022-06-01/2022-09-30``) with ``eo:cloud_cover < 5%`` and select
   **1 cleanest scene per unique MGRS tile**.
2. Pure HTTP streaming download (``requests.get(..., stream=True)``, 8 MiB chunks,
   <= 3 concurrent downloads, skip existing files >= 10 MB) for ``B04`` (red), ``B03`` (green),
   ``B02`` (blue), and ``B08`` (nir — kept strictly for NDVI, never fed to YOLO).
3. Build local zero-copy GDAL VRTs in ``EPSG:31983`` @ 10m:
   - 4-band ``[B04, B03, B02, B08]`` VRT for chipping & NDVI guards.
   - 3-band True Color RGB VRT (``[B04, B03, B02]``) for direct QGIS inspection.
4. Deduplicate stacked ANA historical polygons via ``STRtree`` (never blind ``unary_union``),
   extract 640x640 Copernicus True Color RGB chips (clip ``[100, 2500]``, ``gamma=1.8``) along
   a regular 4800 m (480 px) grid with 1 geometric class (``0: pivot``).
5. Enforce pre-stretch NoData guards (tile <= 40%, polygon <= 30%) and a strict per-chip
   ``assert`` ensuring no two polygons in any ``.txt`` file overlap by ``> 20%``.
6. Sample 20% background tiles (``P95(NDVI) <= 0.38``), apply KMeans + GroupShuffleSplit,
   and save ``data/dataset_yolo/sanity_check_grid.jpg`` to verify 1:1 visual parity.
"""

from __future__ import annotations

import os

# Configure GDAL environment BEFORE importing rasterio / osgeo.gdal
os.environ["GDAL_HTTP_MULTIPLEX"] = "NO"
os.environ["GDAL_HTTP_VERSION"] = "1.1"
os.environ["GDAL_DISABLE_READDIR_ON_OPEN"] = "EMPTY_DIR"
os.environ["GDAL_HTTP_MAX_RETRY"] = "5"
os.environ["GDAL_HTTP_RETRY_DELAY"] = "2"
os.environ["VSI_CACHE"] = "TRUE"

import argparse
import importlib
import shutil
import warnings
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import geopandas as gpd
import matplotlib
import numpy as np
import pandas as pd
import pystac_client
import rasterio
import requests
import yaml
from osgeo import gdal
from PIL import Image
from rasterio.features import geometry_mask
from rasterio.windows import Window
from rasterio.windows import bounds as window_bounds
from rasterio.windows import transform as window_transform
from rich.console import Console
from rich.table import Table
from shapely.geometry import Point, Polygon, box
from shapely.geometry import shape as shapely_shape
from shapely.geometry.base import BaseGeometry
from sklearn.cluster import KMeans
from sklearn.model_selection import GroupShuffleSplit
from tqdm import tqdm

matplotlib.use("Agg")
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt

from src.utils.geo_io import (
    load_config,
    polygon_utm_to_yolo_norm,
    read_gpkg_layer,
    setup_rich_logging,
)
from src.utils.radiometry import (
    TrueColorConfig,
    build_true_color_from_stack,
)

gdal.UseExceptions()

LOGGER = setup_rich_logging("matopiba.dataset")
CONSOLE = Console()

warnings.filterwarnings("ignore", category=RuntimeWarning, message=r".*(All-NaN|Mean of empty) slice.*")

# Process-local rasterio handle for ProcessPoolExecutor workers
_WORKER_RASTER: rasterio.DatasetReader | None = None
_WORKER_RASTER_PATH: str | None = None


def _get_worker_raster(vrt_path: str) -> rasterio.DatasetReader:
    """Open and cache a local VRT handle per worker process."""
    global _WORKER_RASTER, _WORKER_RASTER_PATH
    if _WORKER_RASTER is None or _WORKER_RASTER.closed or _WORKER_RASTER_PATH != vrt_path:
        if _WORKER_RASTER is not None and not _WORKER_RASTER.closed:
            _WORKER_RASTER.close()
        _WORKER_RASTER = rasterio.open(vrt_path)
        _WORKER_RASTER_PATH = vrt_path
    return _WORKER_RASTER


@dataclass(slots=True)
class ChipRecord:
    """Metadata for a generated 640x640 True Color RGB chip."""

    tile_id: str
    image_path: Path
    label_path: Path
    utm_x: float
    utm_y: float
    n_pivots: int
    is_background: bool
    nodata_ratio: float


def _extract_mgrs_tile(item: Any) -> str:
    """Extract canonical MGRS tile code (e.g., ``23LMF``) from a STAC item."""
    props = item.properties or {}
    grid_code = str(props.get("grid:code", ""))
    if grid_code.startswith("MGRS-"):
        return grid_code.replace("MGRS-", "")
    if props.get("s2:mgrs_tile"):
        return str(props["s2:mgrs_tile"])
    if props.get("mgrs:utm_zone") and props.get("mgrs:latitude_band") and props.get("mgrs:grid_square"):
        return f"{props['mgrs:utm_zone']}{props['mgrs:latitude_band']}{props['mgrs:grid_square']}"
    return str(item.id)


def _resolve_earth_search_href(item: Any, band: str, asset_map: dict[str, str]) -> str:
    """Resolve asset HTTPS href on AWS Earth Search ``sentinel-2-l2a``."""
    preferred = asset_map.get(band, band)
    candidates = (preferred, preferred.lower(), band, band.lower())
    lower_keys = {k.lower(): k for k in item.assets.keys()}
    for cand in candidates:
        if cand in item.assets:
            return str(item.assets[cand].href)
        if cand.lower() in lower_keys:
            return str(item.assets[lower_keys[cand.lower()]].href)
    raise KeyError(f"Asset '{band}' (mapped='{preferred}') not found in STAC item {item.id}: {list(item.assets)}")


def select_best_scene_per_mgrs(
    stac_cfg: dict[str, Any],
    bbox_wgs84: list[float],
    footprint_wgs84: BaseGeometry | None = None,
    date_range_override: str | None = None,
) -> list[Any]:
    """Query AWS Earth Search STAC and pick exactly 1 cleanest scene per unique MGRS tile."""
    stac_url = str(stac_cfg.get("earth_search_url", "https://earth-search.aws.element84.com/v1"))
    collection = str(stac_cfg.get("earth_search_collection", "sentinel-2-l2a"))
    date_range = str(date_range_override or stac_cfg.get("train_date_range") or stac_cfg["date_range"])
    max_cloud = float(stac_cfg.get("max_cloud_cover", 5.0))
    fallback_cloud = float(stac_cfg.get("fallback_cloud_cover", 20.0))
    max_nodata_pct = float(stac_cfg.get("max_nodata_pct", 10.0))

    catalog = pystac_client.Client.open(stac_url)

    def _search(cloud_limit: float) -> list[Any]:
        LOGGER.info(
            "Searching STAC [cyan]%s[/cyan] (%s | %s | eo:cloud_cover < %.1f%%)...",
            stac_url,
            collection,
            date_range,
            cloud_limit,
        )
        search = catalog.search(
            collections=[collection],
            bbox=bbox_wgs84,
            datetime=date_range,
            query={"eo:cloud_cover": {"lt": cloud_limit}},
        )
        return list(search.items())

    raw_items = _search(max_cloud)
    if not raw_items and fallback_cloud > max_cloud:
        LOGGER.warning("0 items with cloud < %.1f%%; retrying with < %.1f%%...", max_cloud, fallback_cloud)
        raw_items = _search(fallback_cloud)

    if not raw_items:
        raise RuntimeError(
            f"No Sentinel-2 scenes found on {stac_url} for bbox={bbox_wgs84}, dates={date_range}."
        )

    by_tile: dict[str, list[tuple[float, float, float, Any]]] = {}
    for it in raw_items:
        inter_area = 0.0
        if footprint_wgs84 is not None and it.geometry is not None:
            it_geom = shapely_shape(it.geometry)
            if not it_geom.intersects(footprint_wgs84):
                continue
            inter_area = float(it_geom.intersection(footprint_wgs84).area)
        tile_id = _extract_mgrs_tile(it)
        props = it.properties or {}
        cc = float(props.get("eo:cloud_cover", 100.0))
        nodata_pct = float(props.get("s2:nodata_pixel_percentage", 0.0))
        # Prioritize lowest nodata (fuller orbit swath covering the basin) combined with lowest cloud cover
        combined_score = nodata_pct + (2.0 * cc)
        by_tile.setdefault(tile_id, []).append((-inter_area, combined_score, nodata_pct, cc, it))

    selected: list[Any] = []
    for tile_id in sorted(by_tile.keys()):
        candidates = sorted(by_tile[tile_id], key=lambda x: (x[1], x[0], x[2], x[3]))
        _, _, best_nodata, best_cc, best_item = candidates[0]
        selected.append(best_item)
        LOGGER.info(
            "  Tile [bold green]%s[/bold green]: selected %s (nodata=%.2f%%, cloud=%.2f%%, from %d candidates)",
            tile_id,
            best_item.id,
            best_nodata,
            best_cc,
            len(candidates),
        )

    if not selected:
        raise RuntimeError("No MGRS tiles intersected the target footprint.")
    LOGGER.info(
        "Reduced [yellow]%d[/yellow] STAC items -> [bold green]%d[/bold green] unique MGRS scenes.",
        len(raw_items),
        len(selected),
    )
    return selected


def _is_valid_geotiff(tif_path: Path, min_valid_bytes: int) -> bool:
    """Verify file exists, exceeds sanity byte floor, and opens cleanly in rasterio."""
    if not tif_path.is_file() or tif_path.stat().st_size < min_valid_bytes:
        return False
    try:
        with rasterio.open(tif_path) as src:
            return src.count >= 1 and src.width > 0 and src.height > 0
    except Exception:
        return False


def _download_single_band_tif(
    href: str,
    dest_path: Path,
    min_valid_bytes: int,
    chunk_bytes: int,
    timeout_s: int,
    retries: int,
    position: int,
) -> Path:
    """Download a single GeoTIFF via pure HTTP streaming with Content-Length + rasterio integrity checks."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if _is_valid_geotiff(dest_path, min_valid_bytes):
        LOGGER.info("Cache hit (valid GeoTIFF): skipping %s", dest_path.name)
        return dest_path

    tmp_path = dest_path.with_suffix(".tif.part")
    last_exc: Exception | None = None

    for attempt in range(1, retries + 1):
        try:
            with requests.get(href, stream=True, timeout=timeout_s) as resp:
                resp.raise_for_status()
                expected_bytes = int(resp.headers.get("Content-Length", 0))
                downloaded_bytes = 0
                with (
                    tmp_path.open("wb") as fh,
                    tqdm(
                        total=expected_bytes if expected_bytes > 0 else None,
                        unit="B",
                        unit_scale=True,
                        unit_divisor=1024,
                        desc=dest_path.name,
                        position=position,
                        leave=False,
                    ) as pbar,
                ):
                    for chunk in resp.iter_content(chunk_size=chunk_bytes):
                        if chunk:
                            fh.write(chunk)
                            n_chunk = len(chunk)
                            downloaded_bytes += n_chunk
                            pbar.update(n_chunk)

            if expected_bytes > 0 and downloaded_bytes != expected_bytes:
                raise IOError(
                    f"Incomplete download for {dest_path.name}: got {downloaded_bytes} bytes, expected {expected_bytes}."
                )
            if downloaded_bytes < min_valid_bytes:
                raise IOError(
                    f"Downloaded file {dest_path.name} failed sanity size floor ({downloaded_bytes} < {min_valid_bytes} bytes)."
                )
            if not _is_valid_geotiff(tmp_path, min_valid_bytes):
                raise IOError(f"Downloaded file {dest_path.name} is not a valid readable GeoTIFF.")

            tmp_path.replace(dest_path)
            return dest_path
        except Exception as exc:
            last_exc = exc
            if tmp_path.exists():
                tmp_path.unlink()
            LOGGER.warning("Download attempt %d/%d failed for %s: %s", attempt, retries, dest_path.name, exc)

    raise RuntimeError(f"Failed downloading {dest_path.name} after {retries} attempts: {last_exc}")


def download_mgrs_bands_to_ssd(
    selected_items: list[Any],
    raw_dir: Path,
    stac_cfg: dict[str, Any],
) -> dict[str, dict[str, Path]]:
    """Download B04, B03, B02 (True Color RGB) and B08 (NIR) GeoTIFFs using <= 3 HTTP threads."""
    bands = list(stac_cfg.get("bands", ["B04", "B03", "B02", "B08"]))
    asset_map = dict(
        stac_cfg.get("asset_map", {"B04": "red", "B03": "green", "B02": "blue", "B08": "nir"})
    )
    max_workers = min(3, int(stac_cfg.get("max_download_workers", 3)))
    min_bytes = int(stac_cfg.get("min_valid_file_bytes", 500_000))
    chunk_bytes = int(stac_cfg.get("download_chunk_bytes", 8 * 1024 * 1024))
    timeout_s = int(stac_cfg.get("download_timeout_s", 120))
    retries = int(stac_cfg.get("download_retries", 4))

    raw_dir.mkdir(parents=True, exist_ok=True)
    tasks: list[tuple[str, str, str, Path]] = []
    tile_files: dict[str, dict[str, Path]] = {}

    for item in selected_items:
        tile_id = _extract_mgrs_tile(item)
        tile_files[tile_id] = {}
        for band in bands:
            href = _resolve_earth_search_href(item, band, asset_map)
            dest = raw_dir / f"{tile_id}_{band}.tif"
            tile_files[tile_id][band] = dest
            tasks.append((tile_id, band, href, dest))

    LOGGER.info(
        "Syncing %d band GeoTIFFs (%d MGRS tiles, bands=%s) in [cyan]%s[/cyan] (max_workers=%d)...",
        len(tasks),
        len(tile_files),
        bands,
        raw_dir,
        max_workers,
    )
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [
            pool.submit(
                _download_single_band_tif,
                href,
                dest,
                min_bytes,
                chunk_bytes,
                timeout_s,
                retries,
                idx % max_workers,
            )
            for idx, (_, _, href, dest) in enumerate(tasks)
        ]
        for fut in as_completed(futures):
            fut.result()

    return tile_files


def build_local_vrt_mosaic(
    tile_files: dict[str, dict[str, Path]],
    output_vrt: Path,
    target_crs: str = "EPSG:31983",
    resolution_m: float = 10.0,
    bands: tuple[str, ...] = ("B04", "B03", "B02", "B08"),
    tag: str = "rgbnir",
) -> Path:
    """Build a zero-copy local GDAL VRT mosaic in ``EPSG:31983`` @ 10m from local TIFs only."""
    output_vrt.parent.mkdir(parents=True, exist_ok=True)
    warped_vrts: list[str] = []

    for tile_id in sorted(tile_files.keys()):
        band_paths = [str(tile_files[tile_id][b].resolve()) for b in bands]
        stack_vrt = output_vrt.parent / f"{tile_id}_{tag}_stack_native.vrt"
        warped_vrt = output_vrt.parent / f"{tile_id}_{tag}_{target_crs.replace(':', '_')}_10m.vrt"

        ds_stack = gdal.BuildVRT(str(stack_vrt), band_paths, separate=True)
        if ds_stack is None:
            raise RuntimeError(f"gdal.BuildVRT failed for {tile_id}: {band_paths}")
        ds_stack.FlushCache()
        ds_stack = None

        ds_warp = gdal.Warp(
            str(warped_vrt),
            str(stack_vrt),
            format="VRT",
            dstSRS=target_crs,
            xRes=resolution_m,
            yRes=resolution_m,
            resampleAlg="bilinear",
            srcNodata=0,
            dstNodata=0,
        )
        if ds_warp is None:
            raise RuntimeError(f"gdal.Warp (VRT) failed for {stack_vrt}")
        ds_warp.FlushCache()
        ds_warp = None
        warped_vrts.append(str(warped_vrt.resolve()))

    ds_mosaic = gdal.BuildVRT(str(output_vrt), warped_vrts, srcNodata=0, VRTNodata=0)
    if ds_mosaic is None:
        raise RuntimeError(f"Final gdal.BuildVRT mosaic failed: {output_vrt}")
    ds_mosaic.FlushCache()
    ds_mosaic = None
    LOGGER.info("Built local NVMe VRT (%s) -> [cyan]%s[/cyan] (%d MGRS tiles)", tag, output_vrt, len(warped_vrts))
    return output_vrt


def ensure_local_s2_vrt(
    cfg: dict[str, Any],
    bbox_wgs84: list[float],
    output_vrt: Path,
    footprint_utm: BaseGeometry | None = None,
    overwrite_vrt: bool = False,
    date_range_override: str | None = None,
    raw_dir_override: Path | None = None,
    true_color_rgb_vrt: Path | None = None,
) -> Path:
    """Download-Once + Local 4-band RGB+NIR VRT (+ optional 3-band QGIS True Color RGB VRT)."""
    need_rgb_vrt = true_color_rgb_vrt is not None and (overwrite_vrt or not true_color_rgb_vrt.is_file())
    if output_vrt.is_file() and not overwrite_vrt and not need_rgb_vrt:
        LOGGER.info("Reusing existing local S2 VRT mosaic: [cyan]%s[/cyan]", output_vrt)
        return output_vrt

    crs_metric = str(cfg["project"]["crs_metric"])
    stac_cfg = cfg["stac"]
    raw_dir = raw_dir_override or Path(cfg["paths"].get("s2_train_dir", "data/interim/s2_train"))
    bands = tuple(stac_cfg.get("bands", ["B04", "B03", "B02", "B08"]))
    rgb_bands = tuple(stac_cfg.get("rgb_bands", ["B04", "B03", "B02"]))
    res_m = float(stac_cfg.get("resolution_m", 10.0))

    footprint_wgs84: BaseGeometry | None = None
    if footprint_utm is not None and not footprint_utm.is_empty:
        fp_gdf = gpd.GeoDataFrame(geometry=[footprint_utm], crs=crs_metric).to_crs("EPSG:4326")
        footprint_wgs84 = fp_gdf.geometry.iloc[0]

    selected_items = select_best_scene_per_mgrs(
        stac_cfg=stac_cfg,
        bbox_wgs84=bbox_wgs84,
        footprint_wgs84=footprint_wgs84,
        date_range_override=date_range_override,
    )
    tile_files = download_mgrs_bands_to_ssd(
        selected_items=selected_items,
        raw_dir=raw_dir,
        stac_cfg=stac_cfg,
    )

    if true_color_rgb_vrt is not None:
        build_local_vrt_mosaic(
            tile_files=tile_files,
            output_vrt=true_color_rgb_vrt,
            target_crs=crs_metric,
            resolution_m=res_m,
            bands=rgb_bands,
            tag="rgb",
        )

    return build_local_vrt_mosaic(
        tile_files=tile_files,
        output_vrt=output_vrt,
        target_crs=crs_metric,
        resolution_m=res_m,
        bands=bands,
        tag="rgbnir",
    )


def _compute_raw_nodata_mask(rgb_stack_chw: np.ndarray, nodata_value: float = 0.0) -> np.ndarray:
    """Compute boolean NoData mask directly on pre-stretch raw ``(3, H, W)`` RGB bands."""
    r = rgb_stack_chw[0].astype(np.float32, copy=False)
    g = rgb_stack_chw[1].astype(np.float32, copy=False)
    b = rgb_stack_chw[2].astype(np.float32, copy=False)
    nd = np.float32(nodata_value)
    return (~np.isfinite(r)) | (~np.isfinite(g)) | (~np.isfinite(b)) | ((r == nd) & (g == nd) & (b == nd))


def _assert_no_overlapping_tile_polygons(
    polys: list[Polygon],
    max_overlap_ratio: float,
    tile_id: str,
) -> None:
    """Strict invariant: no two polygons exported to a YOLO .txt may overlap by > max_overlap_ratio."""
    n = len(polys)
    for i in range(n):
        ai = float(polys[i].area)
        if ai <= 0.0:
            continue
        for j in range(i + 1, n):
            if not polys[i].intersects(polys[j]):
                continue
            aj = float(polys[j].area)
            min_a = min(ai, aj)
            if min_a <= 0.0:
                continue
            ratio = float(polys[i].intersection(polys[j]).area) / min_a
            assert ratio <= max_overlap_ratio, (
                f"Overlap invariant violated in {tile_id}: polygons {i} & {j} overlap by "
                f"{ratio:.3f} (> {max_overlap_ratio:.2f}). Run deduplication on pivots_ana!"
            )


def _extract_grid_chip_worker(args: tuple[Any, ...]) -> ChipRecord | None:
    """ProcessPool worker: cut a 640x640 True Color RGB chip, enforce NoData + overlap assert, write class 0 labels."""
    (
        idx,
        col_off,
        row_off,
        vrt_path_str,
        raster_transform,
        pivot_wkbs,
        tile_size,
        tc_config,
        min_pivot_area_ha,
        min_polygon_area_px,
        max_tile_nodata_ratio,
        max_polygon_nodata_ratio,
        max_label_overlap_ratio,
        simplify_tol_m,
        staging_img_dir_str,
        staging_lbl_dir_str,
    ) = args
    from shapely import from_wkb

    ds = _get_worker_raster(vrt_path_str)
    win = Window(col_off=col_off, row_off=row_off, width=tile_size, height=tile_size)
    # Read bands 1, 2, 3 -> [B04 (R), B03 (G), B02 (B)]
    rgb_stack = ds.read([1, 2, 3], window=win)
    if rgb_stack.shape != (3, tile_size, tile_size):
        return None

    # Guard 1: Reject entire tile if raw pre-stretch NoData exceeds 40%
    raw_nodata = _compute_raw_nodata_mask(rgb_stack, nodata_value=tc_config.nodata_value)
    tile_nodata_ratio = float(raw_nodata.mean())
    if tile_nodata_ratio > max_tile_nodata_ratio:
        return None

    rgb_uint8 = build_true_color_from_stack(rgb_stack, tc_config)
    minx, miny, maxx, maxy = window_bounds(win, raster_transform)
    tile_box = box(minx, miny, maxx, maxy)
    w_transform = window_transform(win, raster_transform)

    min_area_m2 = min_pivot_area_ha * 10_000.0
    valid_clipped: list[Polygon] = []

    for wkb_bytes in pivot_wkbs:
        geom = from_wkb(wkb_bytes)
        clipped = geom.intersection(tile_box)
        if clipped.is_empty or clipped.area < min_area_m2:
            continue

        # Guard 2: Reject individual pivot label if > 30% of its internal chip pixels are raw NoData
        poly_inside = geometry_mask(
            [clipped],
            out_shape=(tile_size, tile_size),
            transform=w_transform,
            invert=True,
            all_touched=False,
        )
        if not np.any(poly_inside):
            continue
        if float(raw_nodata[poly_inside].mean()) > max_polygon_nodata_ratio:
            continue

        parts = list(clipped.geoms) if clipped.geom_type == "MultiPolygon" else [clipped]
        for part in parts:
            if isinstance(part, Polygon) and not part.is_empty and part.area >= min_area_m2:
                valid_clipped.append(part)

    if not valid_clipped:
        return None

    # Keep largest polygons first and drop any residual clipped pair overlapping > max_label_overlap_ratio
    valid_clipped.sort(key=lambda p: p.area, reverse=True)
    clean_tile_polys: list[Polygon] = []
    for cand in valid_clipped:
        duplicate = False
        for kept in clean_tile_polys:
            if cand.intersects(kept):
                min_a = min(cand.area, kept.area)
                if min_a > 0.0 and (cand.intersection(kept).area / min_a) > max_label_overlap_ratio:
                    duplicate = True
                    break
        if not duplicate:
            clean_tile_polys.append(cand)

    tile_id = f"grid_{idx:05d}_c{col_off}_r{row_off}"

    # Strict requirement: assert ZERO polygon pairs in this .txt exceed 20% overlap
    _assert_no_overlapping_tile_polygons(clean_tile_polys, max_overlap_ratio=max_label_overlap_ratio, tile_id=tile_id)

    yolo_lines: list[str] = []
    for poly in clean_tile_polys:
        rings = polygon_utm_to_yolo_norm(
            poly,
            transform=w_transform,
            width=tile_size,
            height=tile_size,
            simplify_tolerance_m=simplify_tol_m,
            min_area_px=min_polygon_area_px,
        )
        for ring in rings:
            coords_str = " ".join(f"{v:.6f}" for v in ring)
            yolo_lines.append(f"0 {coords_str}")

    if not yolo_lines:
        return None

    img_path = Path(staging_img_dir_str) / f"{tile_id}.png"
    lbl_path = Path(staging_lbl_dir_str) / f"{tile_id}.txt"

    Image.fromarray(rgb_uint8, mode="RGB").save(img_path, format="PNG", compress_level=1)
    lbl_path.write_text("\n".join(yolo_lines) + "\n", encoding="utf-8")

    return ChipRecord(
        tile_id=tile_id,
        image_path=img_path,
        label_path=lbl_path,
        utm_x=0.5 * (minx + maxx),
        utm_y=0.5 * (miny + maxy),
        n_pivots=len(yolo_lines),
        is_background=False,
        nodata_ratio=tile_nodata_ratio,
    )


def sample_background_chips(
    target_count: int,
    vrt_path: Path,
    all_pivots_gdf: gpd.GeoDataFrame,
    inner_study_geom: BaseGeometry,
    tile_size: int,
    grid_stride_px: int,
    tc_config: TrueColorConfig,
    max_tile_nodata_ratio: float,
    max_bg_ndvi_p95: float,
    staging_img_dir: Path,
    staging_lbl_dir: Path,
    seed: int,
) -> list[ChipRecord]:
    """Sample 640x640 True Color negative tiles with zero pivot intersections & P95(NDVI) <= 0.38 guard."""
    if target_count <= 0:
        return []

    rng = np.random.default_rng(seed)
    records: list[ChipRecord] = []
    seen_windows: set[tuple[int, int]] = set()
    max_attempts = max(target_count * 80, 5000)

    with rasterio.open(vrt_path) as ds:
        max_col = ds.width - tile_size
        max_row = ds.height - tile_size
        has_nir = ds.count >= 4
        if max_col <= 0 or max_row <= 0:
            LOGGER.warning("Local VRT smaller than %dx%d; cannot sample background tiles.", tile_size, tile_size)
            return []

        step = max(160, grid_stride_px // 2)
        with tqdm(total=target_count, desc="Background RGB samples (20% NVMe)", unit="chip") as pbar:
            attempts = 0
            while len(records) < target_count and attempts < max_attempts:
                attempts += 1
                col_off = min(int(rng.integers(0, max_col // step + 1)) * step, max_col)
                row_off = min(int(rng.integers(0, max_row // step + 1)) * step, max_row)
                key = (col_off, row_off)
                if key in seen_windows:
                    continue
                seen_windows.add(key)

                win = Window(col_off=col_off, row_off=row_off, width=tile_size, height=tile_size)
                minx, miny, maxx, maxy = window_bounds(win, ds.transform)
                tile_box = box(minx, miny, maxx, maxy)

                if not tile_box.intersects(inner_study_geom):
                    continue
                if len(all_pivots_gdf.sindex.query(tile_box, predicate="intersects")) > 0:
                    continue

                band_ids = [1, 2, 3, 4] if has_nir else [1, 2, 3]
                stack = ds.read(band_ids, window=win)
                if stack.shape[1:] != (tile_size, tile_size):
                    continue

                raw_nodata = _compute_raw_nodata_mask(stack[:3], nodata_value=tc_config.nodata_value)
                nd_ratio = float(raw_nodata.mean())
                if nd_ratio > max_tile_nodata_ratio:
                    continue

                # Anti-false-negative guard using physical NIR (band 4) & Red (band 1)
                if has_nir:
                    valid_px = ~raw_nodata
                    if np.any(valid_px):
                        b08_f = stack[3][valid_px].astype(np.float32)
                        b04_f = stack[0][valid_px].astype(np.float32)
                        ndvi_vals = (b08_f - b04_f) / (b08_f + b04_f + 1e-6)
                        if float(np.percentile(ndvi_vals, 95)) > max_bg_ndvi_p95:
                            continue

                rgb_uint8 = build_true_color_from_stack(stack[:3], tc_config)
                tile_id = f"bg_{len(records):05d}_c{col_off}_r{row_off}"
                img_path = staging_img_dir / f"{tile_id}.png"
                lbl_path = staging_lbl_dir / f"{tile_id}.txt"

                Image.fromarray(rgb_uint8, mode="RGB").save(img_path, format="PNG", compress_level=1)
                lbl_path.write_text("", encoding="utf-8")

                records.append(
                    ChipRecord(
                        tile_id=tile_id,
                        image_path=img_path,
                        label_path=lbl_path,
                        utm_x=0.5 * (minx + maxx),
                        utm_y=0.5 * (miny + maxy),
                        n_pivots=0,
                        is_background=True,
                        nodata_ratio=nd_ratio,
                    )
                )
                pbar.update(1)

    if len(records) < target_count:
        LOGGER.warning("Sampled %d/%d background tiles after %d attempts.", len(records), target_count, max_attempts)
    return records


def perform_spatial_split_and_export(
    records: list[ChipRecord],
    dataset_dir: Path,
    dataset_yaml: Path,
    class_names: dict[int, str],
    n_clusters: int,
    val_size: float,
    random_state: int,
) -> pd.DataFrame:
    """Assign spatial KMeans clusters, split via GroupShuffleSplit, and write 1-class YOLOv11 data.yaml."""
    if len(records) < 2:
        raise RuntimeError(f"Insufficient chips ({len(records)}) to perform spatial train/val split.")

    meta_df = pd.DataFrame(
        [
            {
                "tile_id": r.tile_id,
                "image_path": str(r.image_path),
                "label_path": str(r.label_path),
                "utm_x": r.utm_x,
                "utm_y": r.utm_y,
                "n_pivots": r.n_pivots,
                "is_background": r.is_background,
                "nodata_ratio": round(r.nodata_ratio, 4),
            }
            for r in records
        ]
    )

    coords = meta_df[["utm_x", "utm_y"]].to_numpy(dtype=np.float64)
    effective_clusters = min(n_clusters, max(2, len(meta_df)))
    kmeans = KMeans(n_clusters=effective_clusters, random_state=random_state, n_init="auto")
    meta_df["spatial_cluster"] = kmeans.fit_predict(coords)

    splitter = GroupShuffleSplit(n_splits=1, test_size=val_size, random_state=random_state)
    _, val_idx = next(splitter.split(meta_df, groups=meta_df["spatial_cluster"]))

    meta_df["split"] = "train"
    meta_df.iloc[val_idx, meta_df.columns.get_loc("split")] = "val"

    for split in ("train", "val"):
        for sub in ("images", "labels"):
            target_dir = dataset_dir / sub / split
            if target_dir.exists():
                shutil.rmtree(target_dir)
            target_dir.mkdir(parents=True, exist_ok=True)

    final_img_paths: list[str] = []
    final_lbl_paths: list[str] = []
    for row in tqdm(meta_df.itertuples(index=False), total=len(meta_df), desc="Organizing splits", unit="chip"):
        split = row.split
        dst_img = dataset_dir / "images" / split / Path(row.image_path).name
        dst_lbl = dataset_dir / "labels" / split / Path(row.label_path).name
        shutil.move(row.image_path, str(dst_img))
        shutil.move(row.label_path, str(dst_lbl))
        final_img_paths.append(str(dst_img))
        final_lbl_paths.append(str(dst_lbl))

    meta_df["final_image_path"] = final_img_paths
    meta_df["final_label_path"] = final_lbl_paths

    staging_dir = dataset_dir / "_staging"
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)

    yaml_payload = {
        "path": str(dataset_dir.resolve()),
        "train": "images/train",
        "val": "images/val",
        "names": {int(k): str(v) for k, v in class_names.items()},
    }
    dataset_yaml.parent.mkdir(parents=True, exist_ok=True)
    with dataset_yaml.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(yaml_payload, fh, sort_keys=False, allow_unicode=True)

    meta_out = dataset_dir / "tile_metadata.parquet"
    meta_df.drop(columns=["image_path", "label_path", "final_image_path", "final_label_path"]).to_parquet(
        meta_out, index=False
    )
    LOGGER.info("Wrote 1-class True Color RGB dataset YAML -> [cyan]%s[/cyan]", dataset_yaml)
    return meta_df


def generate_border_sanity_preview(
    meta_df: pd.DataFrame,
    basin_boundary_geom: BaseGeometry,
    output_paths: list[Path],
    seed: int = 42,
    n_tiles: int = 8,
    priority_tile_prefixes: list[str] | None = None,
) -> None:
    """Plot 8 True Color RGB tiles with deduplicated class 0 ('pivot') cyan contours for 1:1 visual audit."""
    pos_df = meta_df[~meta_df["is_background"]].copy()
    if pos_df.empty:
        LOGGER.warning("No positive chips available to generate sanity_check_grid.jpg.")
        return

    boundary_line = basin_boundary_geom.boundary
    pos_df["_edge_dist"] = [
        float(Point(x, y).distance(boundary_line))
        for x, y in zip(pos_df["utm_x"], pos_df["utm_y"], strict=True)
    ]

    pinned_rows: list[pd.DataFrame] = []
    pinned_ids: set[str] = set()
    for pref in priority_tile_prefixes or []:
        matches = pos_df[pos_df["tile_id"].astype(str).str.startswith(str(pref))]
        if not matches.empty:
            row_m = matches.iloc[[0]]
            tid = str(row_m["tile_id"].iloc[0])
            if tid not in pinned_ids:
                pinned_rows.append(row_m)
                pinned_ids.add(tid)

    rem_df = pos_df[~pos_df["tile_id"].isin(pinned_ids)].sort_values("_edge_dist", ascending=True)
    need = max(0, n_tiles - len(pinned_rows))
    border_pool = rem_df.head(max(need * 3, 20))
    rng = np.random.default_rng(seed)
    fill_n = min(need, len(border_pool))
    fill_df = (
        border_pool.iloc[sorted(rng.choice(len(border_pool), size=fill_n, replace=False))]
        if fill_n > 0
        else rem_df.iloc[:0]
    )

    selected = pd.concat([*pinned_rows, fill_df], ignore_index=True) if pinned_rows else fill_df
    sample_n = len(selected)

    ncols = 4
    nrows = int(np.ceil(sample_n / ncols))
    fig, axes = plt.subplots(nrows, ncols, figsize=(20, 5.2 * nrows), facecolor="#0F172A")
    axes_flat = np.atleast_1d(axes).ravel()

    for ax, row in zip(axes_flat, selected.itertuples(index=False), strict=False):
        img = np.asarray(Image.open(row.final_image_path))
        h, w = img.shape[:2]
        ax.imshow(img)

        n_drawn = 0
        lbl_path = Path(row.final_label_path)
        if lbl_path.is_file():
            for line in lbl_path.read_text(encoding="utf-8").splitlines():
                parts = line.strip().split()
                if len(parts) < 7:
                    continue
                coords = np.asarray([float(v) for v in parts[1:]], dtype=np.float32).reshape(-1, 2)
                xs = np.append(coords[:, 0] * w, coords[0, 0] * w)
                ys = np.append(coords[:, 1] * h, coords[0, 1] * h)
                ax.plot(xs, ys, color="#00FFFF", linewidth=1.6, alpha=0.95)
                n_drawn += 1

        ax.set_title(
            f"{row.tile_id} ({row.split})\npivots={n_drawn} (1:1 dedup) | nd={row.nodata_ratio:.0%}",
            color="white",
            fontsize=9.5,
            pad=5,
        )
        ax.axis("off")

    for ax in axes_flat[sample_n:]:
        ax.axis("off")

    legend_handles = [
        mpatches.Patch(
            edgecolor="#00FFFF",
            facecolor="none",
            linewidth=2.0,
            label="Classe 0: pivot (RGB True Color Copernicus gamma 1.8 | Deduplicado <= 20% overlap)",
        ),
    ]
    fig.legend(
        handles=legend_handles,
        loc="upper center",
        ncol=1,
        frameon=True,
        facecolor="#1E293B",
        edgecolor="#475569",
        labelcolor="white",
        fontsize=11,
        bbox_to_anchor=(0.5, 0.995),
    )
    fig.suptitle(
        "Sanity Check RGB True Color — 8 Tiles de Borda (Contagem 1:1 vs Pivôs Visíveis)",
        color="white",
        fontsize=13,
        fontweight="bold",
        y=0.96,
    )
    plt.tight_layout(rect=(0.0, 0.0, 1.0, 0.92))

    for out_p in output_paths:
        out_p.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_p, dpi=180, facecolor=fig.get_facecolor(), bbox_inches="tight")
        LOGGER.info("Saved RGB sanity check grid -> [bold cyan]%s[/bold cyan]", out_p)

    plt.close(fig)


def run_build_dataset(
    config_path: Path,
    mosaic_override: Path | None = None,
    overwrite_mosaic: bool = False,
    max_positives: int | None = None,
) -> Path:
    """Execute Download-Once RGB+NIR STAC -> Local VRT -> 1-Class 480px Grid -> Spatial Split -> QC Grid."""
    cfg = load_config(config_path)
    crs_metric: str = cfg["project"]["crs_metric"]
    seed = int(cfg["project"].get("seed", 42))
    paths = cfg["paths"]
    ds_cfg = cfg["dataset"]
    tc_config = TrueColorConfig.from_config(cfg)

    raw_gpkg = Path(paths["raw_gpkg"])
    all_pivots_gdf = read_gpkg_layer(raw_gpkg, layer="pivots_ana", target_crs=crs_metric)
    if all_pivots_gdf.empty:
        raise RuntimeError(f"Layer 'pivots_ana' in {raw_gpkg} is empty. Run `pixi run ingest-pivots` first.")

    # Defense-in-depth spatial overlap deduplication (also runs in 01_ingest_vectors.py)
    mod_ingest = importlib.import_module("src.01_ingest_vectors")
    max_label_overlap = float(ds_cfg.get("max_label_overlap_ratio", 0.20))
    all_pivots_gdf = mod_ingest.deduplicate_overlapping_pivots(
        all_pivots_gdf, overlap_threshold=max_label_overlap
    )

    use_train_bbox = bool(ds_cfg.get("use_training_bbox", True))
    inner_layer = "training_boundary" if use_train_bbox else "aoi_boundary"
    try:
        inner_gdf = read_gpkg_layer(raw_gpkg, layer=inner_layer, target_crs=crs_metric)
        inner_study_geom = inner_gdf.geometry.union_all()
    except Exception:
        inner_study_geom = all_pivots_gdf.geometry.union_all()

    try:
        aoi_gdf = read_gpkg_layer(raw_gpkg, layer="aoi_boundary", target_crs=crs_metric)
        basin_boundary_geom = aoi_gdf.geometry.union_all()
    except Exception:
        basin_boundary_geom = inner_study_geom

    bbox_wgs84 = cfg["aoi"]["training_bbox_wgs84"] if use_train_bbox else cfg["aoi"]["bbox_wgs84"]

    # 1. Download-Once (B04, B03, B02 + B08) in ANA 2022 year + Local RGB+NIR & True-Color RGB VRTs
    train_date_range = str(cfg["stac"].get("train_date_range") or cfg["stac"]["date_range"])
    s2_train_dir = Path(paths.get("s2_train_dir", "data/interim/s2_train"))
    vrt_path = mosaic_override or Path(paths["training_mosaic_vrt"])
    train_rgb_vrt = Path(paths.get("training_true_color_vrt", "data/interim/s2_train/train_true_color_rgb.vrt"))
    vrt_path = ensure_local_s2_vrt(
        cfg=cfg,
        bbox_wgs84=bbox_wgs84,
        output_vrt=vrt_path,
        footprint_utm=all_pivots_gdf.geometry.union_all(),
        overwrite_vrt=overwrite_mosaic,
        date_range_override=train_date_range,
        raw_dir_override=s2_train_dir,
        true_color_rgb_vrt=train_rgb_vrt,
    )

    with rasterio.open(vrt_path) as src:
        r_width, r_height = src.width, src.height
        r_transform = src.transform
        mosaic_poly = box(*src.bounds)

    all_pivots_gdf = all_pivots_gdf[all_pivots_gdf.geometry.intersects(mosaic_poly)].reset_index(drop=True)
    if all_pivots_gdf.empty:
        raise RuntimeError("No ANA pivot polygons intersect the local Sentinel-2 VRT extent.")

    _ = all_pivots_gdf.sindex

    # 2. Regular 4800 m (480 px) grid extraction in True Color RGB (1 class: 0=pivot)
    dataset_dir = Path(paths["dataset_dir"])
    staging_img_dir = dataset_dir / "_staging" / "images"
    staging_lbl_dir = dataset_dir / "_staging" / "labels"
    if (dataset_dir / "_staging").exists():
        shutil.rmtree(dataset_dir / "_staging")
    staging_img_dir.mkdir(parents=True, exist_ok=True)
    staging_lbl_dir.mkdir(parents=True, exist_ok=True)

    tile_size = int(ds_cfg.get("tile_size_px", 640))
    grid_stride_px = int(ds_cfg.get("grid_stride_px", 480))
    min_area_ha = float(ds_cfg.get("min_pivot_area_ha", 2.0))
    min_area_px = float(ds_cfg.get("min_polygon_area_px", 200.0))
    max_tile_nodata = float(ds_cfg.get("max_tile_nodata_ratio", 0.40))
    max_poly_nodata = float(ds_cfg.get("max_polygon_nodata_ratio", 0.30))
    simplify_tol_m = float(ds_cfg.get("simplify_tolerance_m", 5.0))
    max_workers = int(ds_cfg.get("max_workers", 12))

    vrt_str = str(vrt_path.resolve())
    all_wkbs = [g.wkb for g in all_pivots_gdf.geometry]

    col_offsets = list(range(0, max(1, r_width - tile_size + 1), grid_stride_px))
    row_offsets = list(range(0, max(1, r_height - tile_size + 1), grid_stride_px))

    worker_tasks: list[tuple[Any, ...]] = []
    grid_idx = 0
    for row_off in row_offsets:
        for col_off in col_offsets:
            win = Window(col_off=col_off, row_off=row_off, width=tile_size, height=tile_size)
            minx, miny, maxx, maxy = window_bounds(win, r_transform)
            tile_box = box(minx, miny, maxx, maxy)
            if not tile_box.intersects(inner_study_geom):
                continue
            cand_idx = all_pivots_gdf.sindex.query(tile_box, predicate="intersects")
            if len(cand_idx) == 0:
                continue
            worker_tasks.append(
                (
                    grid_idx,
                    col_off,
                    row_off,
                    vrt_str,
                    r_transform,
                    [all_wkbs[int(i)] for i in cand_idx],
                    tile_size,
                    tc_config,
                    min_area_ha,
                    min_area_px,
                    max_tile_nodata,
                    max_poly_nodata,
                    max_label_overlap,
                    simplify_tol_m,
                    str(staging_img_dir),
                    str(staging_lbl_dir),
                )
            )
            grid_idx += 1

    if max_positives is not None and max_positives < len(worker_tasks):
        rng = np.random.default_rng(seed)
        chosen = sorted(rng.choice(len(worker_tasks), size=max_positives, replace=False).tolist())
        worker_tasks = [worker_tasks[i] for i in chosen]

    LOGGER.info(
        "Extracting %d True-Color RGB %dx%d chips (stride=%d px, 1 class 'pivot') across %d CPU workers...",
        len(worker_tasks),
        tile_size,
        tile_size,
        grid_stride_px,
        max_workers,
    )
    positive_records: list[ChipRecord] = []
    with ProcessPoolExecutor(max_workers=max_workers) as pool:
        for rec in tqdm(
            pool.map(_extract_grid_chip_worker, worker_tasks, chunksize=8),
            total=len(worker_tasks),
            desc="RGB 640x640 chips (480px stride)",
            unit="chip",
        ):
            if rec is not None:
                positive_records.append(rec)

    if not positive_records:
        raise RuntimeError("No valid positive RGB chips were generated from local VRT.")

    # 3. Sample 20% background tiles (zero ANA intersection + physical NIR/Red NDVI P95 <= 0.38)
    bg_ratio = float(ds_cfg.get("background_ratio", 0.20))
    max_bg_ndvi_p95 = float(ds_cfg.get("max_background_ndvi_p95", 0.38))
    n_bg_target = int(round(len(positive_records) * bg_ratio / max(1e-6, 1.0 - bg_ratio)))
    bg_records = sample_background_chips(
        target_count=n_bg_target,
        vrt_path=vrt_path,
        all_pivots_gdf=all_pivots_gdf,
        inner_study_geom=inner_study_geom,
        tile_size=tile_size,
        grid_stride_px=grid_stride_px,
        tc_config=tc_config,
        max_tile_nodata_ratio=max_tile_nodata,
        max_bg_ndvi_p95=max_bg_ndvi_p95,
        staging_img_dir=staging_img_dir,
        staging_lbl_dir=staging_lbl_dir,
        seed=seed,
    )

    all_records = positive_records + bg_records

    # 4. Anti-leakage KMeans + GroupShuffleSplit
    split_cfg = ds_cfg["spatial_split"]
    dataset_yaml = Path(paths["dataset_yaml"])
    meta_df = perform_spatial_split_and_export(
        records=all_records,
        dataset_dir=dataset_dir,
        dataset_yaml=dataset_yaml,
        class_names=ds_cfg.get("class_names", {0: "pivot"}),
        n_clusters=int(split_cfg.get("n_clusters", 10)),
        val_size=float(split_cfg.get("val_size", 0.20)),
        random_state=int(split_cfg.get("random_state", seed)),
    )

    # 5. Visual sanity check preview (8 border True Color RGB tiles with 1:1 pivot count)
    preview_primary = Path(paths.get("sanity_check_grid", "data/dataset_yolo/sanity_check_grid.jpg"))
    preview_secondary = dataset_dir / "sanity_check_grid.jpg"
    preview_paths = (
        [preview_primary]
        if preview_primary.resolve() == preview_secondary.resolve()
        else [preview_primary, preview_secondary]
    )
    generate_border_sanity_preview(
        meta_df=meta_df,
        basin_boundary_geom=basin_boundary_geom,
        output_paths=preview_paths,
        seed=seed,
        n_tiles=8,
        priority_tile_prefixes=ds_cfg.get("preview_tile_ids", ["grid_00342", "grid_00340", "grid_00357"]),
    )

    summary = Table(title=f"YOLOv11-seg True Color RGB Dataset (1 Class) -> {dataset_dir}", show_lines=True)
    summary.add_column("Split", style="cyan")
    summary.add_column("Total Chips", justify="right", style="bold green")
    summary.add_column("Pos Chips", justify="right")
    summary.add_column("Bg Chips", justify="right")
    summary.add_column("0: pivot (dedup)", justify="right", style="cyan")
    summary.add_column("Avg Pivots/Pos", justify="right")
    summary.add_column("Spatial Clusters", justify="right", style="magenta")

    for split_name in ("train", "val"):
        sub = meta_df[meta_df["split"] == split_name]
        n_tot = len(sub)
        n_bg = int(sub["is_background"].sum())
        n_pos = n_tot - n_bg
        n_piv = int(sub["n_pivots"].sum())
        summary.add_row(
            split_name,
            str(n_tot),
            str(n_pos),
            str(n_bg),
            str(n_piv),
            f"{n_piv / max(1, n_pos):.1f}",
            str(sorted(sub["spatial_cluster"].unique().tolist())),
        )

    CONSOLE.print(summary)
    return dataset_yaml


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download-Once AWS Earth Search S2 (True Color RGB + NIR) + 1-Class YOLOv11-seg dataset builder."
    )
    parser.add_argument("--config", type=Path, default=Path("configs/project_config.yaml"))
    parser.add_argument("--mosaic-path", type=Path, default=None)
    parser.add_argument("--overwrite-mosaic", action="store_true")
    parser.add_argument("--max-positives", type=int, default=None)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    run_build_dataset(
        config_path=args.config,
        mosaic_override=args.mosaic_path,
        overwrite_mosaic=args.overwrite_mosaic,
        max_positives=args.max_positives,
    )


if __name__ == "__main__":
    main()
