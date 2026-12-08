"""Module 01 — Vector Ingestion for ANA Pivots, BHO Ottobacias, and Water Permits (CNARH / INEMA-BA).

Fetches official geospatial layers from ANA SNIRH ArcGIS REST services (with
automatic pagination, Esri JSON fallback, and ANA Open Data Hub discovery) and
merges complementary local vector/tabular datasets (CNARH40 federal records and
INEMA-BA state permits, including Urucuia Aquifer groundwater wells and surface
intakes). Outputs clean, validated ``EPSG:31983`` layers to
``data/raw/correntina_inputs.gpkg``.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import tempfile
import unicodedata
import zipfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from rich.console import Console
from rich.table import Table
from shapely import STRtree
from shapely.geometry import LineString, MultiLineString, MultiPoint, Point, Polygon
from shapely.geometry.base import BaseGeometry
from tqdm import tqdm
from urllib3.util.retry import Retry

from src.utils.geo_io import (
    bbox_to_gdf,
    clean_geometries,
    ensure_crs,
    load_config,
    setup_rich_logging,
    write_gpkg_layer,
)

LOGGER = setup_rich_logging("matopiba.ingest")
CONSOLE = Console()

VECTOR_EXTENSIONS = {".gpkg", ".shp", ".geojson", ".json", ".parquet", ".geoparquet"}
TABULAR_EXTENSIONS = {".csv", ".txt", ".xlsx", ".xls"}


def _strip_accents_lower(value: Any) -> str:
    """Normalize text to ASCII lowercase for robust Portuguese string matching."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    text = str(value).strip()
    nfkd = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return ascii_only.lower()


def _parse_br_float(value: Any) -> float | None:
    """Parse numeric strings supporting Brazilian decimal commas and degree symbols."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(" ", "")
    if not text:
        return None
    # Handle "1.234,56" vs "-13,3456"
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    text = re.sub(r"[^0-9eE.+\-]", "", text)
    try:
        return float(text)
    except ValueError:
        return None


def _esri_geometry_to_shapely(geom_dict: dict[str, Any] | None) -> BaseGeometry | None:
    """Convert an Esri JSON geometry object into a Shapely geometry."""
    if not geom_dict:
        return None
    if "x" in geom_dict and "y" in geom_dict:
        x, y = geom_dict.get("x"), geom_dict.get("y")
        if x is None or y is None:
            return None
        return Point(float(x), float(y))
    if "points" in geom_dict and geom_dict["points"]:
        pts = [(float(p[0]), float(p[1])) for p in geom_dict["points"] if len(p) >= 2]
        return MultiPoint(pts) if pts else None
    if "rings" in geom_dict and geom_dict["rings"]:
        rings = [
            [(float(pt[0]), float(pt[1])) for pt in ring if len(pt) >= 2]
            for ring in geom_dict["rings"]
            if len(ring) >= 3
        ]
        if not rings:
            return None
        return Polygon(rings[0], rings[1:]) if len(rings) > 1 else Polygon(rings[0])
    if "paths" in geom_dict and geom_dict["paths"]:
        paths = [
            [(float(pt[0]), float(pt[1])) for pt in path if len(pt) >= 2]
            for path in geom_dict["paths"]
            if len(path) >= 2
        ]
        if not paths:
            return None
        return LineString(paths[0]) if len(paths) == 1 else MultiLineString(paths)
    return None


ANA_CATALOG_ROOTS: tuple[str, ...] = (
    "https://portal1.snirh.gov.br/server/rest/services",
    "https://www.snirh.gov.br/arcgis/rest/services",
)
ANA_CATALOG_FOLDER_HINTS: tuple[str, ...] = (
    "dados_abertos",
    "dadosabertos",
    "sre",
    "hosted",
    "cnarh",
    "outorgas",
    "snirh",
)


def _infer_tipo_captacao_from_name(service_name: str) -> str:
    """Infer standardized ``tipo_captacao`` label from an ANA REST service name."""
    low = _strip_accents_lower(service_name)
    is_sub = any(k in low for k in ("subterran", "poco", "urucuia", "aquifero"))
    is_sup = any(k in low for k in ("superfic", "rio", "captac"))
    is_est = "estadua" in low or "inema" in low
    is_fed = "federa" in low or "uniao" in low

    if is_sub and is_est:
        return "SUBTERRANEA_ESTADUAL"
    if is_sub and is_fed:
        return "SUBTERRANEA_FEDERAL"
    if is_sup and is_est:
        return "SUPERFICIAL_ESTADUAL"
    if is_sup and is_fed:
        return "SUPERFICIAL_FEDERAL"
    if is_sub:
        return "SUBTERRANEA_CNARH"
    if is_sup:
        return "SUPERFICIAL_CNARH"
    return "CNARH_OUTORGA"


class ArcGISRestClient:
    """Resilient client for ANA SNIRH ArcGIS FeatureServer / MapServer services."""

    def __init__(self, timeout_s: int = 60, retries: int = 3, page_size: int = 1000) -> None:
        self.timeout_s = timeout_s
        self.page_size = page_size
        self.session = requests.Session()
        retry_cfg = Retry(
            total=retries,
            backoff_factor=1.5,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET", "POST"),
        )
        adapter = HTTPAdapter(max_retries=retry_cfg)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self.session.headers.update({"User-Agent": "matopiba-pivot-audit/0.1 (geospatial-etl)"})

    def _get_json(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        resp = self.session.get(url, params=params, timeout=self.timeout_s)
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, dict) and "error" in payload:
            err = payload["error"]
            raise RuntimeError(f"ArcGIS REST error on {url}: {err}")
        return payload

    def discover_catalog_services(
        self,
        root_urls: Sequence[str] = ANA_CATALOG_ROOTS,
        name_keywords: Sequence[str] = ("outorga", "cnarh"),
        folder_hints: Sequence[str] = ANA_CATALOG_FOLDER_HINTS,
    ) -> list[tuple[str, str, str]]:
        """Query ``?f=pjson`` across ANA REST directories to discover active FeatureServer/MapServer URLs.

        Returns a deduplicated list of ``(service_url, service_name, tipo_captacao)``.
        """
        discovered_by_key: dict[str, tuple[str, str, str, int]] = {}
        kw_lower = tuple(_strip_accents_lower(k) for k in name_keywords)
        hint_lower = tuple(_strip_accents_lower(h) for h in folder_hints)

        def _scan_dir(base_url: str, folder: str = "") -> list[str]:
            target = f"{base_url.rstrip('/')}/{folder}" if folder else base_url.rstrip("/")
            try:
                payload = self._get_json(target, params={"f": "pjson"})
            except Exception as exc:
                LOGGER.debug("REST directory listing unavailable at %s: %s", target, exc)
                return []

            for svc in payload.get("services", []):
                svc_name = str(svc.get("name", ""))
                svc_type = str(svc.get("type", ""))
                if svc_type not in ("FeatureServer", "MapServer"):
                    continue
                norm_name = _strip_accents_lower(svc_name)
                if not any(kw in norm_name for kw in kw_lower):
                    continue

                svc_url = f"{base_url.rstrip('/')}/{svc_name}/{svc_type}"
                # Deduplicate same service name, preferring FeatureServer (priority 2) over MapServer (1)
                priority = 2 if svc_type == "FeatureServer" else 1
                dedup_key = f"{base_url.rstrip('/')}::{norm_name}"
                prev = discovered_by_key.get(dedup_key)
                if prev is None or priority > prev[3]:
                    discovered_by_key[dedup_key] = (
                        svc_url,
                        svc_name,
                        _infer_tipo_captacao_from_name(svc_name),
                        priority,
                    )

            return [str(f) for f in payload.get("folders", [])]

        for root in root_urls:
            LOGGER.info("Scanning ANA REST catalog: [cyan]%s?f=pjson[/cyan]", root)
            root_folders = _scan_dir(root)
            # Prioritize known folders + any folder matching outorga/cnarh/sre/dadosabertos
            to_scan: list[str] = []
            seen_f: set[str] = set()
            for folder in root_folders:
                f_low = _strip_accents_lower(folder)
                if any(h in f_low for h in hint_lower) or any(kw in f_low for kw in kw_lower):
                    if folder not in seen_f:
                        to_scan.append(folder)
                        seen_f.add(folder)
            # Also probe SRE explicitly if not listed at root
            if "SRE" not in seen_f:
                to_scan.append("SRE")

            for folder in to_scan:
                _scan_dir(root, folder=folder)

        results = [(u, n, tc) for (u, n, tc, _) in discovered_by_key.values()]
        LOGGER.info("Dynamic ANA REST discovery found [bold green]%d[/bold green] outorga/CNARH services.", len(results))
        for u, _, tc in results:
            LOGGER.info("  -> [%s] %s", tc, u)
        return results

    def discover_ana_hub_datasets(
        self,
        hub_search_url: str,
        queries: Sequence[str] = ("outorgas CNARH", "outorgas estaduais", "outorgas subterraneas"),
    ) -> list[dict[str, str]]:
        """Query ANA Open Data Portal Hub API for FeatureServer, GeoJSON, or zipped CSV links."""
        found: list[dict[str, str]] = []
        seen_urls: set[str] = set()

        for q in queries:
            try:
                payload = self._get_json(hub_search_url, params={"q": q, "limit": 15})
            except Exception as exc:
                LOGGER.warning("ANA Open Data Hub search failed for '%s': %s", q, exc)
                continue

            for feat in payload.get("features", []):
                props = feat.get("properties") or {}
                title = str(props.get("title") or props.get("name") or q)
                title_low = _strip_accents_lower(title)
                if not any(k in title_low for k in ("outorga", "cnarh", "captac", "interferenc")):
                    continue

                candidate_links: list[str] = []
                for field in ("url", "source", "accessURL", "downloadURL"):
                    val = props.get(field)
                    if isinstance(val, str) and val.startswith("http"):
                        candidate_links.append(val)
                for link in feat.get("links") or []:
                    href = link.get("href") if isinstance(link, dict) else None
                    if isinstance(href, str) and href.startswith("http"):
                        if any(ext in href.lower() for ext in ("featureserver", "mapserver", "geojson", ".csv", ".zip")):
                            candidate_links.append(href)

                for link_url in candidate_links:
                    if link_url in seen_urls:
                        continue
                    seen_urls.add(link_url)
                    found.append(
                        {
                            "title": title,
                            "url": link_url,
                            "tipo_captacao": _infer_tipo_captacao_from_name(title),
                        }
                    )
        return found

    def download_hub_file_as_gdf(
        self,
        url: str,
        lat_candidates: Sequence[str],
        lon_candidates: Sequence[str],
        label: str,
    ) -> gpd.GeoDataFrame:
        """Download a GeoJSON, CSV, or zipped CSV/SHP from ANA Open Data Hub into a GeoDataFrame."""
        resp = self.session.get(url, timeout=max(self.timeout_s, 120))
        resp.raise_for_status()
        low_url = url.lower()

        if "geojson" in low_url or resp.headers.get("Content-Type", "").startswith("application/geo+json"):
            payload = resp.json()
            feats = payload.get("features", []) if isinstance(payload, dict) else []
            return gpd.GeoDataFrame.from_features(feats, crs="EPSG:4326") if feats else gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")

        if low_url.endswith(".zip") or "zip" in resp.headers.get("Content-Type", "").lower():
            with tempfile.TemporaryDirectory(prefix="ana_hub_") as tmpdir:
                tmp_path = Path(tmpdir)
                with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                    zf.extractall(tmp_path)
                for vec in list(tmp_path.rglob("*.gpkg")) + list(tmp_path.rglob("*.shp")) + list(tmp_path.rglob("*.geojson")):
                    return gpd.read_file(vec, engine="pyogrio")
                for csv_f in list(tmp_path.rglob("*.csv")) + list(tmp_path.rglob("*.txt")):
                    return _read_tabular_as_gdf(csv_f, lat_candidates, lon_candidates)
            return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")

        if ".csv" in low_url or "csv" in resp.headers.get("Content-Type", "").lower():
            with tempfile.TemporaryDirectory(prefix="ana_hub_") as tmpdir:
                csv_path = Path(tmpdir) / f"{re.sub(r'[^a-zA-Z0-9_]', '_', label)}.csv"
                csv_path.write_bytes(resp.content)
                return _read_tabular_as_gdf(csv_path, lat_candidates, lon_candidates)

        return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")

    def discover_ana_hub_service(
        self,
        hub_search_url: str,
        query: str,
        preferred_geom: str | None = None,
    ) -> str | None:
        """Query ANA's ArcGIS Hub API to locate an updated FeatureServer/MapServer URL."""
        try:
            payload = self._get_json(hub_search_url, params={"q": query, "limit": 10})
        except Exception as exc:
            LOGGER.warning("ANA Hub catalog lookup failed for '%s': %s", query, exc)
            return None

        for feature in payload.get("features", []):
            props = feature.get("properties", {})
            candidate_url = props.get("url") or props.get("source")
            if not candidate_url or not isinstance(candidate_url, str):
                continue
            if "FeatureServer" in candidate_url or "MapServer" in candidate_url:
                try:
                    resolved = self.resolve_layer_url(
                        candidate_url, layer_id=None, preferred_geom=preferred_geom
                    )
                    if resolved:
                        LOGGER.info("Discovered ANA Hub endpoint for '%s': %s", query, resolved)
                        return resolved
                except Exception:
                    continue
        return None

    def resolve_layer_url(
        self,
        service_url: str,
        layer_id: int | None = None,
        preferred_geom: str | None = None,
        preferred_keywords: Sequence[str] = (),
    ) -> str:
        """Resolve a FeatureServer/MapServer root URL to a concrete queryable layer URL."""
        clean_url = service_url.rstrip("/")
        if re.search(r"/(FeatureServer|MapServer)/\d+$", clean_url):
            return clean_url
        if layer_id is not None:
            return f"{clean_url}/{layer_id}"

        meta = self._get_json(clean_url, params={"f": "json"})
        layers = meta.get("layers", [])
        if not layers:
            raise RuntimeError(f"No layers advertised by ArcGIS service: {clean_url}")

        # Score candidate layers by name keywords and geometry type
        best_id: int | None = None
        best_score = -1
        for lyr in layers:
            lid = lyr.get("id")
            if lid is None:
                continue
            lname = _strip_accents_lower(lyr.get("name", ""))
            score = 0
            for kw in preferred_keywords:
                if kw in lname:
                    score += 5

            try:
                lyr_meta = self._get_json(f"{clean_url}/{lid}", params={"f": "json"})
            except Exception:
                continue

            geom_type = str(lyr_meta.get("geometryType", ""))
            if preferred_geom and preferred_geom.lower() in geom_type.lower():
                score += 10
            elif preferred_geom and geom_type:
                score -= 10

            if score > best_score:
                best_score = score
                best_id = int(lid)

        chosen = best_id if best_id is not None else int(layers[0]["id"])
        return f"{clean_url}/{chosen}"

    def _query_chunk(
        self,
        layer_url: str,
        params: dict[str, Any],
    ) -> gpd.GeoDataFrame:
        """Execute a single ArcGIS ``/query`` call, preferring GeoJSON with Esri JSON fallback."""
        query_url = f"{layer_url.rstrip('/')}/query"
        geojson_params = {**params, "f": "geojson", "outSR": "4326"}
        try:
            resp = self.session.post(query_url, data=geojson_params, timeout=self.timeout_s)
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, dict) and "error" not in payload and "features" in payload:
                feats = payload["features"]
                if not feats:
                    return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
                return gpd.GeoDataFrame.from_features(feats, crs="EPSG:4326")
        except Exception:
            pass

        # Fallback: standard Esri JSON (supported by every legacy MapServer/FeatureServer)
        esri_params = {**params, "f": "json", "outSR": "4326"}
        resp = self.session.post(query_url, data=esri_params, timeout=self.timeout_s)
        resp.raise_for_status()
        payload = resp.json()
        if "error" in payload:
            raise RuntimeError(f"ArcGIS /query error at {query_url}: {payload['error']}")

        features = payload.get("features", [])
        if not features:
            return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")

        records: list[dict[str, Any]] = []
        geoms: list[BaseGeometry | None] = []
        for feat in features:
            records.append(feat.get("attributes") or {})
            geoms.append(_esri_geometry_to_shapely(feat.get("geometry")))

        return gpd.GeoDataFrame(records, geometry=geoms, crs="EPSG:4326")

    def _query_esri_json_page(
        self,
        layer_url: str,
        params: dict[str, Any],
    ) -> tuple[gpd.GeoDataFrame, bool]:
        """Execute a single ``/query`` call returning ``(GeoDataFrame, exceededTransferLimit)``."""
        query_url = f"{layer_url.rstrip('/')}/query"
        esri_params = {**params, "f": "json", "outSR": "4326"}
        resp = self.session.post(query_url, data=esri_params, timeout=self.timeout_s)
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, dict) and "error" in payload:
            raise RuntimeError(f"ArcGIS /query error at {query_url}: {payload['error']}")

        features = payload.get("features", [])
        exceeded = bool(payload.get("exceededTransferLimit", False))
        if not features:
            return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326"), False

        records: list[dict[str, Any]] = []
        geoms: list[BaseGeometry | None] = []
        for feat in features:
            records.append(feat.get("attributes") or {})
            geoms.append(_esri_geometry_to_shapely(feat.get("geometry")))

        return gpd.GeoDataFrame(records, geometry=geoms, crs="EPSG:4326"), exceeded

    def fetch_layer_bbox(
        self,
        layer_url: str,
        bbox_wgs84: Sequence[float],
        where: str = "1=1",
        desc: str = "ArcGIS REST",
    ) -> gpd.GeoDataFrame:
        """Fetch all features intersecting ``bbox_wgs84`` via ``resultOffset`` + ``exceededTransferLimit``."""
        meta = self._get_json(layer_url, params={"f": "json"})
        max_records = int(meta.get("maxRecordCount") or self.page_size)
        batch_size = min(self.page_size, max(100, max_records))

        xmin, ymin, xmax, ymax = (float(v) for v in bbox_wgs84)
        spatial_params = {
            "where": where,
            "geometry": f"{xmin},{ymin},{xmax},{ymax}",
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "*",
            "returnGeometry": "true",
            "outSR": "4326",
        }

        # Primary strategy: standard ArcGIS pagination with resultOffset until exceededTransferLimit is False
        frames: list[gpd.GeoDataFrame] = []
        try:
            offset = 0
            with tqdm(desc=desc, unit="feat") as pbar:
                while True:
                    page_params = {
                        **spatial_params,
                        "resultOffset": offset,
                        "resultRecordCount": batch_size,
                    }
                    gdf_chunk, exceeded = self._query_esri_json_page(layer_url, page_params)
                    if gdf_chunk.empty:
                        break
                    frames.append(gdf_chunk)
                    fetched = len(gdf_chunk)
                    pbar.update(fetched)
                    offset += fetched
                    if not exceeded:
                        break
            if frames:
                return pd.concat(frames, ignore_index=True)
            LOGGER.info("[yellow]%s[/yellow]: 0 features returned in bounding box.", desc)
            return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
        except Exception as exc:
            LOGGER.debug("resultOffset pagination failed on %s (%s); falling back to returnIdsOnly...", desc, exc)

        # Fallback strategy: returnIdsOnly + chunked objectIds for legacy MapServer endpoints
        query_url = f"{layer_url.rstrip('/')}/query"
        id_resp = self.session.post(
            query_url,
            data={**spatial_params, "returnIdsOnly": "true", "f": "json"},
            timeout=self.timeout_s,
        )
        id_resp.raise_for_status()
        id_payload = id_resp.json()
        object_ids: list[int] = sorted(id_payload.get("objectIds") or [])

        if not object_ids:
            LOGGER.info("[yellow]%s[/yellow]: 0 features returned in bounding box.", desc)
            return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")

        frames = []
        chunk_n = min(batch_size, 500)
        with tqdm(total=len(object_ids), desc=f"{desc} (IDs)", unit="feat") as pbar:
            for idx in range(0, len(object_ids), chunk_n):
                batch_ids = object_ids[idx : idx + chunk_n]
                id_params = {
                    "objectIds": ",".join(str(oid) for oid in batch_ids),
                    "outFields": "*",
                    "returnGeometry": "true",
                    "outSR": "4326",
                }
                gdf_chunk, _ = self._query_esri_json_page(layer_url, id_params)
                if not gdf_chunk.empty:
                    frames.append(gdf_chunk)
                pbar.update(len(batch_ids))

        if not frames:
            return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
        return pd.concat(frames, ignore_index=True)


def _find_matching_column(columns: Iterable[str], candidates: Sequence[str]) -> str | None:
    """Return the first column whose normalized name matches or contains a candidate."""
    norm_map = {_strip_accents_lower(col): col for col in columns}
    for cand in candidates:
        if cand in norm_map:
            return norm_map[cand]
    for cand in candidates:
        for norm_col, orig_col in norm_map.items():
            if cand in norm_col:
                return orig_col
    return None


def _read_tabular_as_gdf(
    file_path: Path,
    lat_candidates: Sequence[str],
    lon_candidates: Sequence[str],
    default_crs: str = "EPSG:4326",
) -> gpd.GeoDataFrame:
    """Load a CSV/XLSX table (e.g. INEMA-BA or CNARH40 export) into a Point GeoDataFrame."""
    suffix = file_path.suffix.lower()
    df: pd.DataFrame | None = None
    if suffix in {".xlsx", ".xls"}:
        df = pd.read_excel(file_path)
    else:
        for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                df = pd.read_csv(file_path, sep=None, engine="python", encoding=enc)
                break
            except Exception:
                continue
    if df is None or df.empty:
        LOGGER.warning("Could not parse tabular file or file is empty: %s", file_path)
        return gpd.GeoDataFrame(geometry=[], crs=default_crs)

    lat_col = _find_matching_column(df.columns, lat_candidates)
    lon_col = _find_matching_column(df.columns, lon_candidates)
    if not lat_col or not lon_col:
        LOGGER.warning(
            "Skipping %s: unable to locate latitude/longitude columns in %s",
            file_path.name,
            list(df.columns),
        )
        return gpd.GeoDataFrame(geometry=[], crs=default_crs)

    lats = df[lat_col].apply(_parse_br_float)
    lons = df[lon_col].apply(_parse_br_float)
    valid_mask = lats.notna() & lons.notna() & lats.between(-35.0, 6.0) & lons.between(-75.0, -32.0)

    valid_df = df.loc[valid_mask].copy()
    if valid_df.empty:
        LOGGER.warning("No valid Brazil WGS84 coordinates found in %s", file_path.name)
        return gpd.GeoDataFrame(geometry=[], crs=default_crs)

    geoms = [
        Point(float(lon), float(lat))
        for lon, lat in zip(lons.loc[valid_mask], lats.loc[valid_mask], strict=True)
    ]
    gdf = gpd.GeoDataFrame(valid_df, geometry=geoms, crs=default_crs)
    gdf["source_file"] = file_path.name
    return gdf


def load_local_directory(
    directory: Path,
    target_crs: str,
    lat_candidates: Sequence[str],
    lon_candidates: Sequence[str],
    source_label: str,
) -> gpd.GeoDataFrame:
    """Recursively load all supported vector and tabular files from a local folder."""
    if not directory.exists():
        return gpd.GeoDataFrame(geometry=[], crs=target_crs)

    files = sorted(
        p
        for p in directory.rglob("*")
        if p.is_file() and p.suffix.lower() in (VECTOR_EXTENSIONS | TABULAR_EXTENSIONS)
    )
    if not files:
        return gpd.GeoDataFrame(geometry=[], crs=target_crs)

    frames: list[gpd.GeoDataFrame] = []
    for file_path in tqdm(files, desc=f"Local {source_label}", unit="file"):
        suffix = file_path.suffix.lower()
        try:
            if suffix in {".parquet", ".geoparquet"}:
                gdf = gpd.read_parquet(file_path)
            elif suffix in VECTOR_EXTENSIONS:
                gdf = gpd.read_file(file_path, engine="pyogrio")
            else:
                gdf = _read_tabular_as_gdf(file_path, lat_candidates, lon_candidates)

            if gdf.empty:
                continue
            gdf = ensure_crs(gdf, target_crs=target_crs)
            gdf["source_agency"] = source_label
            gdf["source_file"] = file_path.name
            frames.append(gdf)
            LOGGER.info("Loaded %d local features from %s", len(gdf), file_path.name)
        except Exception as exc:
            LOGGER.error("Failed reading local file %s: %s", file_path, exc)

    if not frames:
        return gpd.GeoDataFrame(geometry=[], crs=target_crs)
    return gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=target_crs)


def deduplicate_overlapping_pivots(
    gdf: gpd.GeoDataFrame,
    overlap_threshold: float = 0.25,
) -> gpd.GeoDataFrame:
    """Remove stacked historical duplicate polygons over the same physical pivot via STRtree.

    Never applies blind ``unary_union`` so tangent neighboring pivots remain distinct.
    If ``intersection_area / min(area_a, area_b) > overlap_threshold``, only the
    highest-priority (most recent year / largest area) polygon is retained.
    """
    if len(gdf) <= 1:
        return gdf.reset_index(drop=True)

    work = gdf.copy()
    n_before = len(work)

    # Filter or sort by latest temporal column if multiple survey years are stacked
    year_col = _find_matching_column(
        work.columns, ("ano_mapeamento", "ano_ref", "ano", "year", "dt_ref", "safra")
    )
    if year_col and year_col != "ano_referencia":
        years_num = pd.to_numeric(work[year_col], errors="coerce")
        if years_num.notna().any() and years_num.nunique(dropna=True) > 1:
            max_year = int(years_num.max())
            LOGGER.info(
                "Temporal column '%s' has multiple years (%s); prioritizing latest year %d.",
                year_col,
                sorted(years_num.dropna().astype(int).unique().tolist()),
                max_year,
            )
            work["_sort_year"] = years_num.fillna(-1).astype(float)
        else:
            work["_sort_year"] = 0.0
    else:
        work["_sort_year"] = 0.0

    work["_sort_area"] = work.geometry.area
    work = work.sort_values(["_sort_year", "_sort_area"], ascending=[False, False]).reset_index(drop=True)

    geoms = work.geometry.to_numpy()
    areas = work["_sort_area"].to_numpy(dtype=np.float64)
    tree = STRtree(geoms)

    suppressed: set[int] = set()
    kept_indices: list[int] = []

    for idx in range(len(geoms)):
        if idx in suppressed:
            continue
        kept_indices.append(idx)
        cand_indices = tree.query(geoms[idx], predicate="intersects")
        for c_raw in cand_indices:
            c_idx = int(c_raw)
            if c_idx <= idx or c_idx in suppressed:
                continue
            min_area = min(areas[idx], areas[c_idx])
            if min_area <= 0.0:
                continue
            inter_area = float(geoms[idx].intersection(geoms[c_idx]).area)
            if (inter_area / min_area) > overlap_threshold:
                suppressed.add(c_idx)

    deduped = work.iloc[kept_indices].drop(columns=["_sort_year", "_sort_area"]).reset_index(drop=True)
    LOGGER.info(
        "[bold cyan]pivots_ana spatial overlap deduplication (thr > %.2f)[/bold cyan]: "
        "[yellow]%d[/yellow] ANTES -> [bold green]%d[/bold green] DEPOIS (-%d polígonos empilhados removidos)",
        overlap_threshold,
        n_before,
        len(deduped),
        n_before - len(deduped),
    )
    return deduped


def standardize_pivots(
    gdf: gpd.GeoDataFrame,
    target_crs: str,
    clip_boundary: gpd.GeoDataFrame,
    min_area_ha: float,
    reference_year: int = 2022,
    overlap_threshold: float = 0.25,
) -> gpd.GeoDataFrame:
    """Validate ANA center-pivot polygons, deduplicate stacked historical overlaps, and compute hectares."""
    if gdf.empty:
        return gpd.GeoDataFrame(
            columns=["pivot_ref_id", "source_agency", "ano_referencia", "area_ha", "geometry"],
            geometry="geometry",
            crs=target_crs,
        )

    out = ensure_crs(gdf, target_crs=target_crs)
    out = clean_geometries(
        out,
        allowed_geom_types=("Polygon", "MultiPolygon"),
        min_area_m2=min_area_ha * 10_000.0,
    )
    # Keep pivots intersecting the configured buffered envelope (+12 km)
    out = gpd.sjoin(out, clip_boundary[["geometry"]], how="inner", predicate="intersects")
    out = out.drop(columns=["index_right"], errors="ignore").drop_duplicates(subset=["geometry"])
    out = out.reset_index(drop=True)

    # Critical fix: eliminate stacked multi-year ANA polygons over the same physical pivot
    out = deduplicate_overlapping_pivots(out, overlap_threshold=overlap_threshold)

    id_col = _find_matching_column(out.columns, ("fid", "id_1", "objectid", "id", "codigo"))
    if id_col:
        out["pivot_ref_id"] = out[id_col].astype(str)
    else:
        out["pivot_ref_id"] = [f"ANA_PIV_{i:06d}" for i in range(len(out))]

    if "source_agency" not in out.columns:
        out["source_agency"] = f"ANA_SNIRH_{reference_year}"

    out["ano_referencia"] = int(reference_year)
    out["area_ha"] = (out.geometry.area / 10_000.0).round(3)
    return out[["pivot_ref_id", "source_agency", "ano_referencia", "area_ha", "geometry"]]


CORRENTINA_ANCHOR_WGS84: tuple[float, float] = (-44.636, -13.343)


def _find_exact_or_ci_col(columns: Iterable[str], name: str) -> str | None:
    """Return column matching ``name`` case-insensitively, or None."""
    target = name.lower()
    for col in columns:
        if str(col).lower() == target:
            return str(col)
    return None


def load_local_ottobacias_nivel6(
    gpkg_path: Path,
    target_crs: str,
    anchor_lon_lat: tuple[float, float] = CORRENTINA_ANCHOR_WGS84,
) -> gpd.GeoDataFrame:
    """Load ANA BHO Level-6 Ottobacias from local GeoPackage and filter to Rio Corrente/Correntina prefix.

    Locates the polygon containing ``Point(-44.636, -13.343)`` (WGS84), extracts the first
    4 Pfafstetter digits of ``wts_cd_pfafstetterbasin`` (e.g. ``7644``), and retains ONLY
    Level-6 sub-basins starting with that 4-digit prefix (excluding Tocantins ``64...``).
    """
    gdf = gpd.read_file(gpkg_path, engine="pyogrio")
    gdf = ensure_crs(gdf, target_crs=target_crs, fallback_source_crs="EPSG:4326")
    gdf = clean_geometries(gdf, allowed_geom_types=("Polygon", "MultiPolygon"), min_area_m2=10_000.0)

    code_col = _find_exact_or_ci_col(gdf.columns, "wts_cd_pfafstetterbasin") or _find_matching_column(
        gdf.columns, ("wts_cd_pfafstetterbasin", "cobacia", "cod_bacia", "ottobacia")
    )
    if not code_col:
        raise KeyError(
            f"Coluna 'wts_cd_pfafstetterbasin' não encontrada em {gpkg_path}. Colunas: {list(gdf.columns)}"
        )

    area_col = _find_exact_or_ci_col(gdf.columns, "wts_gm_area") or _find_matching_column(
        gdf.columns, ("wts_gm_area", "nuareacont", "area_km2")
    )
    curso_col = _find_matching_column(gdf.columns, ("cocursodag", "wts_cd_pfafstetterwatercourse", "norio", "rio"))

    gdf["cobacia"] = gdf[code_col].astype(str).str.strip()
    if area_col:
        parsed_area = pd.to_numeric(gdf[area_col], errors="coerce")
        fallback_area = gdf.geometry.area / 1_000_000.0
        gdf["area_km2"] = parsed_area.fillna(fallback_area).round(4)
    else:
        gdf["area_km2"] = (gdf.geometry.area / 1_000_000.0).round(4)
    gdf["cocursodag"] = gdf[curso_col].astype(str).str.strip() if curso_col else "NA"

    # Anchor point in Correntina (WGS84 -> target_crs)
    anchor_pt = (
        gpd.GeoSeries([Point(anchor_lon_lat[0], anchor_lon_lat[1])], crs="EPSG:4326")
        .to_crs(target_crs)
        .iloc[0]
    )
    containing = gdf[gdf.geometry.contains(anchor_pt)]
    if containing.empty:
        containing = gdf[gdf.geometry.intersects(anchor_pt)]
    if containing.empty:
        # Nearest fallback if anchor falls on a boundary vertex
        dists = gdf.geometry.distance(anchor_pt)
        containing = gdf.loc[[dists.idxmin()]]

    anchor_code = str(containing.iloc[0]["cobacia"]).strip()
    prefix3 = anchor_code[:3]
    filtered = gdf[gdf["cobacia"].str.startswith(prefix3)].copy()
    filtered = filtered.drop_duplicates(subset=["cobacia"]).reset_index(drop=True)
    filtered["cobacia_n4"] = filtered["cobacia"].astype(str).str[:4]

    LOGGER.info(
        "[bold green]Ottobacias Nível 6 locais[/bold green] (%s): âncora %s -> cobacia=%s -> prefixo [bold cyan]%s[/bold cyan] -> "
        "[bold green]%d[/bold green] sub-bacias (%.1f km²)",
        gpkg_path.name,
        anchor_lon_lat,
        anchor_code,
        prefix3,
        len(filtered),
        float(filtered["area_km2"].sum()),
    )
    return filtered[["cobacia", "cobacia_n4", "cocursodag", "area_km2", "geometry"]]


def load_local_pivots_ana_2022(
    shp_path: Path,
    ottobacias: gpd.GeoDataFrame,
    target_crs: str,
    buffer_m: float = 2000.0,
    min_area_ha: float = 2.0,
    overlap_threshold: float = 0.25,
) -> gpd.GeoDataFrame:
    """Load official ANA 2022 center pivots shapefile, clip to ottobacias (+2 km), and preserve metadata."""
    gdf = gpd.read_file(shp_path, engine="pyogrio")
    gdf = ensure_crs(gdf, target_crs=target_crs, fallback_source_crs="EPSG:4326")
    gdf = clean_geometries(
        gdf,
        allowed_geom_types=("Polygon", "MultiPolygon"),
        min_area_m2=min_area_ha * 10_000.0,
    )

    clip_geom = ottobacias.geometry.union_all().buffer(buffer_m)
    clip_gdf = gpd.GeoDataFrame({"name": ["otto_buf"]}, geometry=[clip_geom], crs=target_crs)
    clipped = gpd.sjoin(gdf, clip_gdf[["geometry"]], how="inner", predicate="intersects")
    clipped = clipped.drop(columns=["index_right"], errors="ignore").reset_index(drop=True)
    clipped = deduplicate_overlapping_pivots(clipped, overlap_threshold=overlap_threshold)

    hect_col = _find_exact_or_ci_col(clipped.columns, "Hectares")
    mun_col = _find_exact_or_ci_col(clipped.columns, "MUNIC_NOME")
    din_col = _find_exact_or_ci_col(clipped.columns, "din_classF")
    id_col = _find_matching_column(clipped.columns, ("fid", "id_1", "objectid", "id", "codigo"))

    clipped["pivot_ref_id"] = (
        clipped[id_col].astype(str) if id_col else [f"ANA22_{i:06d}" for i in range(len(clipped))]
    )
    clipped["source_agency"] = "ANA_2022_LOCAL"
    clipped["ano_referencia"] = 2022
    clipped["area_ha"] = (clipped.geometry.area / 10_000.0).round(3)
    clipped["Hectares"] = (
        pd.to_numeric(clipped[hect_col], errors="coerce").fillna(clipped["area_ha"]).round(3)
        if hect_col
        else clipped["area_ha"]
    )
    clipped["MUNIC_NOME"] = clipped[mun_col].astype(str).str.strip() if mun_col else "NA"
    clipped["din_classF"] = clipped[din_col].astype(str).str.strip() if din_col else "NA"

    cols = [
        "pivot_ref_id",
        "source_agency",
        "ano_referencia",
        "area_ha",
        "Hectares",
        "MUNIC_NOME",
        "din_classF",
        "geometry",
    ]
    LOGGER.info(
        "[bold green]Pivôs Oficiais ANA 2022 locais[/bold green] (%s, buffer +%.1f km): "
        "[bold green]%d[/bold green] pivôs únicos (%.1f ha)",
        shp_path.name,
        buffer_m / 1000.0,
        len(clipped),
        float(clipped["area_ha"].sum()) if not clipped.empty else 0.0,
    )
    return clipped[cols].reset_index(drop=True)


ALLOWED_DEFERIMENTO_STATUSES: frozenset[str] = frozenset({"outorgado", "uso insignificante"})
VIGENCIA_CUTOFF_DATE: pd.Timestamp = pd.Timestamp("2025-08-01")


def _standardize_local_outorgas_file(
    file_path: Path,
    tipo_captacao: str,
    target_crs: str,
    is_superficial_ana_gpkg: bool = False,
) -> gpd.GeoDataFrame:
    """Map local INEMA/CNARH (subterrânea SHP) or ANA (superficial GPKG) permits with strict legal filtering."""
    gdf = gpd.read_file(file_path, engine="pyogrio")
    gdf = ensure_crs(gdf, target_crs=target_crs, fallback_source_crs="EPSG:4326")
    gdf = clean_geometries(gdf)
    if gdf.empty:
        return gpd.GeoDataFrame(geometry=[], crs=target_crs)
    if not set(gdf.geometry.geom_type.unique()).issubset({"Point"}):
        gdf["geometry"] = gdf.geometry.representative_point()

    def _col(*names: str) -> pd.Series:
        for nm in names:
            c = _find_exact_or_ci_col(gdf.columns, nm)
            if c is not None:
                return gdf[c]
        return pd.Series([np.nan] * len(gdf), index=gdf.index)

    # Filtro jurídico estrito de deferimento: apenas Outorgado ou Uso Insignificante
    status_series = _col("tsp_ds").fillna("").astype(str).str.strip()
    status_norm = status_series.apply(_strip_accents_lower)
    deferido_mask = status_norm.isin(ALLOWED_DEFERIMENTO_STATUSES)
    n_raw = len(gdf)
    gdf = gdf.loc[deferido_mask].copy().reset_index(drop=True)
    status_raw = status_series.loc[deferido_mask].reset_index(drop=True)
    LOGGER.info(
        "Filtro jurídico de deferimento (%s — %s): %d brutas -> [bold green]%d deferidas[/bold green] "
        "(-%d indeferidas/inválidas descartadas)",
        tipo_captacao,
        file_path.name,
        n_raw,
        len(gdf),
        n_raw - len(gdf),
    )
    if gdf.empty:
        return gpd.GeoDataFrame(geometry=[], crs=target_crs)

    permit_raw = _col("int_cd", "int_nu_cnarh", "int_nu_cna", "out_nu_processo", "objectid")
    permit_ids = [
        str(v).strip() if (pd.notna(v) and str(v).strip() not in ("", "None", "nan")) else f"PERMIT_{tipo_captacao[:3]}_{i:06d}"
        for i, v in enumerate(permit_raw)
    ]

    if is_superficial_ana_gpkg:
        flow_m3_h = pd.to_numeric(_col("int_qt_vazaomedia", "int_qt_v_1", "int_qt_vaz"), errors="coerce").fillna(0.0).astype(float)
        vol_m3_ano = pd.to_numeric(_col("int_qt_volumeanual", "int_qt_vol"), errors="coerce").fillna(0.0).astype(float)
        user_res = _col("emp_nm_responsavel", "emp_nm_res")
        user_emp = _col("emp_nm_empreendimento", "emp_nm_emp")
        valid_col = _col("out_dt_outorgafinal", "out_dt_out")
        valid_raw = valid_col.fillna("NA").astype(str).str.strip()
        # Coluna oficial ANA: outorga_valida (GPKG) ou outorga_va (SHP DBF 10 chars) == 1 -> vigente; 0 -> vencida
        out_valida_col = _find_exact_or_ci_col(gdf.columns, "outorga_valida") or _find_exact_or_ci_col(
            gdf.columns, "outorga_va"
        )
        if out_valida_col is not None:
            vigente_series = pd.to_numeric(gdf[out_valida_col], errors="coerce").fillna(0).astype(int) == 1
        else:
            valid_dt = pd.to_datetime(valid_col.astype(str).str.slice(0, 10), format="mixed", dayfirst=True, errors="coerce")
            vigente_series = (valid_dt >= VIGENCIA_CUTOFF_DATE) | valid_dt.isna()
        default_agency = "ANA"
    else:
        flow_m3_h = pd.to_numeric(_col("int_qt_vaz", "int_qt_vazaomedia"), errors="coerce").fillna(0.0).astype(float)
        vol_m3_ano = pd.to_numeric(_col("int_qt_vol", "int_qt_volumeanual"), errors="coerce").fillna(0.0).astype(float)
        user_res = _col("emp_nm_res", "emp_nm_responsavel")
        user_emp = _col("emp_nm_emp", "emp_nm_empreendimento")
        valid_col = _col("out_dt_out", "out_dt_outorgafinal")
        valid_raw = valid_col.fillna("NA").astype(str).str.strip()
        valid_until_dt = pd.to_datetime(valid_col, dayfirst=True, errors="coerce")
        vigente_series = (valid_until_dt >= VIGENCIA_CUTOFF_DATE) | valid_until_dt.isna()
        default_agency = "INEMA"

    purpose_raw = _col("tfn_ds").fillna("NA").astype(str).str.strip()
    purpose_norm = purpose_raw.apply(lambda s: _strip_accents_lower(s).upper())
    is_irrig = purpose_norm.str.contains("IRRIG", na=False)
    finalidade = np.where(
        is_irrig,
        "IRRIGACAO",
        np.where(purpose_norm.isin(("", "NA", "NAN", "NONE")), "NAO_INFORMADA", purpose_norm),
    )

    user_clean = user_res.where(
        user_res.notna() & (~user_res.astype(str).str.strip().isin(("", "None", "nan"))),
        user_emp,
    ).fillna("NA").astype(str).str.strip()

    agency_raw = _col("org_nm").fillna(default_agency).astype(str).str.strip()
    agency_raw = agency_raw.replace({"": default_agency, "None": default_agency, "nan": default_agency})

    tipo_upper = tipo_captacao.upper()
    out = gpd.GeoDataFrame(
        {
            "permit_id": permit_ids,
            "flow_m3_h": flow_m3_h.round(3),
            "vazao_m3_h": flow_m3_h.round(3),
            "volume_m3_ano": vol_m3_ano.round(2),
            "purpose": purpose_raw,
            "finalidade": finalidade,
            "is_irrigacao": is_irrig.astype(bool),
            "status": status_raw,
            "vigente": vigente_series.astype(bool).values,
            "valid_until": valid_raw,
            "user_name": user_clean,
            "source_agency": agency_raw,
            "tipo_captacao": tipo_upper,
            "origem_manancial": tipo_upper,
            "water_source_type": "SUBTERRANEA_URUCUIA" if tipo_upper == "SUBTERRANEA" else "SUPERFICIAL",
            "source_file": file_path.name,
        },
        geometry=gdf.geometry.values,
        crs=target_crs,
    )
    return out


def load_local_outorgas_inema_cnarh(
    sub_shp_path: Path,
    sup_gpkg_path: Path,
    external_dir: Path,
    ottobacias: gpd.GeoDataFrame,
    target_crs: str,
    filter_cfg: dict[str, Any],
    buffer_m: float = 3000.0,
    sup_fed_shp_path: Path | None = None,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Load unified local underground (INEMA SHP) + superficial (ANA GPKG + Federal SHP) permits clipped to ottobacias (+3 km).

    Returns ``(outorgas_all_deferidas, outorgas_irrigacao_vigentes, outorgas_irrigacao_vencidas)``.
    """
    frames: list[gpd.GeoDataFrame] = []
    if sub_shp_path.is_file():
        sub_gdf = _standardize_local_outorgas_file(
            sub_shp_path,
            tipo_captacao="SUBTERRANEA",
            target_crs=target_crs,
            is_superficial_ana_gpkg=False,
        )
        if not sub_gdf.empty:
            frames.append(sub_gdf)

    if sup_gpkg_path.is_file():
        sup_gdf = _standardize_local_outorgas_file(
            sup_gpkg_path,
            tipo_captacao="SUPERFICIAL",
            target_crs=target_crs,
            is_superficial_ana_gpkg=True,
        )
        if not sup_gdf.empty:
            frames.append(sup_gdf)

    if sup_fed_shp_path is not None and sup_fed_shp_path.is_file():
        sup_fed_gdf = _standardize_local_outorgas_file(
            sup_fed_shp_path,
            tipo_captacao="SUPERFICIAL",
            target_crs=target_crs,
            is_superficial_ana_gpkg=True,
        )
        if not sup_fed_gdf.empty:
            frames.append(sup_fed_gdf)
    elif not sup_gpkg_path.is_file() and external_dir.is_dir():
        for sup_shp in sorted(external_dir.rglob("*superficia*.shp")):
            if sub_shp_path.exists() and sup_shp.resolve() == sub_shp_path.resolve():
                continue
            sup_gdf = _standardize_local_outorgas_file(
                sup_shp,
                tipo_captacao="SUPERFICIAL",
                target_crs=target_crs,
                is_superficial_ana_gpkg=True,
            )
            if not sup_gdf.empty:
                frames.append(sup_gdf)

    std_cols = [
        "permit_id",
        "flow_m3_h",
        "vazao_m3_h",
        "volume_m3_ano",
        "purpose",
        "finalidade",
        "is_irrigacao",
        "status",
        "vigente",
        "valid_until",
        "user_name",
        "source_agency",
        "tipo_captacao",
        "origem_manancial",
        "water_source_type",
        "source_file",
        "geometry",
    ]
    if not frames:
        empty = gpd.GeoDataFrame(columns=std_cols, geometry="geometry", crs=target_crs)
        return empty, empty.copy(), empty.copy()

    combined = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=target_crs)

    # Spatial clip to ottobacias + 3 km buffer (captures river-border intakes)
    clip_geom = ottobacias.geometry.union_all().buffer(buffer_m)
    clip_gdf = gpd.GeoDataFrame({"name": ["otto_buf_3km"]}, geometry=[clip_geom], crs=target_crs)
    combined = gpd.sjoin(combined, clip_gdf[["geometry"]], how="inner", predicate="intersects")
    combined = combined.drop(columns=["index_right"], errors="ignore")

    # Prioritize vigente=True and higher flow_m3_h before deduplicating so expired copies never shadow active ones
    combined = combined.sort_values(["vigente", "flow_m3_h"], ascending=[False, False]).reset_index(drop=True)

    # Strict deduplication: permit_id + tipo_captacao, then 1 m coordinate dedup in EPSG:31983
    has_real_id = ~combined["permit_id"].astype(str).str.startswith("PERMIT_")
    real_df = combined.loc[has_real_id].drop_duplicates(subset=["permit_id", "tipo_captacao"])
    synth_df = combined.loc[~has_real_id]
    combined = gpd.GeoDataFrame(pd.concat([real_df, synth_df], ignore_index=True), crs=target_crs)
    combined = combined.sort_values(["vigente", "flow_m3_h"], ascending=[False, False]).reset_index(drop=True)

    combined["_x_1m"] = np.rint(combined.geometry.x).astype(np.int64)
    combined["_y_1m"] = np.rint(combined.geometry.y).astype(np.int64)
    combined = combined.drop_duplicates(subset=["_x_1m", "_y_1m", "tipo_captacao"]).drop(columns=["_x_1m", "_y_1m"])
    combined = combined[std_cols].reset_index(drop=True)

    irrig_all = combined[combined["is_irrigacao"]].copy()
    irrig_vigentes = irrig_all[irrig_all["vigente"]].copy().reset_index(drop=True)
    irrig_vencidas = irrig_all[~irrig_all["vigente"]].copy().reset_index(drop=True)

    sub_q = float(irrig_vigentes.loc[irrig_vigentes["tipo_captacao"] == "SUBTERRANEA", "flow_m3_h"].sum())
    sup_q = float(irrig_vigentes.loc[irrig_vigentes["tipo_captacao"] == "SUPERFICIAL", "flow_m3_h"].sum())
    LOGGER.info(
        "[bold green]Outorgas unificadas (ottobacias + %.1f km)[/bold green]: %d deferidas | "
        "[bold cyan]%d IRRIGACAO VIGENTES[/bold cyan] (Sub=%.1f + Sup=%.1f = [bold green]%.1f m³/h[/bold green]) | "
        "[yellow]%d IRRIGACAO VENCIDAS[/yellow]",
        buffer_m / 1000.0,
        len(combined),
        len(irrig_vigentes),
        sub_q,
        sup_q,
        sub_q + sup_q,
        len(irrig_vencidas),
    )
    return combined, irrig_vigentes, irrig_vencidas


def standardize_ottobacias(
    gdf: gpd.GeoDataFrame,
    target_crs: str,
    aoi_boundary: gpd.GeoDataFrame,
    prefixes: Sequence[str],
) -> gpd.GeoDataFrame:
    """Validate BHO Ottobacias polygons and harmonize Pfafstetter identifiers."""
    if gdf.empty:
        return gpd.GeoDataFrame(
            columns=["cobacia", "cocursodag", "area_km2", "geometry"],
            geometry="geometry",
            crs=target_crs,
        )

    out = ensure_crs(gdf, target_crs=target_crs)
    out = clean_geometries(out, allowed_geom_types=("Polygon", "MultiPolygon"), min_area_m2=10_000)

    cobacia_col = _find_matching_column(out.columns, ("cobacia", "cod_bacia", "ottobacia", "nu_bacia"))
    curso_col = _find_matching_column(out.columns, ("cocursodag", "curso", "rio", "no_rio"))

    out["cobacia"] = (
        out[cobacia_col].astype(str).str.strip()
        if cobacia_col
        else [f"BHO_{i:05d}" for i in range(len(out))]
    )
    out["cocursodag"] = out[curso_col].astype(str).str.strip() if curso_col else "NA"

    if prefixes:
        prefix_tuple = tuple(str(p) for p in prefixes)
        matched = out[out["cobacia"].str.startswith(prefix_tuple)]
        if not matched.empty:
            out = matched
        else:
            LOGGER.warning(
                "No Ottobacias matched prefixes %s; retaining spatial AOI intersection.",
                prefixes,
            )

    out = gpd.sjoin(out, aoi_boundary[["geometry"]], how="inner", predicate="intersects")
    out = out.drop(columns=["index_right"], errors="ignore").drop_duplicates(subset=["cobacia"])
    out["area_km2"] = (out.geometry.area / 1_000_000.0).round(4)
    return out[["cobacia", "cocursodag", "area_km2", "geometry"]].reset_index(drop=True)


def standardize_outorgas(
    frames: list[gpd.GeoDataFrame],
    target_crs: str,
    aoi_boundary: gpd.GeoDataFrame,
    filter_cfg: dict[str, Any],
    search_buffer_m: float = 3000.0,
    keep_all_purposes: bool = False,
) -> gpd.GeoDataFrame:
    """Harmonize ANA/CNARH and INEMA-BA water permits, preserving superficial/subterrânea & finalidade.

    Applies a spatial buffer (default 3 km beyond the AOI boundary) so valid permits
    located slightly outside the basin box still match border pivots within the 2 km
    adduction radius during audit (Module 05).
    """
    std_cols = [
        "permit_id",
        "source_agency",
        "origem_manancial",
        "dominio",
        "tipo_captacao",
        "user_name",
        "water_source_type",
        "finalidade",
        "is_irrigacao",
        "purpose",
        "status",
        "vazao_m3_h",
        "valid_until",
        "source_file",
        "geometry",
    ]
    non_empty = [f for f in frames if f is not None and not f.empty]
    if not non_empty:
        return gpd.GeoDataFrame(columns=std_cols, geometry="geometry", crs=target_crs)

    purpose_kws = tuple(_strip_accents_lower(k) for k in filter_cfg.get("purpose_keywords", ["irrig"]))
    excluded_statuses = tuple(
        _strip_accents_lower(s) for s in filter_cfg.get("excluded_statuses", [])
    )

    normalized_parts: list[gpd.GeoDataFrame] = []
    for raw in non_empty:
        gdf = ensure_crs(raw, target_crs=target_crs)
        gdf = clean_geometries(gdf)
        if gdf.empty:
            continue
        # Convert non-point permit geometries (if any) to representative point
        if not set(gdf.geometry.geom_type.unique()).issubset({"Point"}):
            gdf["geometry"] = gdf.geometry.representative_point()

        id_col = _find_matching_column(
            gdf.columns,
            ("int_nu_cnarh", "cnarh", "nu_cnarh", "out_nu_processo", "out_nu_ato", "int_cd", "processo", "portaria", "num_outorga", "codigo", "objectid", "id"),
        )
        user_col = _find_matching_column(
            gdf.columns, ("emp_nm_empreendimento", "emp_nm_responsavel", "usuario", "requerente", "empreendimento", "nome", "razao", "titular")
        )
        purpose_col = _find_matching_column(
            gdf.columns, ("tfn_ds", "dad_ds_finalidade", "fin_ds", "ds_finalid", "finalidade_uso", "tpu_ds", "finalidade", "uso", "tipologia", "atividade", "ds_finalidade")
        )
        status_col = _find_matching_column(
            gdf.columns, ("tsp_ds", "situacao", "status", "vigencia", "ds_situacao", "st_outorga")
        )
        source_type_col = _find_matching_column(
            gdf.columns,
            ("tsu_ds", "tnp_ds", "tch_ds", "tipo_interferencia", "manancial", "captacao", "corpo_hidrico", "aquifero", "origem"),
        )
        flow_col = _find_matching_column(
            gdf.columns, ("int_qt_vazaomedia", "int_qt_vazaomaxima", "vazao", "m3_h", "m3h", "q_outorg", "nu_vazao", "volume")
        )
        valid_col = _find_matching_column(
            gdf.columns, ("out_dt_outorgafinal", "validade", "vencimento", "dt_fim", "data_fim", "fim_vigencia")
        )

        agency = (
            gdf["source_agency"].astype(str)
            if "source_agency" in gdf.columns
            else pd.Series(["ANA_CNARH"] * len(gdf), index=gdf.index)
        )
        src_file = (
            gdf["source_file"].astype(str)
            if "source_file" in gdf.columns
            else pd.Series(["remote_rest"] * len(gdf), index=gdf.index)
        )
        tipo_capt = (
            gdf["tipo_captacao"].astype(str)
            if "tipo_captacao" in gdf.columns
            else pd.Series(["NAO_INFORMADO"] * len(gdf), index=gdf.index)
        )
        orig_man = (
            gdf["origem_manancial"].astype(str)
            if "origem_manancial" in gdf.columns
            else pd.Series([""] * len(gdf), index=gdf.index)
        )
        dom_col = (
            gdf["dominio"].astype(str)
            if "dominio" in gdf.columns
            else pd.Series(["ESTADUAL"] * len(gdf), index=gdf.index)
        )

        norm = gpd.GeoDataFrame(
            {
                "permit_id": (
                    gdf[id_col].astype(str)
                    if id_col
                    else [f"PERMIT_{i:06d}" for i in range(len(gdf))]
                ),
                "source_agency": agency,
                "origem_manancial": orig_man,
                "dominio": dom_col,
                "tipo_captacao": tipo_capt,
                "user_name": gdf[user_col].astype(str) if user_col else "NA",
                "water_source_type": (
                    gdf[source_type_col].astype(str) if source_type_col else "NA"
                ),
                "purpose": gdf[purpose_col].astype(str) if purpose_col else "NA",
                "status": gdf[status_col].astype(str) if status_col else "VIGENTE_PRESUMIDA",
                "vazao_m3_h": (
                    gdf[flow_col].apply(_parse_br_float).astype(float)
                    if flow_col
                    else pd.Series([np.nan] * len(gdf), dtype=float)
                ),
                "valid_until": gdf[valid_col].astype(str) if valid_col else "NA",
                "source_file": src_file,
            },
            geometry=gdf.geometry.values,
            crs=target_crs,
        )

        # Classify groundwater (Aquifero Urucuia / pocos) vs surface water using both metadata & tipo_captacao
        def _classify_source(row_src: str, row_tipo: str) -> str:
            low = _strip_accents_lower(f"{row_src} {row_tipo}")
            if any(k in low for k in ("subterran", "poco", "urucuia", "tubular", "aquifero")):
                return "SUBTERRANEA_URUCUIA"
            if any(k in low for k in ("superfic", "rio", "riacho", "barragem", "canal", "acude")):
                return "SUPERFICIAL"
            return "NAO_ESPECIFICADO"

        norm["water_source_type"] = [
            _classify_source(s, f"{t} {om}")
            for s, t, om in zip(norm["water_source_type"], norm["tipo_captacao"], norm["origem_manancial"], strict=True)
        ]
        norm["origem_manancial"] = [
            om if om in ("SUBTERRANEA", "SUPERFICIAL") else ("SUBTERRANEA" if w == "SUBTERRANEA_URUCUIA" else "SUPERFICIAL")
            for om, w in zip(norm["origem_manancial"], norm["water_source_type"], strict=True)
        ]

        # Standardize finalidade (accent-free uppercase; 'IRRIGACAO' whenever 'irrig' matches)
        def _is_irrig_purpose(val: str) -> bool:
            low = _strip_accents_lower(val)
            return any(kw in low for kw in purpose_kws)

        has_purpose = norm["purpose"].apply(lambda v: _strip_accents_lower(v) not in ("", "na", "nan", "none"))
        norm["is_irrigacao"] = norm["purpose"].apply(_is_irrig_purpose)
        norm["finalidade"] = [
            "IRRIGACAO" if irr else (_strip_accents_lower(p).upper() if has_p else "NAO_INFORMADA")
            for irr, p, has_p in zip(norm["is_irrigacao"], norm["purpose"], has_purpose, strict=True)
        ]

        # Filter to irrigation permits unless keep_all_purposes=True (when purpose metadata is populated)
        if not keep_all_purposes and has_purpose.any():
            norm = norm[norm["is_irrigacao"]]

        # Exclude expired, cancelled, or revoked permits
        if excluded_statuses and not norm.empty:
            not_excluded = norm["status"].apply(
                lambda s: not any(ex in _strip_accents_lower(s) for ex in excluded_statuses)
            )
            norm = norm[not_excluded]

        normalized_parts.append(norm)

    if not normalized_parts:
        return gpd.GeoDataFrame(columns=std_cols, geometry="geometry", crs=target_crs)

    combined = gpd.GeoDataFrame(pd.concat(normalized_parts, ignore_index=True), crs=target_crs)

    # Spatial clip to buffered AOI so border pivots still see nearby permits
    buffered_aoi = aoi_boundary.copy()
    buffered_aoi["geometry"] = buffered_aoi.geometry.buffer(search_buffer_m)
    combined = gpd.sjoin(combined, buffered_aoi[["geometry"]], how="inner", predicate="intersects")
    combined = combined.drop(columns=["index_right"], errors="ignore")

    # Strict deduplication:
    # 1. By real CNARH/process permit_id + origem_manancial
    has_real_id = ~combined["permit_id"].astype(str).str.startswith("PERMIT_")
    real_id_df = combined.loc[has_real_id].drop_duplicates(subset=["permit_id", "origem_manancial"])
    synth_id_df = combined.loc[~has_real_id]
    combined = gpd.GeoDataFrame(pd.concat([real_id_df, synth_id_df], ignore_index=True), crs=target_crs)

    # 2. Geometric + origem_manancial deduplication at 1 m precision in EPSG:31983
    combined["_x_1m"] = np.rint(combined.geometry.x).astype(np.int64)
    combined["_y_1m"] = np.rint(combined.geometry.y).astype(np.int64)
    combined = combined.drop_duplicates(subset=["_x_1m", "_y_1m", "origem_manancial"]).drop(
        columns=["_x_1m", "_y_1m"]
    )
    return combined[std_cols].reset_index(drop=True)


def _is_arcgis_rest_service(url: str | None) -> bool:
    """Return True if URL points to a concrete ArcGIS FeatureServer or MapServer endpoint."""
    if not url or not isinstance(url, str):
        return False
    return "featureserver" in url.lower() or "mapserver" in url.lower()


def _fetch_remote_with_fallback(
    client: ArcGISRestClient,
    service_cfg: dict[str, Any],
    hub_search_url: str,
    bbox_wgs84: Sequence[float],
    preferred_geom: str,
    preferred_keywords: Sequence[str],
    label: str,
    use_hub_fallback: bool = True,
) -> gpd.GeoDataFrame:
    """Attempt primary ANA ArcGIS REST fetch, then fallback_url/fallback_layer_id, then ANA Hub."""
    url = service_cfg.get("url")
    fallback_url = service_cfg.get("fallback_url")
    layer_id = service_cfg.get("layer_id")
    fallback_layer_id = service_cfg.get("fallback_layer_id")
    where = service_cfg.get("where", "1=1")
    hub_query = service_cfg.get("hub_query", label)

    candidates: list[tuple[str, int | None, str]] = []
    if _is_arcgis_rest_service(url):
        candidates.append((str(url), layer_id, "primary"))
        if fallback_layer_id is not None and fallback_layer_id != layer_id:
            candidates.append((str(url), int(fallback_layer_id), "fallback_layer"))
    if _is_arcgis_rest_service(fallback_url):
        candidates.append((str(fallback_url), layer_id, "fallback_url"))

    for cand_url, cand_layer, tag in candidates:
        try:
            resolved_url = client.resolve_layer_url(
                cand_url,
                layer_id=cand_layer,
                preferred_geom=preferred_geom,
                preferred_keywords=preferred_keywords,
            )
            LOGGER.info("Querying ANA REST [%s/%s]: %s", label, tag, resolved_url)
            gdf = client.fetch_layer_bbox(resolved_url, bbox_wgs84, where=where, desc=label)
            if not gdf.empty:
                return gdf
        except Exception as exc:
            LOGGER.warning("REST endpoint [%s/%s] failed (%s).", label, tag, exc)

    if use_hub_fallback and hub_search_url:
        discovered = client.discover_ana_hub_service(hub_search_url, hub_query, preferred_geom=preferred_geom)
        if discovered:
            try:
                return client.fetch_layer_bbox(discovered, bbox_wgs84, where=where, desc=f"{label} (Hub)")
            except Exception as exc:
                LOGGER.error("Discovered ANA Hub endpoint also failed for %s: %s", label, exc)

    LOGGER.warning(
        "Remote ingestion unavailable for [bold]%s[/bold]. Place local SHP/GPKG/CSV files in data/raw/external/.",
        label,
    )
    return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")


def _collect_outorgas_frames(
    client: ArcGISRestClient,
    cfg: dict[str, Any],
    aoi_bbox: Sequence[float],
    skip_remote: bool = False,
) -> tuple[list[gpd.GeoDataFrame], list[str]]:
    """Collect outorgas from configured URLs, dynamic ANA REST catalog discovery, Hub fallback, and local files."""
    crs_metric: str = cfg["project"]["crs_metric"]
    paths = cfg["paths"]
    ing_cfg = cfg["ingestion"]
    filter_cfg = ing_cfg["outorga_filters"]
    lat_cols = filter_cfg["lat_columns"]
    lon_cols = filter_cfg["lon_columns"]
    hub_url = ing_cfg["ana_hub_search_url"]
    services = ing_cfg["services"]

    permit_frames: list[gpd.GeoDataFrame] = []
    queried_urls: set[str] = set()
    active_sources: list[str] = []

    if not skip_remote:
        # Query ONLY the 3 fast, proven portal1.snirh.gov.br endpoints (no slow legacy SRE/www scan)
        outorgas_sources = services.get("outorgas_sources")
        if isinstance(outorgas_sources, dict):
            for src_key, src_cfg in outorgas_sources.items():
                tipo_cap = str(src_cfg.get("tipo_captacao", src_key.upper()))
                origem_man = str(
                    src_cfg.get(
                        "origem_manancial",
                        "SUBTERRANEA" if "subterran" in _strip_accents_lower(src_key) else "SUPERFICIAL",
                    )
                )
                dominio = str(
                    src_cfg.get(
                        "dominio",
                        "FEDERAL" if "federal" in _strip_accents_lower(src_key) else "ESTADUAL",
                    )
                )
                remote_src = _fetch_remote_with_fallback(
                    client,
                    src_cfg,
                    hub_url,
                    aoi_bbox,
                    preferred_geom="Point",
                    preferred_keywords=("captacao", "outorga", "cnarh", "uso", "poco"),
                    label=f"CNARH_{src_key}",
                    use_hub_fallback=False,
                )
                if not remote_src.empty:
                    remote_src["source_agency"] = "ANA_CNARH"
                    remote_src["tipo_captacao"] = tipo_cap
                    remote_src["origem_manancial"] = origem_man
                    remote_src["dominio"] = dominio
                    remote_src["source_file"] = f"portal1_{src_key}"
                    permit_frames.append(remote_src)
                    active_sources.append(f"{src_key} ({len(remote_src)})")

    # Local complementary files (CNARH40 + INEMA-BA / Urucuia wells)
    local_cnarh = load_local_directory(
        Path(paths["external_outorgas_cnarh_dir"]), crs_metric, lat_cols, lon_cols, "ANA_CNARH_LOCAL"
    )
    if not local_cnarh.empty:
        if "tipo_captacao" not in local_cnarh.columns:
            local_cnarh["tipo_captacao"] = "CNARH_LOCAL"
        if "dominio" not in local_cnarh.columns:
            local_cnarh["dominio"] = "FEDERAL"
        permit_frames.append(local_cnarh)
        active_sources.append(f"local_cnarh ({len(local_cnarh)})")

    local_inema = load_local_directory(
        Path(paths["external_outorgas_inema_dir"]), crs_metric, lat_cols, lon_cols, "INEMA_BA"
    )
    if not local_inema.empty:
        if "tipo_captacao" not in local_inema.columns:
            local_inema["tipo_captacao"] = "ESTADUAL_INEMA_BA"
        if "dominio" not in local_inema.columns:
            local_inema["dominio"] = "ESTADUAL"
        permit_frames.append(local_inema)
        active_sources.append(f"local_inema ({len(local_inema)})")

    return permit_frames, active_sources


def _print_outorgas_summary(outorgas_clean: gpd.GeoDataFrame, output_gpkg: Path, active_sources: list[str]) -> None:
    """Print detailed Rich summary of superficial vs subterrânea outorgas in Correntina."""
    tbl = Table(title=f"Outorgas Bacia do Rio Correntina -> {output_gpkg} (layer='outorgas')", show_lines=True)
    tbl.add_column("Métrica / Categoria", style="cyan")
    tbl.add_column("Quantidade", justify="right", style="bold green")

    total = len(outorgas_clean)
    tbl.add_row("Total de outorgas válidas na AOI (+3 km)", str(total))
    if not outorgas_clean.empty:
        sup_n = int((outorgas_clean["water_source_type"] == "SUPERFICIAL").sum())
        sub_n = int((outorgas_clean["water_source_type"] == "SUBTERRANEA_URUCUIA").sum())
        other_n = total - sup_n - sub_n
        irrig_n = int(outorgas_clean["is_irrigacao"].sum()) if "is_irrigacao" in outorgas_clean.columns else total
        tbl.add_row("  • Captações Superficiais", str(sup_n))
        tbl.add_row("  • Captações Subterrâneas (Aquífero Urucuia / Poços)", str(sub_n))
        if other_n > 0:
            tbl.add_row("  • Tipo de manancial não especificado", str(other_n))
        tbl.add_row("  • Finalidade = IRRIGACAO", str(irrig_n))
        if "vazao_m3_h" in outorgas_clean.columns:
            valid_q = outorgas_clean["vazao_m3_h"].dropna()
            if not valid_q.empty:
                tbl.add_row(
                    "  • Vazão média outorgada total (m³/h)",
                    f"{float(valid_q.sum()):,.1f} ({len(valid_q)}/{total} com vazão)",
                )
        if "finalidade" in outorgas_clean.columns:
            top_fin = outorgas_clean["finalidade"].value_counts().head(5)
            fin_str = ", ".join(f"{k}: {int(v)}" for k, v in top_fin.items())
            tbl.add_row("  • Top 5 Finalidades", fin_str)
        for tc, cnt in outorgas_clean["tipo_captacao"].value_counts().items():
            tbl.add_row(f"  • Origem [{tc}]", str(int(cnt)))
    if active_sources:
        tbl.add_row("Fontes com retorno", "\n".join(active_sources[:8]))
    CONSOLE.print(tbl)


def run_outorgas_only(
    config_path: Path,
    skip_remote: bool = False,
    keep_all_purposes: bool = False,
) -> Path:
    """Safely update ONLY the ``outorgas`` and ``outorgas_irrigacao`` layers inside ``correntina_inputs.gpkg``."""
    cfg = load_config(config_path)
    crs_metric: str = cfg["project"]["crs_metric"]
    aoi_bbox: list[float] = cfg["aoi"]["bbox_wgs84"]
    paths = cfg["paths"]
    ing_cfg = cfg["ingestion"]
    output_gpkg = Path(paths["raw_gpkg"])

    sub_shp = Path(
        paths.get(
            "external_outorgas_sub_shp",
            "data/raw/external/outorgas_estaduais_subterraneas/outorgas_estaduais_subterraneas.shp",
        )
    )
    sup_gpkg = Path(
        paths.get(
            "external_outorgas_sup_gpkg",
            "data/raw/external/outorgas_superficiais_ana.gpkg",
        )
    )
    sup_fed_shp = Path(
        paths.get(
            "external_outorgas_sup_fed_shp",
            "data/raw/external/outorgas_federais_superficiais/outorgas_federais_superficiais.shp",
        )
    )
    ext_dir = Path(paths.get("external_dir", "data/raw/external"))
    otto_existing: gpd.GeoDataFrame | None = None
    if output_gpkg.is_file():
        try:
            otto_existing = ensure_crs(gpd.read_file(output_gpkg, layer="ottobacias", engine="pyogrio"), crs_metric)
        except Exception:
            otto_existing = None

    if (sub_shp.is_file() or sup_gpkg.is_file() or sup_fed_shp.is_file()) and otto_existing is not None and not otto_existing.empty:
        out_all, out_irrig_vig, out_irrig_venc = load_local_outorgas_inema_cnarh(
            sub_shp_path=sub_shp,
            sup_gpkg_path=sup_gpkg,
            external_dir=ext_dir,
            ottobacias=otto_existing,
            target_crs=crs_metric,
            filter_cfg=ing_cfg["outorga_filters"],
            buffer_m=3000.0,
            sup_fed_shp_path=sup_fed_shp,
        )
        write_gpkg_layer(out_all, output_gpkg, layer="outorgas")
        write_gpkg_layer(out_irrig_vig, output_gpkg, layer="outorgas_irrigacao")
        write_gpkg_layer(out_irrig_venc, output_gpkg, layer="outorgas_irrigacao_vencidas")
        src_list = [p.name for p in (sub_shp, sup_gpkg, sup_fed_shp) if p.is_file()]
        _print_outorgas_summary(out_irrig_vig, output_gpkg, src_list)
        return output_gpkg

    for key in ("external_outorgas_cnarh_dir", "external_outorgas_inema_dir"):
        Path(paths[key]).mkdir(parents=True, exist_ok=True)

    aoi_gdf = bbox_to_gdf(aoi_bbox, target_crs=crs_metric, name=cfg["aoi"]["name"])
    client = ArcGISRestClient(
        timeout_s=int(ing_cfg.get("http_timeout_s", 60)),
        retries=int(ing_cfg.get("http_retries", 3)),
        page_size=int(ing_cfg.get("page_size", 1000)),
    )

    permit_frames, active_sources = _collect_outorgas_frames(
        client=client, cfg=cfg, aoi_bbox=aoi_bbox, skip_remote=skip_remote
    )
    adduction_buffer = float(cfg["audit"]["adduction_buffer_m"]) + 1000.0
    outorgas_clean = standardize_outorgas(
        permit_frames,
        target_crs=crs_metric,
        aoi_boundary=aoi_gdf,
        filter_cfg=ing_cfg["outorga_filters"],
        search_buffer_m=adduction_buffer,
        keep_all_purposes=keep_all_purposes,
    )

    write_gpkg_layer(outorgas_clean, output_gpkg, layer="outorgas")
    out_irrig = (
        outorgas_clean[outorgas_clean["is_irrigacao"]].copy().reset_index(drop=True)
        if "is_irrigacao" in outorgas_clean.columns
        else outorgas_clean
    )
    write_gpkg_layer(out_irrig, output_gpkg, layer="outorgas_irrigacao")
    _print_outorgas_summary(outorgas_clean, output_gpkg, active_sources)
    return output_gpkg


def _build_buffered_pivot_envelope(
    train_gdf: gpd.GeoDataFrame,
    otto_gdf: gpd.GeoDataFrame | None,
    crs_metric: str,
    buffer_m: float = 12_000.0,
) -> tuple[gpd.GeoDataFrame, list[float]]:
    """Expand the training/ottobacia footprint by ``+buffer_m`` (default +12 km) to avoid border clipping."""
    parts = [train_gdf.geometry.union_all()]
    if otto_gdf is not None and not otto_gdf.empty:
        parts.append(ensure_crs(otto_gdf, crs_metric).geometry.union_all())
    buffered_geom = gpd.GeoSeries(parts, crs=crs_metric).union_all().buffer(buffer_m)
    buffered_gdf = gpd.GeoDataFrame({"name": [f"pivots_buffer_{int(buffer_m)}m"]}, geometry=[buffered_geom], crs=crs_metric)
    minx, miny, maxx, maxy = buffered_gdf.to_crs("EPSG:4326").total_bounds
    return buffered_gdf, [float(minx), float(miny), float(maxx), float(maxy)]


def run_pivots_only(
    config_path: Path,
    skip_remote: bool = False,
) -> Path:
    """Safely update ONLY the ``pivots_ana`` layer (+12 km buffer) in ``correntina_inputs.gpkg``."""
    cfg = load_config(config_path)
    crs_metric: str = cfg["project"]["crs_metric"]
    aoi_bbox: list[float] = cfg["aoi"]["bbox_wgs84"]
    train_bbox: list[float] = cfg["aoi"].get("training_bbox_wgs84", aoi_bbox)
    paths = cfg["paths"]
    ing_cfg = cfg["ingestion"]
    filter_cfg = ing_cfg["outorga_filters"]
    lat_cols = filter_cfg["lat_columns"]
    lon_cols = filter_cfg["lon_columns"]
    pivot_buffer_m = float(ing_cfg.get("pivot_buffer_m", 12_000.0))

    Path(paths["external_pivots_dir"]).mkdir(parents=True, exist_ok=True)
    train_gdf = bbox_to_gdf(train_bbox, target_crs=crs_metric, name="western_bahia_training_region")

    output_gpkg = Path(paths["raw_gpkg"])
    prev_pivot_count = 0
    otto_existing: gpd.GeoDataFrame | None = None
    if output_gpkg.is_file():
        try:
            prev_pivot_count = len(gpd.read_file(output_gpkg, layer="pivots_ana", engine="pyogrio"))
        except Exception:
            prev_pivot_count = 0
        try:
            otto_existing = gpd.read_file(output_gpkg, layer="ottobacias", engine="pyogrio")
        except Exception:
            otto_existing = None

    # Priority local ANA 2022 shapefile if present
    local_ana_shp = Path(
        paths.get(
            "external_pivots_ana_shp",
            "data/raw/external/ANA_PivosCentrais_2022_BR_env_Metadados/ANA_PivosCentrais_2022_BR_env.shp",
        )
    )
    if local_ana_shp.is_file() and otto_existing is not None and not otto_existing.empty:
        pivots_clean = load_local_pivots_ana_2022(
            shp_path=local_ana_shp,
            ottobacias=ensure_crs(otto_existing, crs_metric),
            target_crs=crs_metric,
            buffer_m=2000.0,
            min_area_ha=float(ing_cfg.get("min_pivot_area_ha", 2.0)),
            overlap_threshold=float(ing_cfg.get("pivot_overlap_dedup_threshold", 0.25)),
        )
        write_gpkg_layer(pivots_clean, output_gpkg, layer="pivots_ana")
        return output_gpkg

    ref_year = int(ing_cfg["services"]["pivots_ana"].get("reference_year", 2022))
    buffered_gdf, expanded_bbox_wgs84 = _build_buffered_pivot_envelope(
        train_gdf=train_gdf,
        otto_gdf=otto_existing,
        crs_metric=crs_metric,
        buffer_m=pivot_buffer_m,
    )
    LOGGER.info(
        "Fetching pivots_ana (ano-base %d) with +%.1f km boundary buffer -> WGS84 bbox=%s",
        ref_year,
        pivot_buffer_m / 1000.0,
        [round(v, 4) for v in expanded_bbox_wgs84],
    )

    client = ArcGISRestClient(
        timeout_s=int(ing_cfg.get("http_timeout_s", 15)),
        retries=int(ing_cfg.get("http_retries", 2)),
        page_size=int(ing_cfg.get("page_size", 1000)),
    )
    hub_url = ing_cfg["ana_hub_search_url"]
    services = ing_cfg["services"]

    pivot_frames: list[gpd.GeoDataFrame] = []
    if not skip_remote:
        remote_pivots = _fetch_remote_with_fallback(
            client,
            services["pivots_ana"],
            hub_url,
            expanded_bbox_wgs84,
            preferred_geom="Polygon",
            preferred_keywords=("pivo", "irrig"),
            label=f"ANA Pivots {ref_year} (+12km)",
        )
        if not remote_pivots.empty:
            remote_pivots["source_agency"] = f"ANA_SNIRH_{ref_year}"
            pivot_frames.append(remote_pivots)

    local_pivots = load_local_directory(
        Path(paths["external_pivots_dir"]), crs_metric, lat_cols, lon_cols, "LOCAL_PIVOTS"
    )
    if not local_pivots.empty:
        pivot_frames.append(local_pivots)

    pivots_raw = (
        gpd.GeoDataFrame(
            pd.concat([ensure_crs(f, crs_metric) for f in pivot_frames], ignore_index=True),
            crs=crs_metric,
        )
        if pivot_frames
        else gpd.GeoDataFrame(geometry=[], crs=crs_metric)
    )
    overlap_thr = float(ing_cfg.get("pivot_overlap_dedup_threshold", 0.25))
    pivots_clean = standardize_pivots(
        pivots_raw,
        target_crs=crs_metric,
        clip_boundary=buffered_gdf,
        min_area_ha=float(ing_cfg.get("min_pivot_area_ha", 2.0)),
        reference_year=ref_year,
        overlap_threshold=overlap_thr,
    )

    write_gpkg_layer(pivots_clean, output_gpkg, layer="pivots_ana")
    LOGGER.info(
        "[bold green]Updated 'pivots_ana' (ano-base oficial=%d, buffer +%.1f km)[/bold green]: "
        "%d antes -> [bold]%d[/bold] pivôs agora (%.1f ha) -> %s",
        ref_year,
        pivot_buffer_m / 1000.0,
        prev_pivot_count,
        len(pivots_clean),
        float(pivots_clean["area_ha"].sum()) if not pivots_clean.empty else 0.0,
        output_gpkg,
    )
    return output_gpkg


def run_ingestion(
    config_path: Path,
    skip_remote: bool = False,
    keep_all_purposes: bool = False,
) -> Path:
    """Execute full vector ingestion and write clean layers to ``correntina_inputs.gpkg``."""
    cfg = load_config(config_path)
    crs_metric: str = cfg["project"]["crs_metric"]
    aoi_bbox: list[float] = cfg["aoi"]["bbox_wgs84"]
    train_bbox: list[float] = cfg["aoi"].get("training_bbox_wgs84", aoi_bbox)
    paths = cfg["paths"]
    ing_cfg = cfg["ingestion"]
    filter_cfg = ing_cfg["outorga_filters"]
    lat_cols = filter_cfg["lat_columns"]
    lon_cols = filter_cfg["lon_columns"]

    # Ensure external drop-in folders exist so users know exactly where to drop INEMA/CNARH files
    for key in (
        "external_pivots_dir",
        "external_ottobacias_dir",
        "external_outorgas_cnarh_dir",
        "external_outorgas_inema_dir",
    ):
        Path(paths[key]).mkdir(parents=True, exist_ok=True)

    aoi_gdf = bbox_to_gdf(aoi_bbox, target_crs=crs_metric, name=cfg["aoi"]["name"])
    train_gdf = bbox_to_gdf(train_bbox, target_crs=crs_metric, name="western_bahia_training_region")

    client = ArcGISRestClient(
        timeout_s=int(ing_cfg.get("http_timeout_s", 60)),
        retries=int(ing_cfg.get("http_retries", 3)),
        page_size=int(ing_cfg.get("page_size", 1000)),
    )
    hub_url = ing_cfg["ana_hub_search_url"]
    services = ing_cfg["services"]

    # 1. Ottobacias Nível 6 (Prioridade total para arquivo local oficial em data/raw/external/)
    local_otto_gpkg = Path(
        paths.get("external_ottobacias_gpkg", "data/raw/external/geoft_bho_ach_otto_nivel_06.gpkg")
    )
    if local_otto_gpkg.is_file():
        otto_clean = load_local_ottobacias_nivel6(
            gpkg_path=local_otto_gpkg,
            target_crs=crs_metric,
            anchor_lon_lat=CORRENTINA_ANCHOR_WGS84,
        )
    else:
        otto_frames: list[gpd.GeoDataFrame] = []
        local_otto = load_local_directory(
            Path(paths["external_ottobacias_dir"]), crs_metric, lat_cols, lon_cols, "LOCAL_BHO"
        )
        if not local_otto.empty:
            otto_frames.append(local_otto)
            LOGGER.info("Using local Ottobacias from %s (%d features).", paths["external_ottobacias_dir"], len(local_otto))
        elif not skip_remote:
            remote_otto = _fetch_remote_with_fallback(
                client,
                services["ottobacias_bho"],
                hub_url,
                aoi_bbox,
                preferred_geom="Polygon",
                preferred_keywords=("ottobacia", "contribuicao", "bacia", "subbacia"),
                label="ANA BHO Ottobacias",
            )
            if not remote_otto.empty:
                otto_frames.append(remote_otto)

        otto_raw = (
            gpd.GeoDataFrame(
                pd.concat([ensure_crs(f, crs_metric) for f in otto_frames], ignore_index=True),
                crs=crs_metric,
            )
            if otto_frames
            else gpd.GeoDataFrame(geometry=[], crs=crs_metric)
        )
        otto_clean = standardize_ottobacias(
            otto_raw,
            target_crs=crs_metric,
            aoi_boundary=aoi_gdf,
            prefixes=cfg["aoi"].get("ottobacia_prefixes", []),
        )

    # 2. Pivôs Oficiais ANA 2022 (Prioridade total para shapefile local oficial em data/raw/external/)
    local_ana_shp = Path(
        paths.get(
            "external_pivots_ana_shp",
            "data/raw/external/ANA_PivosCentrais_2022_BR_env_Metadados/ANA_PivosCentrais_2022_BR_env.shp",
        )
    )
    overlap_thr = float(ing_cfg.get("pivot_overlap_dedup_threshold", 0.25))
    if local_ana_shp.is_file() and not otto_clean.empty:
        pivots_clean = load_local_pivots_ana_2022(
            shp_path=local_ana_shp,
            ottobacias=otto_clean,
            target_crs=crs_metric,
            buffer_m=2000.0,
            min_area_ha=float(ing_cfg.get("min_pivot_area_ha", 2.0)),
            overlap_threshold=overlap_thr,
        )
    else:
        pivot_buffer_m = float(ing_cfg.get("pivot_buffer_m", 12_000.0))
        buffered_pivot_gdf, expanded_bbox_wgs84 = _build_buffered_pivot_envelope(
            train_gdf=train_gdf,
            otto_gdf=otto_clean,
            crs_metric=crs_metric,
            buffer_m=pivot_buffer_m,
        )
        pivot_frames: list[gpd.GeoDataFrame] = []
        if not skip_remote:
            remote_pivots = _fetch_remote_with_fallback(
                client,
                services["pivots_ana"],
                hub_url,
                expanded_bbox_wgs84,
                preferred_geom="Polygon",
                preferred_keywords=("pivo", "irrig"),
                label="ANA Pivots (+12km)",
            )
            if not remote_pivots.empty:
                remote_pivots["source_agency"] = "ANA_SNIRH"
                pivot_frames.append(remote_pivots)

        local_pivots = load_local_directory(
            Path(paths["external_pivots_dir"]), crs_metric, lat_cols, lon_cols, "LOCAL_PIVOTS"
        )
        if not local_pivots.empty:
            pivot_frames.append(local_pivots)

        pivots_raw = (
            gpd.GeoDataFrame(
                pd.concat([ensure_crs(f, crs_metric) for f in pivot_frames], ignore_index=True),
                crs=crs_metric,
            )
            if pivot_frames
            else gpd.GeoDataFrame(geometry=[], crs=crs_metric)
        )
        ref_year = int(services["pivots_ana"].get("reference_year", 2022))
        pivots_clean = standardize_pivots(
            pivots_raw,
            target_crs=crs_metric,
            clip_boundary=buffered_pivot_gdf,
            min_area_ha=float(ing_cfg.get("min_pivot_area_ha", 2.0)),
            reference_year=ref_year,
            overlap_threshold=overlap_thr,
        )

    # 3. Outorgas Unificadas Subterrânea (INEMA SHP) + Superficial (ANA GPKG) com filtro jurídico de vigência
    local_out_sub_shp = Path(
        paths.get(
            "external_outorgas_sub_shp",
            "data/raw/external/outorgas_estaduais_subterraneas/outorgas_estaduais_subterraneas.shp",
        )
    )
    local_out_sup_gpkg = Path(
        paths.get(
            "external_outorgas_sup_gpkg",
            "data/raw/external/outorgas_superficiais_ana.gpkg",
        )
    )
    local_out_sup_fed_shp = Path(
        paths.get(
            "external_outorgas_sup_fed_shp",
            "data/raw/external/outorgas_federais_superficiais/outorgas_federais_superficiais.shp",
        )
    )
    ext_dir = Path(paths.get("external_dir", "data/raw/external"))
    active_sources: list[str] = []
    if (local_out_sub_shp.is_file() or local_out_sup_gpkg.is_file() or local_out_sup_fed_shp.is_file()) and not otto_clean.empty:
        outorgas_clean, outorgas_irrig, outorgas_irrig_vencidas = load_local_outorgas_inema_cnarh(
            sub_shp_path=local_out_sub_shp,
            sup_gpkg_path=local_out_sup_gpkg,
            external_dir=ext_dir,
            ottobacias=otto_clean,
            target_crs=crs_metric,
            filter_cfg=filter_cfg,
            buffer_m=3000.0,
            sup_fed_shp_path=local_out_sup_fed_shp,
        )
        if local_out_sub_shp.is_file():
            active_sources.append(f"local_sub:{local_out_sub_shp.name}")
        if local_out_sup_gpkg.is_file():
            active_sources.append(f"local_sup:{local_out_sup_gpkg.name}")
        if local_out_sup_fed_shp.is_file():
            active_sources.append(f"local_sup_fed:{local_out_sup_fed_shp.name}")
    else:
        permit_frames, active_sources = _collect_outorgas_frames(
            client=client, cfg=cfg, aoi_bbox=aoi_bbox, skip_remote=skip_remote
        )
        adduction_buffer = float(cfg["audit"]["adduction_buffer_m"]) + 1000.0
        outorgas_clean = standardize_outorgas(
            permit_frames,
            target_crs=crs_metric,
            aoi_boundary=aoi_gdf,
            filter_cfg=filter_cfg,
            search_buffer_m=adduction_buffer,
            keep_all_purposes=keep_all_purposes,
        )
        if "vigente" not in outorgas_clean.columns:
            outorgas_clean["vigente"] = True
        outorgas_irrig = (
            outorgas_clean[outorgas_clean["is_irrigacao"] & outorgas_clean["vigente"]].copy().reset_index(drop=True)
            if "is_irrigacao" in outorgas_clean.columns
            else outorgas_clean.copy()
        )
        outorgas_irrig_vencidas = (
            outorgas_clean[outorgas_clean["is_irrigacao"] & (~outorgas_clean["vigente"])].copy().reset_index(drop=True)
            if "is_irrigacao" in outorgas_clean.columns
            else outorgas_clean.iloc[:0].copy()
        )

    # 4. Write clean GeoPackage from scratch (removes stale legacy layers & schema drift)
    output_gpkg = Path(paths["raw_gpkg"])
    if output_gpkg.exists():
        output_gpkg.unlink()
    write_gpkg_layer(aoi_gdf, output_gpkg, layer="aoi_boundary")
    write_gpkg_layer(train_gdf, output_gpkg, layer="training_boundary")
    write_gpkg_layer(otto_clean, output_gpkg, layer="ottobacias")
    write_gpkg_layer(pivots_clean, output_gpkg, layer="pivots_ana")
    write_gpkg_layer(outorgas_clean, output_gpkg, layer="outorgas")
    write_gpkg_layer(outorgas_irrig, output_gpkg, layer="outorgas_irrigacao")
    write_gpkg_layer(outorgas_irrig_vencidas, output_gpkg, layer="outorgas_irrigacao_vencidas")

    # Rich terminal summary table
    summary = Table(title=f"Ingestion Summary -> {output_gpkg}", show_lines=True)
    summary.add_column("Layer", style="cyan", no_wrap=True)
    summary.add_column("Features", justify="right", style="bold green")
    summary.add_column("CRS", style="magenta")
    summary.add_column("Highlights")

    pivot_ha = float(pivots_clean["area_ha"].sum()) if not pivots_clean.empty else 0.0
    sup_n = int((outorgas_clean["tipo_captacao"] == "SUPERFICIAL").sum()) if (not outorgas_clean.empty and "tipo_captacao" in outorgas_clean.columns) else 0
    sub_n = int((outorgas_clean["tipo_captacao"] == "SUBTERRANEA").sum()) if (not outorgas_clean.empty and "tipo_captacao" in outorgas_clean.columns) else 0
    vig_q = float(outorgas_irrig["flow_m3_h"].sum()) if (not outorgas_irrig.empty and "flow_m3_h" in outorgas_irrig.columns) else 0.0
    summary.add_row("aoi_boundary", str(len(aoi_gdf)), crs_metric, cfg["aoi"]["name"])
    summary.add_row("training_boundary", str(len(train_gdf)), crs_metric, "Western Bahia training extent")
    summary.add_row("pivots_ana", str(len(pivots_clean)), crs_metric, f"Total area: {pivot_ha:,.1f} ha")
    summary.add_row("ottobacias", str(len(otto_clean)), crs_metric, "BHO Nível 6 (prefixo 764)")
    summary.add_row(
        "outorgas",
        str(len(outorgas_clean)),
        crs_metric,
        f"Deferidas -> Superficiais: {sup_n} | Subterrâneas: {sub_n}" if not outorgas_clean.empty else "No permits loaded yet",
    )
    summary.add_row(
        "outorgas_irrigacao",
        str(len(outorgas_irrig)),
        crs_metric,
        f"VIGENTES -> {vig_q:,.1f} m³/h",
    )
    summary.add_row(
        "outorgas_irrigacao_vencidas",
        str(len(outorgas_irrig_vencidas)),
        crs_metric,
        "Deferidas de irrigação vencidas (histórico)",
    )
    CONSOLE.print(summary)
    if active_sources:
        _print_outorgas_summary(outorgas_irrig, output_gpkg, active_sources)
    return output_gpkg


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ingest ANA pivots, BHO Ottobacias, and CNARH/INEMA-BA water permits."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/project_config.yaml"),
        help="Path to project_config.yaml",
    )
    parser.add_argument(
        "--skip-remote",
        action="store_true",
        help="Skip remote ANA ArcGIS REST calls and ingest only local files in data/raw/external/.",
    )
    parser.add_argument(
        "--only-pivots",
        action="store_true",
        help="Safely update ONLY the 'pivots_ana' layer (+12 km buffer) in correntina_inputs.gpkg.",
    )
    parser.add_argument(
        "--only-outorgas",
        action="store_true",
        help="Safely update ONLY the 'outorgas' layer in correntina_inputs.gpkg without touching pivots_ana or ottobacias.",
    )
    parser.add_argument(
        "--keep-all-purposes",
        action="store_true",
        help="Retain all water-use purposes (marking finalidade='Irrigação' vs others) instead of filtering strictly to irrigation.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.only_pivots:
        run_pivots_only(config_path=args.config, skip_remote=args.skip_remote)
    elif args.only_outorgas:
        run_outorgas_only(
            config_path=args.config,
            skip_remote=args.skip_remote,
            keep_all_purposes=args.keep_all_purposes,
        )
    else:
        run_ingestion(
            config_path=args.config,
            skip_remote=args.skip_remote,
            keep_all_purposes=args.keep_all_purposes,
        )


if __name__ == "__main__":
    main()
