"""Cloud-Native Sentinel-2 L2A Dry-Season Mosaic Engine (shared by dataset & inference).

Incorporates production optimizations proven on Linux/GDAL + i7-13700HX:
1. Anti-hang GDAL/CURL/VSI configuration (HTTP/2 parallel multirange on AWS S2 C1,
   VSI cache, ``GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR``, extension filtering).
2. MGRS granule overlap pruning per solar day (drops <1% slivers & redundant overlaps).
3. SCL-First 20 m cloud probing in parallel threads with early stopping once
   ``>= 99.5%`` of the block has ``>= 3`` clear observations (5x-10x less bandwidth).
4. Sentinel-2 Processing Baseline >= 4.0 radiometric offset harmonization
   (``reflectance = DN * scale + offset`` -> harmonized ``uint16 [1..10000]``, ``0=nodata``).
5. Native-window COG reads + local RAM reprojection (zero slow remote ``WarpedVRT``).
6. Memory-safe ``4096x4096`` streaming block GeoTIFF writing + ``bottleneck.nanmedian``
   + pyramidal COG overviews ``[2, 4, 8, 16]`` for instant QGIS visualization.
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import time
import warnings
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# Configure GDAL/CURL defaults before opening remote COGs
GDAL_CURL_ENV: dict[str, str] = {
    "AWS_NO_SIGN_REQUEST": "YES",
    "GDAL_HTTP_TIMEOUT": "15",
    "GDAL_HTTP_CONNECTTIMEOUT": "10",
    "GDAL_HTTP_MAX_RETRY": "8",
    "GDAL_HTTP_RETRY_DELAY": "2",
    "GDAL_HTTP_VERSION": "1.1",
    "GDAL_HTTP_RETRY_CODES": "429,500,502,503,504",
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "VSI_CACHE": "TRUE",
    "VSI_CACHE_SIZE": "268435456",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.tiff",
}
GDAL_AWS_S2_ENV: dict[str, str] = {
    **GDAL_CURL_ENV,
    "GDAL_HTTP_VERSION": "2",
    "GDAL_HTTP_MULTIPLEX": "YES",
    "GDAL_HTTP_MULTIRANGE": "PARALLEL",
    "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
}
for _k, _v in GDAL_CURL_ENV.items():
    os.environ.setdefault(_k, _v)

import numpy as np
import planetary_computer as pc
import pystac_client
import rasterio
from affine import Affine
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.errors import NotGeoreferencedWarning
from rasterio.warp import reproject as rio_reproject
from rasterio.warp import transform_bounds as rio_transform_bounds
from rasterio.windows import Window
from rasterio.windows import from_bounds as window_from_bounds
from rich.console import Console
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)
from shapely.geometry import box
from shapely.geometry import shape as shapely_shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from src.utils.geo_io import build_cog_overviews, setup_rich_logging

try:
    import bottleneck as bn

    _HAS_BOTTLENECK = True
except ImportError:
    bn = None
    _HAS_BOTTLENECK = False

LOGGER = setup_rich_logging("matopiba.stac")
CONSOLE = Console()

# Thread-safe warning suppression for repetitive rasterio/NumPy 2.x messages
warnings.filterwarnings(
    "ignore",
    message=r"Setting the shape on a NumPy array has been deprecated.*",
    category=DeprecationWarning,
)
warnings.filterwarnings("ignore", category=NotGeoreferencedWarning)
warnings.filterwarnings("ignore", category=RuntimeWarning, message=r".*(All-NaN|Mean of empty) slice.*")

S2_ASSET_ALIASES: dict[str, tuple[str, ...]] = {
    "B08": ("B08", "b08", "nir"),
    "B04": ("B04", "b04", "red"),
    "B03": ("B03", "b03", "green"),
    "SCL": ("SCL", "scl"),
}


def _fast_nanmedian(stack_thw: np.ndarray) -> np.ndarray:
    """Compute nanmedian along axis=0 using C-accelerated bottleneck when available."""
    if _HAS_BOTTLENECK and bn is not None:
        return bn.nanmedian(stack_thw, axis=0).astype(np.float32, copy=False)
    return np.nanmedian(stack_thw, axis=0).astype(np.float32, copy=False)


def snap_bounds_to_grid(
    bounds: tuple[float, float, float, float],
    res_m: float = 10.0,
) -> tuple[float, float, float, float]:
    """Snap metric bounds cleanly to an exact ``res_m`` grid."""
    minx, miny, maxx, maxy = bounds
    return (
        math.floor(minx / res_m) * res_m,
        math.floor(miny / res_m) * res_m,
        math.ceil(maxx / res_m) * res_m,
        math.ceil(maxy / res_m) * res_m,
    )


def _derive_20m_grid(tf_10m: Affine, h_10m: int, w_10m: int) -> tuple[Affine, int, int]:
    """Derive a 20 m grid phase-locked to the 10 m grid (0 m corner shift)."""
    h20 = math.ceil(h_10m / 2)
    w20 = math.ceil(w_10m / 2)
    tf_20 = Affine(20.0, 0.0, float(tf_10m.c), 0.0, -20.0, float(tf_10m.f))
    return tf_20, h20, w20


def _resolve_asset_href(item: Any, band: str) -> str | None:
    lower_map = {k.lower(): k for k in item.assets.keys()}
    for alias in S2_ASSET_ALIASES.get(band, (band,)):
        if alias in item.assets:
            return str(item.assets[alias].href)
        if alias.lower() in lower_map:
            return str(item.assets[lower_map[alias.lower()]].href)
    return None


def _item_dn_scale_and_offset(item: Any, band: str) -> tuple[float, float]:
    """Extract Sentinel-2 radiometric scale and BOA_ADD_OFFSET (PB >= 4.0 uses -0.1)."""
    for cand in S2_ASSET_ALIASES.get(band, (band,)):
        if cand in item.assets:
            rb = item.assets[cand].extra_fields.get("raster:bands") or []
            if isinstance(rb, list) and len(rb) > 0:
                scale = float(rb[0].get("scale", 0.0001))
                offset = float(rb[0].get("offset", 0.0) or 0.0)
                return scale, offset
    try:
        baseline = float(
            item.properties.get("s2:processing_baseline", item.properties.get("processing:version", 0)) or 0
        )
    except (TypeError, ValueError):
        baseline = 0.0
    return 0.0001, (-0.1 if baseline >= 4.0 else 0.0)


def _item_mgrs_tile(item: Any) -> str:
    props = item.properties or {}
    if props.get("mgrs:utm_zone") and props.get("mgrs:latitude_band") and props.get("mgrs:grid_square"):
        return f"{props['mgrs:utm_zone']}{props['mgrs:latitude_band']}{props['mgrs:grid_square']}"
    if props.get("s2:mgrs_tile"):
        return str(props["s2:mgrs_tile"])
    grid_code = str(props.get("grid:code", ""))
    if grid_code.startswith("MGRS-"):
        return grid_code.replace("MGRS-", "")
    return str(item.id)


def _prune_mgrs_overlaps_per_solar_day(
    items: list[Any],
    bbox_4326: Sequence[float],
    min_intersect_ratio: float = 0.01,
    single_tile_cover_ratio: float = 0.995,
) -> list[Any]:
    """Prune <1% MGRS slivers and redundant overlapping granules on the same solar day."""
    if not items:
        return []
    target_box = box(*bbox_4326)
    target_area = max(float(target_box.area), 1e-12)

    by_day: dict[str, list[tuple[float, float, str, BaseGeometry, Any]]] = {}
    for it in items:
        dt_obj = it.datetime or it.common_metadata.start_datetime
        if dt_obj is None:
            continue
        d_key = dt_obj.date().isoformat()
        if it.geometry is not None:
            inter_geom = shapely_shape(it.geometry).intersection(target_box)
            inter_frac = float(inter_geom.area) / target_area
        else:
            inter_geom = target_box
            inter_frac = 1.0

        if inter_frac < min_intersect_ratio:
            continue

        cc = float(it.properties.get("eo:cloud_cover", 100.0))
        by_day.setdefault(d_key, []).append((inter_frac, -cc, _item_mgrs_tile(it), inter_geom, it))

    pruned: list[Any] = []
    for d_key in sorted(by_day.keys()):
        day_cands = sorted(by_day[d_key], key=lambda x: (x[0], x[1]), reverse=True)
        if day_cands[0][0] >= single_tile_cover_ratio:
            pruned.append(day_cands[0][4])
            continue

        seen_tiles: set[str] = set()
        covered_geoms: list[BaseGeometry] = []
        for _, _, tile_id, inter_geom, it in day_cands:
            if tile_id in seen_tiles:
                continue
            seen_tiles.add(tile_id)
            pruned.append(it)
            covered_geoms.append(inter_geom)
            if len(covered_geoms) > 1:
                cov_frac = float(unary_union(covered_geoms).area) / target_area
                if cov_frac >= single_tile_cover_ratio:
                    break
    return pruned


def _read_and_reproject_window(
    href: str,
    dst_transform: Affine,
    dst_shape: tuple[int, int],
    dst_crs: str,
    resampling: Resampling,
    dst_dtype: Any,
    src_nodata: float | int | None = 0,
    dst_nodata: float | int = np.nan,
    retries: int = 4,
    gdal_env: dict[str, str] | None = None,
) -> np.ndarray | None:
    """Read minimal native COG window into RAM (no remote WarpedVRT) and reproject locally."""
    h, w = dst_shape
    dst_left = float(dst_transform.c)
    dst_top = float(dst_transform.f)
    dst_right = dst_left + w * float(dst_transform.a)
    dst_bottom = dst_top + h * float(dst_transform.e)
    env_cfg = gdal_env or GDAL_CURL_ENV

    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            with rasterio.Env(**env_cfg):
                with rasterio.open(href) as src:
                    if src.crs is None:
                        return None
                    margin_m = 500.0
                    sb = rio_transform_bounds(
                        dst_crs,
                        src.crs,
                        dst_left - margin_m,
                        dst_bottom - margin_m,
                        dst_right + margin_m,
                        dst_top + margin_m,
                        densify_pts=21,
                    )
                    win = window_from_bounds(*sb, transform=src.transform).round_offsets().round_lengths()
                    try:
                        clip_win = win.intersection(Window(0, 0, src.width, src.height))
                    except rasterio.errors.WindowError:
                        return None
                    if clip_win.width <= 0 or clip_win.height <= 0:
                        return None

                    src_arr = src.read(1, window=clip_win)
                    src_tf = src.window_transform(clip_win)
                    nod = src.nodata if src_nodata is None else src_nodata

                    out = np.full((h, w), dst_nodata, dtype=dst_dtype)
                    rio_reproject(
                        source=src_arr,
                        destination=out,
                        src_transform=src_tf,
                        src_crs=src.crs,
                        src_nodata=nod,
                        dst_transform=dst_transform,
                        dst_crs=dst_crs,
                        dst_nodata=dst_nodata,
                        resampling=resampling,
                    )
                    return out
        except Exception as exc:
            last_exc = exc
            time.sleep(min(1.5 * (attempt + 1), 6.0))
    if last_exc is not None:
        LOGGER.warning("COG read failed after %d retries (%s): %s", retries, href[:70], last_exc)
    return None


def _search_s2_items(
    stac_cfg: dict[str, Any],
    bbox_4326: Sequence[float],
    max_cloud: float,
) -> tuple[list[Any], dict[str, str], str]:
    """Query AWS Earth Search C1 (HTTP/2) or Planetary Computer according to config priority."""
    date_range = str(stac_cfg["date_range"])
    primary = str(stac_cfg.get("primary_provider", "earth_search")).lower()

    es_entry = (
        "AWS Earth Search (S2-C1)",
        str(stac_cfg.get("earth_search_url", "https://earth-search.aws.element84.com/v1")),
        str(stac_cfg.get("earth_search_collection", "sentinel-2-c1-l2a")),
        False,
        GDAL_AWS_S2_ENV,
    )
    pc_entry = (
        "Planetary Computer (S2-L2A)",
        str(stac_cfg.get("planetary_computer_url", "https://planetarycomputer.microsoft.com/api/stac/v1")),
        str(stac_cfg.get("planetary_computer_collection", "sentinel-2-l2a")),
        bool(stac_cfg.get("sign_planetary_computer", True)),
        GDAL_CURL_ENV,
    )
    providers = [es_entry, pc_entry] if primary == "earth_search" else [pc_entry, es_entry]

    for label, url, collection, sign_pc, gdal_env in providers:
        try:
            modifier = pc.sign_inplace if sign_pc else None
            catalog = pystac_client.Client.open(url, modifier=modifier)
            search = catalog.search(
                collections=[collection],
                bbox=list(bbox_4326),
                datetime=date_range,
                query={"eo:cloud_cover": {"lt": max_cloud}},
            )
            items = list(search.items())
            if items:
                return items, gdal_env, label
        except Exception as exc:
            LOGGER.warning("STAC search failed on %s: %s", label, exc)

    return [], GDAL_CURL_ENV, "none"


def _compose_block_median(
    block_items: list[Any],
    block_tf_10m: Affine,
    block_h: int,
    block_w: int,
    dst_crs: str,
    scl_excl_arr: np.ndarray,
    gdal_env: dict[str, str],
    max_workers: int,
    max_scenes: int,
    min_clear_ratio: float,
    target_min_obs: int,
    target_cover_ratio: float,
) -> tuple[np.ndarray, int]:
    """Compose a harmonized ``(3, H, W)`` ``uint16`` median block ``[B08, B04, B03]``."""
    out_zero = np.zeros((3, block_h, block_w), dtype=np.uint16)
    if not block_items:
        return out_zero, 0

    tf_20, h20, w20 = _derive_20m_grid(block_tf_10m, block_h, block_w)
    n_px_20 = max(h20 * w20, 1)

    # Phase A: Lightweight SCL-First 20 m cloud probing across parallel workers
    def _probe_scl(it: Any) -> tuple[Any, np.ndarray | None, float]:
        href = _resolve_asset_href(it, "SCL")
        if not href:
            return it, None, 0.0
        scl_20 = _read_and_reproject_window(
            href,
            tf_20,
            (h20, w20),
            dst_crs,
            Resampling.nearest,
            np.uint8,
            src_nodata=0,
            dst_nodata=0,
            gdal_env=gdal_env,
        )
        if scl_20 is None:
            return it, None, 0.0
        clean_20 = (scl_20 > 0) & (~np.isin(scl_20, scl_excl_arr))
        return it, clean_20, float(clean_20.sum()) / float(n_px_20)

    probes: list[tuple[float, float, Any, np.ndarray]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        for it, clean_20, ratio in pool.map(_probe_scl, block_items):
            if clean_20 is not None and ratio > 0.0:
                cc = float(it.properties.get("eo:cloud_cover", 100.0))
                probes.append((ratio, -cc, it, clean_20))

    if not probes:
        return out_zero, 0

    probes.sort(key=lambda x: (x[0], x[1]), reverse=True)
    usable = [p for p in probes if p[0] >= min_clear_ratio] or [probes[0]]

    # Phase B: Early-stopping Top-K scene selection once >= 99.5% of pixels have >= 3 clear obs
    selected_by_day: dict[str, list[tuple[Any, np.ndarray]]] = {}
    obs_count_20 = np.zeros((h20, w20), dtype=np.uint8)
    n_selected = 0
    for _, _, it, clean_20 in usable:
        if n_selected >= max_scenes:
            break
        d_key = (it.datetime or it.common_metadata.start_datetime).date().isoformat()
        selected_by_day.setdefault(d_key, []).append((it, clean_20))
        obs_count_20 += clean_20.astype(np.uint8)
        n_selected += 1
        sat_ratio = float((obs_count_20 >= target_min_obs).sum()) / float(n_px_20)
        if sat_ratio >= target_cover_ratio:
            break

    # Phase C: Parallel 10 m band reads with PB >= 4.0 offset harmonization
    bands = ("B08", "B04", "B03")
    day_stacks: dict[str, list[np.ndarray]] = {b: [] for b in bands}

    for _, day_pairs in sorted(selected_by_day.items()):
        day_mosaic = {b: np.full((block_h, block_w), np.nan, dtype=np.float32) for b in bands}
        for it, clean_20 in day_pairs:
            clean_10 = np.repeat(np.repeat(clean_20, 2, axis=0), 2, axis=1)[:block_h, :block_w]
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                futs = {}
                for b in bands:
                    href = _resolve_asset_href(it, b)
                    if href:
                        futs[b] = pool.submit(
                            _read_and_reproject_window,
                            href,
                            block_tf_10m,
                            (block_h, block_w),
                            dst_crs,
                            Resampling.bilinear,
                            np.float32,
                            0,
                            np.nan,
                            4,
                            gdal_env,
                        )
                for b, fut in futs.items():
                    arr_dn = fut.result()
                    if arr_dn is None:
                        continue
                    sc, off = _item_dn_scale_and_offset(it, b)
                    refl = np.clip(arr_dn * sc + off, 0.0, 1.0).astype(np.float32)
                    upd = clean_10 & np.isfinite(refl) & (~np.isfinite(day_mosaic[b]))
                    day_mosaic[b][upd] = refl[upd]

        if np.isfinite(day_mosaic["B08"]).any():
            for b in bands:
                day_stacks[b].append(day_mosaic[b])

    if not day_stacks["B08"]:
        return out_zero, n_selected

    # Phase D: Fast bottleneck nanmedian + harmonized uint16 [1..10000] (0 strictly nodata)
    out_u16 = np.zeros((3, block_h, block_w), dtype=np.uint16)
    for b_idx, b in enumerate(bands):
        med = _fast_nanmedian(np.stack(day_stacks[b], axis=0))
        valid = np.isfinite(med)
        scaled = np.clip(np.rint(np.nan_to_num(med, nan=0.0) * 10_000.0), 1.0, 10_000.0)
        out_u16[b_idx] = np.where(valid, scaled, 0.0).astype(np.uint16)

    return out_u16, n_selected


def build_dry_season_mosaic(
    cfg: dict[str, Any],
    bbox_wgs84: Sequence[float],
    output_tif: Path,
    overwrite: bool = False,
    active_footprint_utm: BaseGeometry | None = None,
) -> Path:
    """Build a memory-safe, PB04-harmonized 3-band ``uint16`` Sentinel-2 median COG ``[B08, B04, B03]``.

    Parameters
    ----------
    cfg:
        Loaded project YAML dictionary.
    bbox_wgs84:
        Target bounding box ``[min_lon, min_lat, max_lon, max_lat]`` in WGS84.
    output_tif:
        Output path for the compressed tiled GeoTIFF.
    overwrite:
        Rebuild even if ``output_tif`` already exists.
    active_footprint_utm:
        Optional projected (``crs_metric``) Shapely geometry. When provided, spatial
        blocks completely outside ``active_footprint_utm`` are skipped (left as nodata ``0``),
        dramatically cutting STAC bandwidth on sparse wide training bboxes.
    """
    if output_tif.is_file() and not overwrite:
        LOGGER.info("Reusing existing dry-season mosaic: [cyan]%s[/cyan]", output_tif)
        return output_tif

    stac_cfg = cfg["stac"]
    crs_metric = str(cfg["project"]["crs_metric"])
    res_m = float(stac_cfg.get("resolution_m", 10.0))
    block_px = int(stac_cfg.get("block_size_px", 4096))
    max_workers = int(stac_cfg.get("max_read_workers", 12))
    max_scenes = int(stac_cfg.get("max_scenes_per_block", 6))
    min_clear = float(stac_cfg.get("min_block_clear_ratio", 0.05))
    target_min_obs = int(stac_cfg.get("target_block_min_obs", 3))
    target_cov = float(stac_cfg.get("target_block_cover_ratio", 0.995))
    min_mgrs_inter = float(stac_cfg.get("min_mgrs_intersect_ratio", 0.01))
    single_tile_cov = float(stac_cfg.get("single_tile_cover_ratio", 0.995))
    scl_excl_arr = np.array(
        sorted(int(c) for c in stac_cfg.get("scl_masked_classes", (0, 1, 3, 8, 9, 10, 11))),
        dtype=np.uint8,
    )
    max_cloud = float(stac_cfg.get("max_cloud_cover", 5.0))
    fallback_cloud = float(stac_cfg.get("fallback_cloud_cover", 20.0))

    # Project bbox to metric UTM grid and snap cleanly to 10 m coordinates
    utm_bounds = rio_transform_bounds("EPSG:4326", crs_metric, *bbox_wgs84, densify_pts=21)
    left, bottom, right, top = snap_bounds_to_grid(utm_bounds, res_m=res_m)
    full_w = max(1, int(round((right - left) / res_m)))
    full_h = max(1, int(round((top - bottom) / res_m)))
    full_tf = Affine(res_m, 0.0, left, 0.0, -res_m, top)
    crs_wkt = CRS.from_string(crs_metric).to_wkt()

    # Query STAC catalog once over the full target bbox
    raw_items, gdal_env, provider_name = _search_s2_items(stac_cfg, bbox_wgs84, max_cloud=max_cloud)
    if not raw_items and fallback_cloud > max_cloud:
        LOGGER.warning(
            "0 scenes found with cloud < %.1f%%; retrying with fallback cloud < %.1f%%...",
            max_cloud,
            fallback_cloud,
        )
        raw_items, gdal_env, provider_name = _search_s2_items(stac_cfg, bbox_wgs84, max_cloud=fallback_cloud)

    if not raw_items:
        raise RuntimeError(
            f"Unable to retrieve Sentinel-2 L2A scenes for bbox={bbox_wgs84}, dates={stac_cfg['date_range']}."
        )

    # Precompute item footprints in WGS84 for fast per-block spatial subsetting
    item_geoms_4326: list[tuple[Any, BaseGeometry]] = []
    for it in raw_items:
        geom = shapely_shape(it.geometry) if it.geometry is not None else box(*bbox_wgs84)
        item_geoms_4326.append((it, geom))

    LOGGER.info(
        "STAC provider [bold cyan]%s[/bold cyan]: %d candidate scenes | Grid=%dx%d px @ %.0fm (%s) | "
        "Block size=%dpx | bottleneck=%s",
        provider_name,
        len(raw_items),
        full_w,
        full_h,
        res_m,
        crs_metric,
        block_px,
        "ON" if _HAS_BOTTLENECK else "OFF",
    )

    # Enumerate streaming spatial blocks (multiple of 512 COG tiles)
    blocks: list[Window] = []
    for row_off in range(0, full_h, block_px):
        bh = min(block_px, full_h - row_off)
        for col_off in range(0, full_w, block_px):
            bw = min(block_px, full_w - col_off)
            win = Window(col_off=col_off, row_off=row_off, width=bw, height=bh)
            if active_footprint_utm is not None:
                b_l, b_b, b_r, b_t = rasterio.windows.bounds(win, full_tf)
                if not box(b_l, b_b, b_r, b_t).intersects(active_footprint_utm):
                    continue
            blocks.append(win)

    LOGGER.info("Processing [bold green]%d[/bold green] active spatial blocks -> [cyan]%s[/cyan]", len(blocks), output_tif)

    output_tif.parent.mkdir(parents=True, exist_ok=True)
    tmp_tif = output_tif.with_suffix(".tmp.tif")
    progress_json = output_tif.with_suffix(".progress.json")

    # Per-block resume pattern (parallel-geospatial rule: never discard finished blocks after transient errors)
    completed_keys: set[str] = set()
    resuming = False
    if overwrite:
        if tmp_tif.exists():
            tmp_tif.unlink()
        if progress_json.exists():
            progress_json.unlink()
    elif tmp_tif.is_file() and progress_json.is_file():
        try:
            saved = json.loads(progress_json.read_text(encoding="utf-8"))
            if (
                saved.get("width") == full_w
                and saved.get("height") == full_h
                and saved.get("block_px") == block_px
                and saved.get("crs") == crs_metric
            ):
                completed_keys = set(saved.get("completed_blocks", []))
                resuming = True
                LOGGER.info(
                    "Resuming interrupted mosaic build: [bold green]%d/%d[/bold green] blocks already complete.",
                    len(completed_keys),
                    len(blocks),
                )
        except Exception:
            completed_keys = set()
            resuming = False

    profile = {
        "driver": "GTiff",
        "height": full_h,
        "width": full_w,
        "count": 3,
        "dtype": "uint16",
        "crs": crs_wkt,
        "transform": full_tf,
        "nodata": 0,
        "tiled": True,
        "blockxsize": 512,
        "blockysize": 512,
        "compress": "DEFLATE",
        "predictor": 2,
        "BIGTIFF": "IF_SAFER",
        "NUM_THREADS": "ALL_CPUS",
    }

    total_scenes_downloaded = 0
    open_ctx = rasterio.open(tmp_tif, "r+") if resuming else rasterio.open(tmp_tif, "w", **profile)
    with open_ctx as dst:
        if not resuming:
            dst.set_band_description(1, "B08_NIR_10m_harmonized")
            dst.set_band_description(2, "B04_RED_10m_harmonized")
            dst.set_band_description(3, "B03_GRN_10m_harmonized")

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            TimeElapsedColumn(),
            TimeRemainingColumn(),
            console=CONSOLE,
        ) as prog:
            task = prog.add_task("Building S2 False-Color blocks (SCL-First)", total=len(blocks))
            for win in blocks:
                block_key = f"{int(win.row_off)}_{int(win.col_off)}"
                if block_key in completed_keys:
                    prog.advance(task)
                    continue

                b_l, b_b, b_r, b_t = rasterio.windows.bounds(win, full_tf)
                block_bbox_4326 = list(rio_transform_bounds(crs_metric, "EPSG:4326", b_l, b_b, b_r, b_t))
                block_box_4326 = box(*block_bbox_4326)

                cand_items = [it for it, g in item_geoms_4326 if g.intersects(block_box_4326)]
                pruned_items = _prune_mgrs_overlaps_per_solar_day(
                    cand_items,
                    block_bbox_4326,
                    min_intersect_ratio=min_mgrs_inter,
                    single_tile_cover_ratio=single_tile_cov,
                )

                block_tf = rasterio.windows.transform(win, full_tf)
                block_u16, n_dl = _compose_block_median(
                    block_items=pruned_items,
                    block_tf_10m=block_tf,
                    block_h=int(win.height),
                    block_w=int(win.width),
                    dst_crs=crs_metric,
                    scl_excl_arr=scl_excl_arr,
                    gdal_env=gdal_env,
                    max_workers=max_workers,
                    max_scenes=max_scenes,
                    min_clear_ratio=min_clear,
                    target_min_obs=target_min_obs,
                    target_cover_ratio=target_cov,
                )
                total_scenes_downloaded += n_dl
                dst.write(block_u16, window=win)

                completed_keys.add(block_key)
                progress_json.write_text(
                    json.dumps(
                        {
                            "width": full_w,
                            "height": full_h,
                            "block_px": block_px,
                            "crs": crs_metric,
                            "completed_blocks": sorted(completed_keys),
                        }
                    ),
                    encoding="utf-8",
                )
                prog.advance(task)

    if bool(stac_cfg.get("build_cog_overviews", True)):
        LOGGER.info("Building pyramidal COG overviews [2, 4, 8, 16] for fast QGIS rendering...")
        build_cog_overviews(tmp_tif, resampling=Resampling.average)

    tmp_tif.replace(output_tif)
    if progress_json.exists():
        progress_json.unlink()
    LOGGER.info(
        "[bold green]Saved dry-season mosaic[/bold green]: %s (block-scene downloads=%d across %d blocks)",
        output_tif,
        total_scenes_downloaded,
        len(blocks),
    )
    return output_tif
