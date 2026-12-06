"""Geospatial I/O, geometry sanitization, CRS safety, and YOLO-seg coordinate transforms."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
import shapely
import yaml
from rasterio.enums import Resampling
from rasterio.transform import Affine
from rasterio.transform import xy as transform_xy
from rich.console import Console
from rich.logging import RichHandler
from shapely import make_valid
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union


def setup_rich_logging(name: str = "matopiba", level: str = "INFO") -> logging.Logger:
    """Configure a Rich-formatted logger for clean terminal observability."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root_logger = logging.getLogger()

    if not any(isinstance(h, RichHandler) for h in root_logger.handlers):
        handler = RichHandler(
            console=Console(stderr=False),
            rich_tracebacks=True,
            markup=True,
            show_time=True,
            show_path=False,
        )
        handler.setFormatter(logging.Formatter("%(message)s", datefmt="[%X]"))
        root_logger.handlers.clear()
        root_logger.addHandler(handler)

    root_logger.setLevel(numeric_level)
    # Keep noisy HTTP/rasterio/fiona loggers quiet unless debugging
    for noisy in ("urllib3", "fiona", "rasterio", "pyogrio", "botocore", "aiobotocore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    logger = logging.getLogger(name)
    logger.setLevel(numeric_level)
    return logger


def load_config(config_path: str | Path) -> dict[str, Any]:
    """Load and validate the central YAML project configuration."""
    path = Path(config_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Project configuration file not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    if not isinstance(cfg, dict):
        raise ValueError(f"Invalid YAML configuration structure in {path}")
    return cfg


def bbox_to_polygon(bbox: Sequence[float]) -> Polygon:
    """Convert ``[min_x, min_y, max_x, max_y]`` to a Shapely ``Polygon``."""
    if len(bbox) != 4:
        raise ValueError(f"Bounding box must have 4 elements [minx, miny, maxx, maxy], got {bbox}")
    minx, miny, maxx, maxy = (float(v) for v in bbox)
    if minx >= maxx or miny >= maxy:
        raise ValueError(f"Invalid bounding box coordinates: {bbox}")
    return box(minx, miny, maxx, maxy)


def bbox_to_gdf(
    bbox_wgs84: Sequence[float],
    target_crs: str = "EPSG:31983",
    source_crs: str = "EPSG:4326",
    name: str = "aoi",
) -> gpd.GeoDataFrame:
    """Build a single-row GeoDataFrame from a WGS84 bounding box projected to ``target_crs``."""
    poly = bbox_to_polygon(bbox_wgs84)
    gdf = gpd.GeoDataFrame({"name": [name]}, geometry=[poly], crs=source_crs)
    return ensure_crs(gdf, target_crs=target_crs, fallback_source_crs=source_crs)


def ensure_crs(
    gdf: gpd.GeoDataFrame,
    target_crs: str = "EPSG:31983",
    fallback_source_crs: str = "EPSG:4326",
) -> gpd.GeoDataFrame:
    """Safely assign a fallback CRS if missing and reproject to ``target_crs``."""
    if gdf.empty:
        return gdf.set_crs(target_crs, allow_override=True)
    out = gdf.copy()
    if out.crs is None:
        out = out.set_crs(fallback_source_crs)
    if str(out.crs).upper() != target_crs.upper():
        out = out.to_crs(target_crs)
    return out


def _extract_polygonal(geom: BaseGeometry | None) -> BaseGeometry | None:
    """Extract only Polygon/MultiPolygon components from mixed GeometryCollections."""
    if geom is None or geom.is_empty:
        return None
    if isinstance(geom, (Polygon, MultiPolygon)):
        return geom
    if isinstance(geom, GeometryCollection):
        polys: list[Polygon] = []
        for sub in geom.geoms:
            if isinstance(sub, Polygon) and not sub.is_empty:
                polys.append(sub)
            elif isinstance(sub, MultiPolygon) and not sub.is_empty:
                polys.extend(p for p in sub.geoms if not p.is_empty)
        if not polys:
            return None
        return polys[0] if len(polys) == 1 else MultiPolygon(polys)
    return None


def clean_geometries(
    gdf: gpd.GeoDataFrame,
    allowed_geom_types: tuple[str, ...] | None = None,
    min_area_m2: float = 0.0,
) -> gpd.GeoDataFrame:
    """Repair invalid geometries with ``shapely.make_valid`` and filter empty/tiny artifacts.

    Parameters
    ----------
    gdf:
        Input GeoDataFrame.
    allowed_geom_types:
        Optional tuple of Shapely geometry type names, e.g. ``("Polygon", "MultiPolygon")``
        or ``("Point", "MultiPoint")``.
    min_area_m2:
        Minimum planar area in square meters (only applied when ``gdf`` has a projected CRS
        and geometries are polygonal).
    """
    if gdf.empty:
        return gdf.copy()

    out = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty].copy()
    if out.empty:
        return out

    # Bulk-vectorized repair of invalid geometries (parallel-geospatial rule: avoid row-by-row .apply)
    geoms_arr = out.geometry.to_numpy()
    invalid_mask = ~shapely.is_valid(geoms_arr)
    if np.any(invalid_mask):
        geoms_arr = geoms_arr.copy()
        geoms_arr[invalid_mask] = shapely.make_valid(geoms_arr[invalid_mask])
        out["geometry"] = geoms_arr

    if allowed_geom_types is not None:
        poly_only = set(allowed_geom_types).issubset({"Polygon", "MultiPolygon"})
        if poly_only:
            out["geometry"] = out.geometry.apply(_extract_polygonal)
        out = out[out.geometry.notna() & ~out.geometry.is_empty]
        out = out[out.geometry.geom_type.isin(allowed_geom_types)]

    if min_area_m2 > 0.0 and not out.empty and out.crs is not None and out.crs.is_projected:
        out = out[out.geometry.area >= min_area_m2]

    return out.reset_index(drop=True)


def _delete_gpkg_layer_if_exists(path: Path, layer: str) -> None:
    """Safely remove an existing layer from a GeoPackage so writes never append into stale schemas."""
    if not path.exists():
        return
    try:
        from osgeo import gdal

        ds = gdal.OpenEx(str(path), gdal.OF_VECTOR | gdal.OF_UPDATE)
        if ds is None:
            return
        try:
            for i in range(ds.GetLayerCount()):
                lyr = ds.GetLayerByIndex(i)
                if lyr is not None and lyr.GetName() == layer:
                    ds.DeleteLayer(i)
                    break
        finally:
            ds = None
    except Exception:
        # Fallback: pyogrio / sqlite layer check ignored if file is new/empty
        return


def write_gpkg_layer(
    gdf: gpd.GeoDataFrame,
    gpkg_path: str | Path,
    layer: str,
) -> None:
    """Write or cleanly replace a named layer inside a GeoPackage using ``pyogrio`` with a validity gate."""
    path = Path(gpkg_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Mandatory boundary validation gate (parallel-geospatial rule)
    safe = gdf
    if not gdf.empty:
        valid_mask = gdf.geometry.notna() & (~gdf.geometry.is_empty)
        safe = gdf.loc[valid_mask].copy()
        if not safe.empty:
            arr = safe.geometry.to_numpy()
            bad = ~shapely.is_valid(arr)
            if np.any(bad):
                arr = arr.copy()
                arr[bad] = shapely.make_valid(arr[bad])
                safe["geometry"] = arr

    if path.exists():
        # Delete any pre-existing layer with the same name so pyogrio mode='a' creates a clean schema
        # instead of silently appending rows into an old column layout.
        _delete_gpkg_layer_if_exists(path, layer)
        mode = "a"
    else:
        mode = "w"

    safe.to_file(
        path,
        layer=layer,
        driver="GPKG",
        engine="pyogrio",
        mode=mode,
    )


def write_geoparquet_zstd(
    gdf: gpd.GeoDataFrame,
    parquet_path: str | Path,
) -> Path:
    """Write GeoParquet 1.1 with ZSTD compression, covering bbox stats, and validity gate."""
    path = Path(parquet_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    safe = gdf
    if not gdf.empty:
        safe = gdf.loc[gdf.geometry.notna() & (~gdf.geometry.is_empty)].copy()
        if not safe.empty:
            arr = safe.geometry.to_numpy()
            bad = ~shapely.is_valid(arr)
            if np.any(bad):
                arr = arr.copy()
                arr[bad] = shapely.make_valid(arr[bad])
                safe["geometry"] = arr
    safe.to_parquet(
        path,
        compression="zstd",
        schema_version="1.1.0",
        write_covering_bbox=True,
        index=False,
    )
    return path


def read_gpkg_layer(
    gpkg_path: str | Path,
    layer: str,
    target_crs: str | None = None,
) -> gpd.GeoDataFrame:
    """Read a named GeoPackage layer and optionally reproject to ``target_crs``."""
    path = Path(gpkg_path)
    if not path.is_file():
        raise FileNotFoundError(f"GeoPackage not found: {path}")
    gdf = gpd.read_file(path, layer=layer, engine="pyogrio")
    if target_crs is not None:
        gdf = ensure_crs(gdf, target_crs=target_crs)
    return gdf


def polygon_utm_to_yolo_norm(
    geom: BaseGeometry,
    transform: Affine,
    width: int,
    height: int,
    simplify_tolerance_m: float = 5.0,
    min_area_px: float = 200.0,
) -> list[list[float]]:
    """Convert a UTM Polygon/MultiPolygon into YOLO-seg normalized ``[0, 1]`` rings.

    Each returned item is a flat list ``[x1, y1, x2, y2, ...]`` corresponding to the
    exterior ring of a valid polygon part inside the chip window.

    Parameters
    ----------
    geom:
        Clipped Shapely Polygon or MultiPolygon in the same projected CRS as ``transform``.
    transform:
        Rasterio ``Affine`` transform of the chip window.
    width, height:
        Chip width and height in pixels (e.g., 640 x 640).
    simplify_tolerance_m:
        Douglas-Peucker simplification tolerance in meters to avoid excessive vertices.
    min_area_px:
        Minimum polygon area in square pixels (at 10 m resolution, 200 px == 2.0 ha).
    """
    poly_geom = _extract_polygonal(geom)
    if poly_geom is None or poly_geom.is_empty:
        return []

    parts: list[Polygon] = (
        list(poly_geom.geoms) if isinstance(poly_geom, MultiPolygon) else [poly_geom]
    )
    inv_transform = ~transform
    pixel_area_m2 = abs(transform.a * transform.e)
    min_area_m2 = min_area_px * pixel_area_m2

    yolo_rings: list[list[float]] = []
    for part in parts:
        if part.is_empty or part.area < min_area_m2:
            continue

        simplified = (
            part.simplify(simplify_tolerance_m, preserve_topology=True)
            if simplify_tolerance_m > 0.0
            else part
        )
        if simplified.is_empty or not isinstance(simplified, Polygon):
            continue

        coords = np.asarray(simplified.exterior.coords, dtype=np.float64)
        # Drop closing duplicate vertex (YOLO expects open ring)
        if len(coords) >= 2 and np.allclose(coords[0], coords[-1]):
            coords = coords[:-1]
        if len(coords) < 3:
            continue

        # Map UTM (x, y) -> pixel (col, row) via inverse affine transform
        xs = coords[:, 0]
        ys = coords[:, 1]
        cols = inv_transform.a * xs + inv_transform.b * ys + inv_transform.c
        rows = inv_transform.d * xs + inv_transform.e * ys + inv_transform.f

        norm_x = np.clip(cols / float(width), 0.0, 1.0)
        norm_y = np.clip(rows / float(height), 0.0, 1.0)

        # Remove consecutive duplicate normalized points
        pts = np.column_stack([norm_x, norm_y])
        dedup_mask = np.ones(len(pts), dtype=bool)
        dedup_mask[1:] = np.any(np.abs(np.diff(pts, axis=0)) > 1e-6, axis=1)
        pts = pts[dedup_mask]
        if len(pts) < 3:
            continue

        flat = [round(float(v), 6) for pair in pts for v in pair]
        yolo_rings.append(flat)

    return yolo_rings


def yolo_pixel_ring_to_polygon_utm(
    xy_pixels: np.ndarray,
    transform: Affine,
) -> Polygon | None:
    """Convert pixel-space ``(N, 2)`` polygon vertices ``(col, row)`` to a valid UTM Polygon.

    Uses ``rasterio.transform.xy`` so inference masks align exactly with the source raster.
    """
    pts = np.asarray(xy_pixels, dtype=np.float64)
    if pts.ndim != 2 or pts.shape[1] != 2 or len(pts) < 3:
        return None

    cols = pts[:, 0]
    rows = pts[:, 1]
    xs, ys = transform_xy(transform, rows, cols, offset="center")
    poly = Polygon(zip(xs, ys, strict=False))
    if not poly.is_valid:
        poly = make_valid(poly)
    extracted = _extract_polygonal(poly)
    if extracted is None or extracted.is_empty:
        return None
    if isinstance(extracted, MultiPolygon):
        return max(extracted.geoms, key=lambda g: g.area)
    return extracted


def count_vertices(gdf: gpd.GeoDataFrame) -> int:
    """Count total coordinate vertices across all geometries using vectorized Shapely 2.x."""
    if gdf.empty:
        return 0
    return int(shapely.count_coordinates(gdf.geometry.to_numpy()))


def count_overlaps(gdf: gpd.GeoDataFrame, min_overlap_m2: float = 1.0) -> int:
    """Count distinct polygon pairs whose intersection area exceeds ``min_overlap_m2``."""
    if len(gdf) <= 1:
        return 0
    geoms = gdf.geometry.to_numpy()
    left, right = gdf.sindex.query(geoms, predicate="intersects")
    mask = left < right
    left, right = left[mask], right[mask]
    if len(left) == 0:
        return 0
    inter_areas = shapely.area(shapely.intersection(geoms[left], geoms[right]))
    return int(np.sum(inter_areas > min_overlap_m2))


def resolve_internal_overlaps(
    gdf: gpd.GeoDataFrame,
    priority_col: str | None = None,
    min_area_m2: float = 20_000.0,
) -> gpd.GeoDataFrame:
    """Eliminate residual overlaps between polygons, keeping higher-priority detections intact."""
    if len(gdf) <= 1 or count_overlaps(gdf) == 0:
        return gdf.reset_index(drop=True)

    work = gdf.copy()
    if priority_col and priority_col in work.columns:
        work = work.sort_values(priority_col, ascending=False).reset_index(drop=True)
    else:
        work["_area_tmp"] = work.geometry.area
        work = work.sort_values("_area_tmp", ascending=False).drop(columns=["_area_tmp"]).reset_index(drop=True)

    geoms = work.geometry.tolist()
    sindex = work.sindex
    kept_rows: list[dict[str, Any]] = []

    for idx, geom in enumerate(geoms):
        g = geom
        if idx > 0:
            cands = [int(i) for i in sindex.query(g, predicate="intersects") if i < idx]
            if cands:
                g = g.difference(unary_union([geoms[i] for i in cands]))
        repaired = _extract_polygonal(make_valid(g))
        if repaired is None or repaired.is_empty:
            continue
        parts = list(repaired.geoms) if isinstance(repaired, MultiPolygon) else [repaired]
        for part in parts:
            if part.is_valid and part.area >= min_area_m2:
                row_dict = work.iloc[idx].to_dict()
                row_dict["geometry"] = part
                kept_rows.append(row_dict)

    if not kept_rows:
        return gdf.iloc[:0].copy()
    return gpd.GeoDataFrame(kept_rows, geometry="geometry", crs=gdf.crs).reset_index(drop=True)


def chaikin_smooth_polygon(
    poly: Polygon,
    iters: int = 2,
    simplify_tolerance_m: float = 4.0,
) -> Polygon:
    """Apply closed Chaikin corner-cutting smoothing for clean circular pivot contours."""
    if poly.is_empty or iters <= 0:
        return poly
    coords = list(poly.exterior.coords)
    pts = list(coords[:-1]) if len(coords) > 1 and coords[0] == coords[-1] else list(coords)
    if len(pts) < 3:
        return poly

    for _ in range(iters):
        new_pts: list[tuple[float, float]] = []
        n = len(pts)
        for i in range(n):
            p0 = pts[i]
            p1 = pts[(i + 1) % n]
            new_pts.append((0.75 * p0[0] + 0.25 * p1[0], 0.75 * p0[1] + 0.25 * p1[1]))
            new_pts.append((0.25 * p0[0] + 0.75 * p1[0], 0.25 * p0[1] + 0.75 * p1[1]))
        pts = new_pts
    pts.append(pts[0])

    smoothed = Polygon(pts)
    if simplify_tolerance_m > 0.0:
        smoothed = smoothed.simplify(simplify_tolerance_m, preserve_topology=True)
    if not smoothed.is_valid:
        smoothed = make_valid(smoothed)
    extracted = _extract_polygonal(smoothed)
    if isinstance(extracted, Polygon) and not extracted.is_empty:
        return extracted
    if isinstance(extracted, MultiPolygon) and not extracted.is_empty:
        return max(extracted.geoms, key=lambda g: g.area)
    return poly


def build_cog_overviews(
    tif_path: str | Path,
    resampling: Resampling = Resampling.average,
    levels: Sequence[int] = (2, 4, 8, 16),
) -> Path:
    """Append pyramidal overviews to an existing tiled GeoTIFF for instant QGIS rendering."""
    path = Path(tif_path)
    with rasterio.open(path, "r+") as dst:
        min_dim = min(dst.height, dst.width)
        factors = [int(f) for f in levels if min_dim // int(f) >= 64]
        if factors:
            dst.build_overviews(factors, resampling)
            dst.update_tags(ns="rio_overview", resampling=resampling.name)
    return path

