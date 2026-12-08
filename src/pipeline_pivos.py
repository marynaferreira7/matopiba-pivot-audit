"""Pipeline modular de treinamento (03), inferência em bacia (04) e auditoria hídrica (05).

Executa com CLI ``--step [train|infer|audit|all]`` consumindo ``configs/project_config.yaml``:
- ``train``: Treina ``yolo11l-seg.pt`` em FP16 com fallback automático de OOM na RTX 4060.
- ``infer``: Janela deslizante 640x640 (overlap 25%) sobre o mosaico VRT Sentinel-2,
  normalização radiométrica determinística, Spatial NMS (STRtree) e cálculo de NDVI seco.
- ``audit``: Cruzamento espacial (``sjoin_nearest``) com outorgas (ANA/INEMA), estimativa
  de demanda hídrica bruta e agregação por Ottobacia em Parquet, CSV e GeoPackage.
"""

from __future__ import annotations

import os

os.environ["GDAL_HTTP_MULTIPLEX"] = "NO"
os.environ["GDAL_HTTP_VERSION"] = "1.1"
os.environ["GDAL_DISABLE_READDIR_ON_OPEN"] = "EMPTY_DIR"
os.environ["GDAL_HTTP_MAX_RETRY"] = "5"
os.environ["GDAL_HTTP_RETRY_DELAY"] = "2"
os.environ["VSI_CACHE"] = "TRUE"

import argparse
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
import gc
import importlib
import logging
import math
from pathlib import Path
import subprocess
import threading
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import rasterio
import requests
import torch
import yaml
from rasterio.features import geometry_mask
from rasterio.transform import xy as transform_xy
from rasterio.windows import Window
from rasterio.windows import bounds as window_bounds
from rasterio.windows import transform as window_transform
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table
from shapely import STRtree, make_valid
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.prepared import prep
from tqdm import tqdm
from ultralytics import YOLO

from src.utils.radiometry import (
    TrueColorConfig,
    build_true_color_from_stack,
    compute_ndvi_boa,
    detect_s2_boa_offset,
    resolve_radiometric_parity,
)


def _setup_logger(level: str = "INFO") -> logging.Logger:
    """Configura logger Rich sem duplicação de linhas INFO por propagação ao root logger."""
    logger = logging.getLogger("matopiba.pipeline")
    if not logger.handlers:
        handler = RichHandler(rich_tracebacks=True, show_time=True, show_path=False)
        handler.setFormatter(logging.Formatter("%(message)s", datefmt="[%X]"))
        logger.addHandler(handler)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False
    return logger


LOGGER = _setup_logger()
CONSOLE = Console()


def load_project_config(config_path: Path) -> dict[str, Any]:
    """Carrega ``configs/project_config.yaml``."""
    path = config_path.expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Arquivo de configuração não encontrado: {path}")
    with path.open("r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    if not isinstance(cfg, dict):
        raise ValueError(f"Estrutura YAML inválida em {path}")
    return cfg


def apply_campaign_overrides(cfg: dict[str, Any], campaign: str | None) -> dict[str, Any]:
    """Sobrescreve em memória janela temporal, corte de vigência e paths a partir de ``cfg['campaigns']``."""
    if not campaign:
        return cfg

    import copy

    raw_campaigns = cfg.get("campaigns") or {}
    campaigns_map = {str(k): v for k, v in raw_campaigns.items() if isinstance(v, dict)}
    camp_key = str(campaign).strip()
    if camp_key not in campaigns_map:
        avail = ", ".join(sorted(campaigns_map.keys())) or "(nenhuma)"
        raise ValueError(f"Campanha '{camp_key}' não encontrada em configs/project_config.yaml (disponíveis: {avail}).")

    camp_cfg = campaigns_map[camp_key]
    out_cfg = copy.deepcopy(cfg)
    stac_cfg = out_cfg.setdefault("stac", {})
    audit_cfg = out_cfg.setdefault("audit", {})
    paths_cfg = out_cfg.setdefault("paths", {})

    if "date_range" in camp_cfg:
        stac_cfg["infer_date_range"] = str(camp_cfg["date_range"])
    if "vigencia_cutoff" in camp_cfg:
        audit_cfg["vigencia_cutoff"] = str(camp_cfg["vigencia_cutoff"])

    path_keys = (
        "s2_infer_dir",
        "inference_mosaic_vrt",
        "correntina_true_color_rgb_vrt",
        "detected_pivots_gpkg",
        "audit_gpkg",
        "audit_subbasin_parquet",
        "audit_subbasin_csv",
    )
    for pkey in path_keys:
        if pkey in camp_cfg:
            paths_cfg[pkey] = str(camp_cfg[pkey])

    LOGGER.info(
        "Campanha '%s' ativada: infer_date_range=%s | vigencia_cutoff=%s | audit_gpkg=%s",
        camp_key,
        stac_cfg.get("infer_date_range"),
        audit_cfg.get("vigencia_cutoff"),
        paths_cfg.get("audit_gpkg"),
    )
    return out_cfg


def _extract_largest_polygon(geom: BaseGeometry | None) -> Polygon | None:
    """Extrai o maior Polygon válido de geometrias compostas."""
    if geom is None or geom.is_empty:
        return None
    if isinstance(geom, Polygon):
        return geom
    if isinstance(geom, MultiPolygon):
        polys = [g for g in geom.geoms if not g.is_empty]
        return max(polys, key=lambda g: g.area) if polys else None
    if isinstance(geom, GeometryCollection):
        polys = [g for g in geom.geoms if isinstance(g, Polygon) and not g.is_empty]
        return max(polys, key=lambda g: g.area) if polys else None
    return None


def _normalize_band_uint8(
    band: np.ndarray,
    vmin: float,
    vmax: float,
    gamma: float = 1.0,
) -> np.ndarray:
    """Normaliza banda L2A para uint8 [0, 255] de forma determinística."""
    arr = np.asarray(band, dtype=np.float32)
    scaled = np.clip((arr - np.float32(vmin)) / np.float32(vmax - vmin), 0.0, 1.0)
    if gamma != 1.0:
        scaled = np.power(scaled, np.float32(1.0 / gamma))
    return np.rint(scaled * 255.0).astype(np.uint8)


def _stack_to_true_color_uint8(stack_chw: np.ndarray, cfg: dict[str, Any]) -> np.ndarray:
    """Converte stack ``(3+, H, W)`` [B04, B03, B02, ...] para RGB True Color Copernicus ``(H, W, 3)`` uint8."""
    tc_cfg = TrueColorConfig.from_config(cfg)
    return build_true_color_from_stack(stack_chw, tc_cfg)


def _resolve_gpkg_layer(gpkg_path: Path, candidates: tuple[str, ...]) -> str | None:
    """Valida existência de camadas no GeoPackage via ``pyogrio.list_layers``."""
    if not gpkg_path.is_file():
        return None
    available = {str(row[0]) for row in pyogrio.list_layers(gpkg_path)}
    for name in candidates:
        if name in available:
            return name
    return None


def _inspect_ultralytics_checkpoint(last_pt: Path) -> tuple[bool, int]:
    """Return ``(is_resumable, completed_epochs)`` for an Ultralytics checkpoint."""
    try:
        ckpt = torch.load(last_pt, map_location="cpu", weights_only=False)
    except Exception as exc:
        LOGGER.warning("Não foi possível inspecionar checkpoint %s (%s).", last_pt, exc)
        return False, -1
    epoch_val = int(ckpt.get("epoch", -1))
    # Ultralytics sets epoch = -1 once training finishes normally or via early stopping
    return (epoch_val >= 0), (epoch_val + 1 if epoch_val >= 0 else -1)


def train_model(cfg: dict[str, Any], fresh: bool = False) -> Path:
    """Etapa 03: Treina YOLOv11l-seg em Falsa-Cor NIR com retomada automática e fallback OOM."""
    tr_cfg = cfg["training"]
    dataset_yaml = Path(cfg["paths"]["dataset_yaml"])
    if not dataset_yaml.is_file():
        raise FileNotFoundError(
            f"Dataset YAML não encontrado em {dataset_yaml}. Execute a etapa 02 antes do treino."
        )

    model_name = str(tr_cfg.get("model", "yolo11l-seg.pt"))
    initial_batch = int(tr_cfg.get("batch", 8))
    min_batch = int(tr_cfg.get("min_batch_fallback", 2))
    mask_ratio = int(tr_cfg.get("mask_ratio", 2))
    mask_ratio_fallback = int(tr_cfg.get("mask_ratio_fallback", 4))
    seed = int(cfg["project"].get("seed", 42))
    project_dir = str(tr_cfg.get("project", "runs/segment"))
    run_name = str(tr_cfg.get("name", "yolo11l_correntina_rgb"))

    run_dir = Path(project_dir) / run_name
    last_pt = run_dir / "weights" / "last.pt"
    best_pt_existing = run_dir / "weights" / "best.pt"

    if not fresh and last_pt.is_file():
        is_resumable, done_epochs = _inspect_ultralytics_checkpoint(last_pt)
        if is_resumable:
            LOGGER.info(
                "Treinamento interrompido detectado em [cyan]%s[/cyan] (%d épocas concluídas). Retomando exatamente de onde parou...",
                last_pt,
                done_epochs,
            )
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            gc.collect()
            try:
                resumed_model = YOLO(str(last_pt))
                results = resumed_model.train(resume=True)
                save_dir = Path(getattr(results, "save_dir", run_dir))
                best_pt = save_dir / "weights" / "best.pt"
                return best_pt if best_pt.is_file() else (save_dir / "weights" / "last.pt")
            except (AssertionError, RuntimeError) as exc:
                msg = str(exc).lower()
                if "finished" in msg:
                    LOGGER.info("Checkpoint já finalizado; usando pesos em %s.", best_pt_existing)
                    return best_pt_existing if best_pt_existing.is_file() else last_pt
                if "out of memory" in msg or isinstance(exc, torch.cuda.OutOfMemoryError):
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                    gc.collect()
                    fallback_b = max(min_batch, initial_batch // 2)
                    LOGGER.warning(
                        "CUDA OOM ao retomar checkpoint. Tentando retomar com batch=%d...",
                        fallback_b,
                    )
                    resumed_model = YOLO(str(last_pt))
                    results = resumed_model.train(resume=True, batch=fallback_b)
                    save_dir = Path(getattr(results, "save_dir", run_dir))
                    best_pt = save_dir / "weights" / "best.pt"
                    return best_pt if best_pt.is_file() else (save_dir / "weights" / "last.pt")
                raise
        elif best_pt_existing.is_file():
            LOGGER.info(
                "Treinamento anterior já concluído em [cyan]%s[/cyan]. Use --fresh para treinar do zero.",
                best_pt_existing,
            )
            return best_pt_existing

    if torch.cuda.is_available():
        props = torch.cuda.get_device_properties(0)
        LOGGER.info(
            "GPU ativa: %s | VRAM=%.2f GiB | CUDA=%s | cuDNN=%s",
            props.name,
            props.total_memory / (1024**3),
            torch.version.cuda,
            torch.backends.cudnn.version(),
        )
    else:
        LOGGER.warning("CUDA indisponível; o treinamento executará em CPU.")

    # Escada de fallback OOM: reduz batch mantendo mask_ratio=2 antes de relaxar mask_ratio -> 4
    fallback_schedule: list[tuple[int, int]] = []
    b = initial_batch
    while b >= min_batch:
        fallback_schedule.append((b, mask_ratio))
        b //= 2
    if mask_ratio_fallback > mask_ratio:
        b = min(4, initial_batch)
        while b >= min_batch:
            fallback_schedule.append((b, mask_ratio_fallback))
            b //= 2

    last_oom: Exception | None = None
    for attempt_idx, (batch, cur_mask_ratio) in enumerate(fallback_schedule, start=1):
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        gc.collect()

        LOGGER.info(
            "Tentativa %d/%d | %s | optimizer=%s lr0=%.4f batch=%d (nbs=%d) mask_ratio=%d overlap_mask=%s amp=%s",
            attempt_idx,
            len(fallback_schedule),
            model_name,
            tr_cfg.get("optimizer", "AdamW"),
            float(tr_cfg.get("lr0", 0.001)),
            batch,
            int(tr_cfg.get("nbs", 64)),
            cur_mask_ratio,
            bool(tr_cfg.get("overlap_mask", False)),
            bool(tr_cfg.get("amp", True)),
        )
        try:
            model = YOLO(model_name)
            results = model.train(
                data=str(dataset_yaml),
                imgsz=int(tr_cfg.get("imgsz", 640)),
                optimizer=str(tr_cfg.get("optimizer", "AdamW")),
                lr0=float(tr_cfg.get("lr0", 0.001)),
                lrf=float(tr_cfg.get("lrf", 0.01)),
                cos_lr=bool(tr_cfg.get("cos_lr", True)),
                weight_decay=float(tr_cfg.get("weight_decay", 0.0005)),
                warmup_epochs=float(tr_cfg.get("warmup_epochs", 5.0)),
                epochs=int(tr_cfg.get("epochs", 120)),
                patience=int(tr_cfg.get("patience", 25)),
                batch=batch,
                nbs=int(tr_cfg.get("nbs", 64)),
                amp=bool(tr_cfg.get("amp", True)),
                workers=int(tr_cfg.get("workers", 8)),
                cache=tr_cfg.get("cache", "disk"),
                mask_ratio=cur_mask_ratio,
                overlap_mask=bool(tr_cfg.get("overlap_mask", False)),
                hsv_h=float(tr_cfg.get("hsv_h", 0.015)),
                hsv_s=float(tr_cfg.get("hsv_s", 0.4)),
                hsv_v=float(tr_cfg.get("hsv_v", 0.3)),
                fliplr=float(tr_cfg.get("fliplr", 0.5)),
                flipud=float(tr_cfg.get("flipud", 0.5)),
                degrees=float(tr_cfg.get("degrees", 90.0)),
                translate=float(tr_cfg.get("translate", 0.1)),
                scale=float(tr_cfg.get("scale", 0.3)),
                shear=float(tr_cfg.get("shear", 0.0)),
                perspective=float(tr_cfg.get("perspective", 0.0)),
                bgr=float(tr_cfg.get("bgr", 0.0)),
                erasing=float(tr_cfg.get("erasing", 0.0)),
                mixup=float(tr_cfg.get("mixup", 0.0)),
                mosaic=float(tr_cfg.get("mosaic", 0.3)),
                close_mosaic=int(tr_cfg.get("close_mosaic", 20)),
                copy_paste=float(tr_cfg.get("copy_paste", 0.2)),
                plots=bool(tr_cfg.get("plots", True)),
                save_period=int(tr_cfg.get("save_period", 20)),
                device=tr_cfg.get("device", 0) if torch.cuda.is_available() else "cpu",
                project=project_dir,
                name=run_name,
                exist_ok=True,
                seed=seed,
            )
            save_dir = Path(getattr(results, "save_dir", Path(project_dir) / run_name))
            best_pt = save_dir / "weights" / "best.pt"
            if not best_pt.is_file():
                last_pt = save_dir / "weights" / "last.pt"
                best_pt = last_pt if last_pt.is_file() else best_pt
            LOGGER.info(
                "Treinamento concluído. Pesos: %s | Artefatos de validação (MaskPR_curve.png, confusion_matrix_normalized.png): %s",
                best_pt,
                save_dir,
            )
            return best_pt
        except (torch.cuda.OutOfMemoryError, RuntimeError) as exc:
            is_oom = isinstance(exc, torch.cuda.OutOfMemoryError) or "out of memory" in str(exc).lower()
            if not is_oom:
                raise
            last_oom = exc
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            gc.collect()
            if attempt_idx < len(fallback_schedule):
                next_batch, next_mr = fallback_schedule[attempt_idx]
                LOGGER.warning(
                    "CUDA OOM com batch=%d, mask_ratio=%d. Tentando fallback: batch=%d, mask_ratio=%d...",
                    batch,
                    cur_mask_ratio,
                    next_batch,
                    next_mr,
                )

    raise RuntimeError(
        f"CUDA OOM persistente após esgotar todas as configurações de fallback ({fallback_schedule})."
    ) from last_oom


def _polsby_popper_index(poly: Polygon, simplify_m: float = 10.0) -> float:
    """Calcula compacidade de Polsby-Popper ``4 * pi * Area / Perimetro^2`` após simplificação."""
    geom = poly.simplify(simplify_m, preserve_topology=True) if simplify_m > 0.0 else poly
    if geom.is_empty:
        return 0.0
    perim = float(geom.length)
    if perim <= 0.0:
        return 0.0
    return float((4.0 * np.pi * geom.area) / (perim * perim))


def _border_aware_spatial_nms(
    geoms: list[Polygon],
    scores: list[float],
    classes: list[int],
    touches_border: list[bool],
    overlap_threshold: float = 0.35,
) -> tuple[list[Polygon], list[float], list[int]]:
    """Spatial NMS global com prioridade para polígonos inteiros (não cortados na borda do tile).

    - Polígonos que NÃO tocam a margem interna de 2px vencem fragmentos "meia-lua" de borda.
    - Sobreposição ``intersection / min(area_a, area_b) > overlap_threshold`` suprime duplicatas;
      quando dois fragmentos complementares de borda se sobrepõem, realiza fusão geométrica válida.
    """
    if not geoms:
        return [], [], []

    # Prioridade: 1) inteiro (not touches_border), 2) maior area * confiança
    order = sorted(
        range(len(geoms)),
        key=lambda i: (0 if not touches_border[i] else 1, -(float(geoms[i].area) * scores[i])),
    )
    tree = STRtree(geoms)
    suppressed: set[int] = set()

    out_geoms: list[Polygon] = []
    out_scores: list[float] = []
    out_classes: list[int] = []

    for idx in order:
        if idx in suppressed:
            continue
        cur_geom = geoms[idx]
        cur_score = scores[idx]
        cur_cls = classes[idx]
        cur_is_border = touches_border[idx]

        cand_indices = tree.query(cur_geom, predicate="intersects")
        for c_raw in cand_indices:
            c_idx = int(c_raw)
            if c_idx == idx or c_idx in suppressed:
                continue
            cand_geom = geoms[c_idx]
            min_a = min(float(cur_geom.area), float(cand_geom.area))
            if min_a <= 0.0:
                continue
            inter_area = float(cur_geom.intersection(cand_geom).area)
            if (inter_area / min_a) > overlap_threshold:
                suppressed.add(c_idx)
                # Se ambos forem fragmentos de borda (ex.: pivô gigante > 160px de overlap), funde com segurança
                if cur_is_border and touches_border[c_idx]:
                    merged = _extract_largest_polygon(make_valid(cur_geom.union(cand_geom)))
                    if merged is not None and not merged.is_empty:
                        cur_geom = merged
                        cur_score = max(cur_score, scores[c_idx])

        out_geoms.append(cur_geom)
        out_scores.append(cur_score)
        out_classes.append(cur_cls)

    return out_geoms, out_scores, out_classes


def _build_single_band_raw_vrt(
    s2_dir: Path,
    band_name: str,
    target_crs: str,
    resolution_m: float = 10.0,
) -> Path:
    """Constrói VRT dedicado (EPSG:31983, 10 m, uint16, NoData=0) direto dos ``*_<band>.tif`` brutos."""
    from osgeo import gdal

    band_tifs = sorted(s2_dir.glob(f"*_{band_name}.tif"))
    if not band_tifs:
        raise FileNotFoundError(
            f"Nenhum arquivo bruto '*_{band_name}.tif' encontrado em {s2_dir}."
        )

    out_vrt = s2_dir / f"{s2_dir.name}_{band_name}_{target_crs.replace(':', '_')}_{int(resolution_m)}m.vrt"
    warped_vrts: list[str] = []
    for tif in band_tifs:
        tile_vrt = s2_dir / f"{tif.stem}_{target_crs.replace(':', '_')}_{int(resolution_m)}m.vrt"
        if not tile_vrt.is_file() or tile_vrt.stat().st_mtime < tif.stat().st_mtime:
            warp_opts = gdal.WarpOptions(
                format="VRT",
                dstSRS=target_crs,
                xRes=resolution_m,
                yRes=resolution_m,
                resampleAlg="near",
                srcNodata=0,
                dstNodata=0,
                targetAlignedPixels=True,
            )
            ds = gdal.Warp(str(tile_vrt), str(tif), options=warp_opts)
            if ds is not None:
                ds.FlushCache()
                ds = None
        if tile_vrt.is_file():
            warped_vrts.append(str(tile_vrt))

    vrt_opts = gdal.BuildVRTOptions(
        resolution="highest",
        srcNodata=0,
        VRTNodata=0,
        separate=False,
    )
    mosaic_ds = gdal.BuildVRT(str(out_vrt), warped_vrts, options=vrt_opts)
    if mosaic_ds is None:
        raise RuntimeError(f"Falha ao construir VRT bruto da banda {band_name} em {out_vrt}")
    mosaic_ds.FlushCache()
    mosaic_ds = None
    return out_vrt


def compute_ndvi_from_raw_s2_bands(
    geometries: list[Polygon],
    s2_infer_dir: Path,
    target_crs: str = "EPSG:31983",
    nodata_value: float = 0.0,
    ndvi_mean_thr: float = 0.32,
    ndvi_p75_thr: float = 0.42,
    boa_offset_dn: float | None = None,
) -> tuple[list[float], list[float], list[str]]:
    """Calcula ``(ndvi_mean, ndvi_p75, status_operacional)`` direto dos ``uint16`` ``*_B08.tif`` e ``*_B04.tif`` (offset = 0.0).

    Os COGs ``sentinel-2-l2a`` na AWS Earth Search já possuem o ``BOA_ADD_OFFSET`` compensado na origem;
    portanto o cálculo é sempre ``(b08 - b04) / (b08 + b04 + 1e-6)`` sem subtração de 1000.
    """
    if not geometries:
        return [], [], []

    resolved_offset = 0.0

    vrt_b08 = _build_single_band_raw_vrt(s2_infer_dir, "B08", target_crs=target_crs, resolution_m=10.0)
    vrt_b04 = _build_single_band_raw_vrt(s2_infer_dir, "B04", target_crs=target_crs, resolution_m=10.0)

    ndvi_means: list[float] = []
    ndvi_p75s: list[float] = []

    with rasterio.open(vrt_b08) as src_nir, rasterio.open(vrt_b04) as src_red:
        full_win_nir = Window(0, 0, src_nir.width, src_nir.height)
        for geom in tqdm(
            geometries,
            desc="Extraindo NDVI físico (BOA uint16 B08/B04)",
            unit="pivô",
            dynamic_ncols=True,
            mininterval=0.5,
        ):
            minx, miny, maxx, maxy = geom.bounds
            try:
                win_nir = rasterio.windows.from_bounds(minx, miny, maxx, maxy, transform=src_nir.transform)
                win_nir = win_nir.round_offsets().round_lengths().intersection(full_win_nir)
            except Exception:
                ndvi_means.append(float("nan"))
                ndvi_p75s.append(float("nan"))
                continue

            if win_nir.width < 1 or win_nir.height < 1:
                ndvi_means.append(float("nan"))
                ndvi_p75s.append(float("nan"))
                continue

            w_tf = window_transform(win_nir, src_nir.transform)
            b_minx, b_miny, b_maxx, b_maxy = window_bounds(win_nir, src_nir.transform)
            win_red = rasterio.windows.from_bounds(b_minx, b_miny, b_maxx, b_maxy, transform=src_red.transform)

            b08 = src_nir.read(1, window=win_nir, boundless=True, fill_value=0).astype(np.float32)
            b04 = src_red.read(
                1,
                window=win_red,
                out_shape=b08.shape,
                boundless=True,
                fill_value=0,
            ).astype(np.float32)

            inside = geometry_mask(
                [geom],
                out_shape=b08.shape,
                transform=w_tf,
                invert=True,
                all_touched=False,
            )
            ndvi_map = compute_ndvi_boa(b08, b04, boa_offset_dn=resolved_offset, nodata_value=nodata_value)
            valid = inside & np.isfinite(ndvi_map)
            if not np.any(valid):
                ndvi_means.append(float("nan"))
                ndvi_p75s.append(float("nan"))
                continue

            ndvi_vals = ndvi_map[valid]
            ndvi_means.append(round(float(np.mean(ndvi_vals)), 4))
            ndvi_p75s.append(round(float(np.percentile(ndvi_vals, 75)), 4))

    status_op = [
        "ATIVO_IRRIGANDO"
        if ((np.isfinite(m) and m >= ndvi_mean_thr) or (np.isfinite(p75) and p75 >= ndvi_p75_thr))
        else "INATIVO_POUSIO"
        for m, p75 in zip(ndvi_means, ndvi_p75s, strict=True)
    ]

    valid_means = [v for v in ndvi_means if np.isfinite(v)]
    if valid_means:
        q10, q25, q50, q75, q90 = np.quantile(valid_means, [0.10, 0.25, 0.50, 0.75, 0.90])
        n_at = sum(s == "ATIVO_IRRIGANDO" for s in status_op)
        LOGGER.info(
            "NDVI físico (BOA offset=%.0f): p10=%.3f | p25=%.3f | mediana=%.3f | p75=%.3f | p90=%.3f -> "
            "[bold green]%d ATIVO_IRRIGANDO[/bold green] | [yellow]%d INATIVO_POUSIO[/yellow] (mean>=%.2f ou p75>=%.2f)",
            resolved_offset,
            q10,
            q25,
            q50,
            q75,
            q90,
            n_at,
            len(status_op) - n_at,
            ndvi_mean_thr,
            ndvi_p75_thr,
        )
    return ndvi_means, ndvi_p75s, status_op


def infer_basin(
    cfg: dict[str, Any],
    weights_path: Path | None = None,
    download_only: bool = False,
) -> Path:
    """Etapa 04: Inferência RGB blindada na Bacia de Correntina + Spatial NMS + filtros físicos + NDVI."""
    inf_cfg = cfg["inference"]
    rad_cfg = cfg["radiometry"]
    crs_metric = str(cfg["project"]["crs_metric"])
    raw_gpkg = Path(cfg["paths"]["raw_gpkg"])
    vrt_path = Path(cfg["paths"]["inference_mosaic_vrt"])
    rgb_qgis_vrt = Path(
        cfg["paths"].get("correntina_true_color_rgb_vrt", "data/interim/s2_infer/correntina_true_color_rgb.vrt")
    )
    out_gpkg = Path(cfg["paths"]["detected_pivots_gpkg"])

    # Carrega Ottobacias (bacia 764) para guiar a geração de janelas exclusivamente dentro da bacia
    basin_geom_utm = None
    otto_geoms_utm: list[BaseGeometry] = []
    infer_bbox_wgs84 = list(cfg["aoi"]["bbox_wgs84"])
    basin_buffer_m = float(inf_cfg.get("basin_buffer_m", 1000.0))
    otto_layer = _resolve_gpkg_layer(raw_gpkg, ("ottobacias", "ottobacias_bho"))
    if otto_layer is not None:
        otto_gdf = gpd.read_file(raw_gpkg, layer=otto_layer, engine="pyogrio")
        if not otto_gdf.empty:
            if otto_gdf.crs is None or str(otto_gdf.crs).upper() != crs_metric.upper():
                otto_gdf = otto_gdf.to_crs(crs_metric)
            otto_geoms_utm = list(otto_gdf.geometry.values)
            basin_geom_utm = otto_gdf.geometry.union_all()
            b_exp = gpd.GeoSeries([basin_geom_utm.buffer(basin_buffer_m)], crs=crs_metric).to_crs("EPSG:4326").total_bounds
            infer_bbox_wgs84 = [float(b_exp[0]), float(b_exp[1]), float(b_exp[2]), float(b_exp[3])]

    if not vrt_path.is_file() or not rgb_qgis_vrt.is_file():
        infer_date_range = str(cfg["stac"].get("infer_date_range") or cfg["stac"]["date_range"])
        s2_infer_dir = Path(cfg["paths"].get("s2_infer_dir", "data/interim/s2_infer"))
        LOGGER.info(
            "Preparando VRT local RGB+NIR (%s) e True Color QGIS (%s) via AWS Earth Search (%s)...",
            vrt_path,
            rgb_qgis_vrt,
            infer_date_range,
        )
        mod_ds = importlib.import_module("src.02_build_dataset")
        vrt_path = mod_ds.ensure_local_s2_vrt(
            cfg=cfg,
            bbox_wgs84=infer_bbox_wgs84,
            output_vrt=vrt_path,
            footprint_utm=basin_geom_utm,
            date_range_override=infer_date_range,
            raw_dir_override=s2_infer_dir,
            true_color_rgb_vrt=rgb_qgis_vrt,
        )

    if download_only:
        LOGGER.info("Modo --download-only concluído: mosaicos VRT prontos (%s | %s).", vrt_path, rgb_qgis_vrt)
        return rgb_qgis_vrt

    if weights_path is None:
        run_name = str(cfg["training"].get("name", "yolo11l_correntina_rgb"))
        project_dir = Path(cfg["training"].get("project", "runs/segment"))
        candidates = [
            project_dir / run_name / "weights" / "best.pt",
            Path("coisas-salvas") / run_name / "weights" / "best.pt",
        ]
        cfg_weights = inf_cfg.get("weights_path")
        if cfg_weights:
            candidates.insert(0, Path(str(cfg_weights)))

        weights_path = next((p for p in candidates if p.is_file()), candidates[0])
        if not weights_path.is_file():
            tried = ", ".join(str(p) for p in candidates)
            raise FileNotFoundError(f"Pesos YOLOv11 não encontrados. Caminhos verificados: {tried}")
        LOGGER.info("Pesos YOLOv11 carregados de: [cyan]%s[/cyan]", weights_path)
    elif not weights_path.is_file():
        raise FileNotFoundError(f"Pesos YOLOv11 não encontrados em: {weights_path}")

    tile_size = int(inf_cfg.get("tile_size_px", 640))
    overlap = float(inf_cfg.get("overlap", 0.25))
    stride = max(1, int(round(tile_size * (1.0 - overlap))))
    batch_size = int(inf_cfg.get("batch_size", 16))
    prefetch_workers = max(1, int(inf_cfg.get("prefetch_workers", 6)))
    conf_thr = float(inf_cfg.get("conf_threshold", 0.55))
    iou_thr = float(inf_cfg.get("iou_threshold", 0.50))
    max_det = int(inf_cfg.get("max_det", 500))
    retina_masks = bool(inf_cfg.get("retina_masks", True))
    use_half = bool(inf_cfg.get("half", True)) and torch.cuda.is_available()
    border_margin_px = int(inf_cfg.get("border_margin_px", 2))
    spatial_nms_overlap = float(inf_cfg.get("spatial_nms_overlap", 0.35))
    min_area_ha = float(inf_cfg.get("min_area_ha", 8.0))
    min_polsby = float(inf_cfg.get("min_polsby_popper", 0.32))
    twin_exempt_ha = float(inf_cfg.get("twin_pivot_exempt_area_ha", 60.0))
    twin_exempt_conf = float(inf_cfg.get("twin_pivot_exempt_conf", 0.65))
    polsby_simplify_m = float(inf_cfg.get("polsby_simplify_m", 10.0))
    smooth_buffer_m = float(inf_cfg.get("smooth_buffer_m", 10.0))
    nodata_val = float(rad_cfg.get("nodata_value", 0.0))
    ndvi_mean_thr = float(inf_cfg.get("active_ndvi_mean_threshold", 0.32))
    ndvi_p75_thr = float(inf_cfg.get("active_ndvi_p75_threshold", 0.42))
    s2_infer_dir = Path(cfg["paths"].get("s2_infer_dir", "data/interim/s2_infer"))
    tc_cfg = TrueColorConfig.from_config(cfg)

    # AWS Earth Search sentinel-2-l2a já compensa BOA_ADD_OFFSET na origem (offset = 0.0 em 2022 e 2025)
    rgb_offset_dn = 0.0
    ndvi_offset_dn = 0.0

    model = YOLO(str(weights_path))
    device_arg: int | str = cfg["training"].get("device", 0) if torch.cuda.is_available() else "cpu"
    class_names_cfg = {int(k): str(v) for k, v in cfg.get("dataset", {}).get("class_names", {0: "pivot"}).items()}

    raw_geoms: list[Polygon] = []
    raw_scores: list[float] = []
    raw_classes: list[int] = []
    raw_borders: list[bool] = []

    with rasterio.open(vrt_path) as src:
        raster_w = src.width
        raster_h = src.height
        raster_tf = src.transform

        # Limita varredura ao envelope exato da bacia (+1 km) em coordenadas de pixel
        if basin_geom_utm is not None:
            basin_buf = basin_geom_utm.buffer(basin_buffer_m)
            basin_prep = prep(basin_buf)
            otto_tree = STRtree(otto_geoms_utm) if otto_geoms_utm else None
            bx0, by0, bx1, by1 = basin_buf.bounds
            b_win = rasterio.windows.from_bounds(bx0, by0, bx1, by1, transform=raster_tf)
            c_min = max(0, int(np.floor(b_win.col_off)))
            r_min = max(0, int(np.floor(b_win.row_off)))
            c_max = min(raster_w, int(np.ceil(b_win.col_off + b_win.width)))
            r_max = min(raster_h, int(np.ceil(b_win.row_off + b_win.height)))
        else:
            basin_prep = None
            otto_tree = None
            c_min, r_min, c_max, r_max = 0, 0, raster_w, raster_h

        col_starts = list(range(c_min, max(c_min + 1, c_max - tile_size + 1), stride))
        if col_starts[-1] + tile_size < c_max:
            col_starts.append(max(c_min, c_max - tile_size))

        row_starts = list(range(r_min, max(r_min + 1, r_max - tile_size + 1), stride))
        if row_starts[-1] + tile_size < r_max:
            row_starts.append(max(r_min, r_max - tile_size))

        total_grid_candidates = len(row_starts) * len(col_starts)
        windows: list[Window] = []
        for r in row_starts:
            for c in col_starts:
                w_px = min(tile_size, raster_w - c)
                h_px = min(tile_size, raster_h - r)
                if w_px <= 0 or h_px <= 0:
                    continue
                win = Window(col_off=c, row_off=r, width=w_px, height=h_px)
                if basin_prep is not None:
                    minx, miny, maxx, maxy = window_bounds(win, raster_tf)
                    tile_poly = box(minx, miny, maxx, maxy)
                    if not basin_prep.intersects(tile_poly):
                        continue
                    if otto_tree is not None and len(otto_tree.query(tile_poly.buffer(basin_buffer_m), predicate="intersects")) == 0:
                        continue
                windows.append(win)

        LOGGER.info(
            "Inferência RGB guiada pela bacia (+%.1f km): [bold green]%d[/bold green] janelas válidas "
            "(descartadas %d fora da bacia) | %dx%d stride=%d | batch=%d prefetch=%d | conf=%.2f iou=%.2f half=%s",
            basin_buffer_m / 1000.0,
            len(windows),
            max(0, total_grid_candidates - len(windows)),
            tile_size,
            tile_size,
            stride,
            batch_size,
            prefetch_workers,
            conf_thr,
            iou_thr,
            use_half,
        )

    batch_imgs: list[np.ndarray] = []
    batch_meta: list[tuple[Any, Window]] = []

    # Usa quantize=16 (FP16 sem warning deprecated de half) e silencia logs internos durante o tqdm
    from ultralytics.cfg import DEFAULT_CFG_DICT
    from ultralytics.utils import LOGGER as YOLO_LOGGER

    prev_yolo_level = YOLO_LOGGER.level
    YOLO_LOGGER.setLevel(logging.ERROR)
    fp16_kwargs: dict[str, Any] = (
        {"quantize": 16} if ("quantize" in DEFAULT_CFG_DICT and use_half) else {"half": use_half}
    )

    def _flush_batch() -> None:
        if not batch_imgs:
            return
        preds = model.predict(
            source=batch_imgs,
            conf=conf_thr,
            iou=iou_thr,
            max_det=max_det,
            imgsz=tile_size,
            retina_masks=retina_masks,
            device=device_arg,
            verbose=False,
            **fp16_kwargs,
        )
        for pred, (w_tf, win_obj) in zip(preds, batch_meta, strict=True):
            if pred.masks is None or pred.boxes is None:
                continue
            confs = pred.boxes.conf.detach().cpu().numpy().tolist()
            clss = pred.boxes.cls.detach().cpu().numpy().astype(int).tolist()
            w_px = int(win_obj.width)
            h_px = int(win_obj.height)
            # Detecta se o polígono encosta na margem interna de 2px de uma borda compartilhada com tile vizinho
            has_left_nb = int(win_obj.col_off) > 0
            has_right_nb = (int(win_obj.col_off) + w_px) < raster_w
            has_top_nb = int(win_obj.row_off) > 0
            has_bottom_nb = (int(win_obj.row_off) + h_px) < raster_h

            for xy_px, score, cls_id in zip(pred.masks.xy, confs, clss, strict=True):
                if len(xy_px) < 3:
                    continue
                touches_internal_border = (
                    (has_left_nb and float(xy_px[:, 0].min()) <= border_margin_px)
                    or (has_right_nb and float(xy_px[:, 0].max()) >= (w_px - 1 - border_margin_px))
                    or (has_top_nb and float(xy_px[:, 1].min()) <= border_margin_px)
                    or (has_bottom_nb and float(xy_px[:, 1].max()) >= (h_px - 1 - border_margin_px))
                )

                xs, ys = transform_xy(w_tf, xy_px[:, 1], xy_px[:, 0], offset="center")
                poly = make_valid(Polygon(zip(xs, ys, strict=False)))
                if smooth_buffer_m > 0.0 and not poly.is_empty:
                    poly = make_valid(poly.buffer(smooth_buffer_m).buffer(-smooth_buffer_m))
                clean_poly = _extract_largest_polygon(poly)
                if clean_poly is None or (clean_poly.area / 10_000.0) < 2.0:
                    continue
                raw_geoms.append(clean_poly)
                raw_scores.append(float(score))
                raw_classes.append(int(cls_id))
                raw_borders.append(bool(touches_internal_border))

        batch_imgs.clear()
        batch_meta.clear()

    # Prefetch assíncrono thread-safe (1 handle rasterio por thread worker) sobrepondo I/O+RGB com GPU
    tls = threading.local()
    handles_lock = threading.Lock()
    opened_handles: list[rasterio.DatasetReader] = []
    skipped_nodata = 0

    def _prefetch_tile(win: Window) -> tuple[np.ndarray, Any, Window] | None:
        ds = getattr(tls, "src", None)
        if ds is None:
            ds = rasterio.open(vrt_path)
            tls.src = ds
            with handles_lock:
                opened_handles.append(ds)

        stack = ds.read([1, 2, 3], window=win)
        if not np.any(stack != nodata_val):
            return None

        rgb = build_true_color_from_stack(stack, tc_cfg, boa_offset_dn=0.0)
        if rgb.shape[0] != tile_size or rgb.shape[1] != tile_size:
            padded = np.zeros((tile_size, tile_size, 3), dtype=np.uint8)
            padded[: rgb.shape[0], : rgb.shape[1], :] = rgb
            rgb = padded
        # REGRA CRÍTICA: ultralytics YOLO.predict(np.ndarray) assume formato OpenCV BGR e inverte canais 0<->2 internamente!
        img_bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        return img_bgr, window_transform(win, raster_tf), win

    try:
        max_in_flight = max(batch_size * 3, prefetch_workers * 4)
        in_flight: deque[Future[tuple[np.ndarray, Any, Window] | None]] = deque()

        with (
            ThreadPoolExecutor(max_workers=prefetch_workers) as pool,
            tqdm(
                total=len(windows),
                desc="Inferência RGB Bacia 764",
                unit="tile",
                dynamic_ncols=True,
                mininterval=0.5,
            ) as pbar,
        ):
            for win in windows:
                in_flight.append(pool.submit(_prefetch_tile, win))
                if len(in_flight) >= max_in_flight:
                    item = in_flight.popleft().result()
                    pbar.update(1)
                    if item is None:
                        skipped_nodata += 1
                        continue
                    rgb, w_tf, w_obj = item
                    batch_imgs.append(rgb)
                    batch_meta.append((w_tf, w_obj))
                    if len(batch_imgs) >= batch_size:
                        _flush_batch()

            while in_flight:
                item = in_flight.popleft().result()
                pbar.update(1)
                if item is None:
                    skipped_nodata += 1
                    continue
                rgb, w_tf, w_obj = item
                batch_imgs.append(rgb)
                batch_meta.append((w_tf, w_obj))
                if len(batch_imgs) >= batch_size:
                    _flush_batch()

            _flush_batch()
    finally:
        YOLO_LOGGER.setLevel(prev_yolo_level)
        for handle in opened_handles:
            try:
                handle.close()
            except Exception:
                pass

    LOGGER.info(
        "Prefetch concluído: %d janelas processadas (%d ignoradas por 100%% NoData).",
        len(windows),
        skipped_nodata,
    )

    # 1. Border-aware Spatial NMS (prioriza polígonos inteiros sobre "meias-luas" de borda)
    nms_geoms, nms_scores, nms_classes = _border_aware_spatial_nms(
        raw_geoms,
        raw_scores,
        raw_classes,
        raw_borders,
        overlap_threshold=spatial_nms_overlap,
    )
    LOGGER.info(
        "Border-aware Spatial NMS (overlap > %.2f): %d detecções brutas -> %d candidatas únicas.",
        spatial_nms_overlap,
        len(raw_geoms),
        len(nms_geoms),
    )

    # 2. Filtros físicos anti-falso-positivo pós-NMS (área >= 8 ha & Polsby-Popper >= 0.32,
    #    preservando pares de pivôs geminados em "8" com area >= 60 ha e conf >= 0.65)
    final_geoms: list[Polygon] = []
    final_scores: list[float] = []
    final_classes: list[int] = []
    final_pp: list[float] = []
    dropped_area = 0
    dropped_pp = 0
    preserved_twins = 0

    for geom, score, cls_id in zip(nms_geoms, nms_scores, nms_classes, strict=True):
        area_ha = float(geom.area) / 10_000.0
        if area_ha < min_area_ha:
            dropped_area += 1
            continue
        pp_val = _polsby_popper_index(geom, simplify_m=polsby_simplify_m)
        if pp_val < min_polsby:
            if area_ha >= twin_exempt_ha and score >= twin_exempt_conf:
                preserved_twins += 1
            else:
                dropped_pp += 1
                continue
        final_geoms.append(geom)
        final_scores.append(round(score, 4))
        final_classes.append(cls_id)
        final_pp.append(round(pp_val, 4))

    LOGGER.info(
        "Filtros físicos pós-NMS: mantidos [bold green]%d[/bold green] pivôs "
        "(descartados: %d por area < %.1f ha | %d por Polsby-Popper < %.2f | preservados %d geminados >= %.0f ha & conf >= %.2f).",
        len(final_geoms),
        dropped_area,
        min_area_ha,
        dropped_pp,
        min_polsby,
        preserved_twins,
        twin_exempt_ha,
        twin_exempt_conf,
    )

    ndvi_means, ndvi_p75s, status_op = compute_ndvi_from_raw_s2_bands(
        final_geoms,
        s2_infer_dir=s2_infer_dir,
        target_crs=crs_metric,
        nodata_value=nodata_val,
        ndvi_mean_thr=ndvi_mean_thr,
        ndvi_p75_thr=ndvi_p75_thr,
        boa_offset_dn=ndvi_offset_dn,
    )

    if final_geoms:
        gdf = gpd.GeoDataFrame(
            {
                "pivot_id": [f"COR_PIV_{i + 1:05d}" for i in range(len(final_geoms))],
                "class_id": final_classes,
                "classe_pivo": [class_names_cfg.get(c, "pivot") for c in final_classes],
                "confidence": final_scores,
                "area_ha": [round(g.area / 10_000.0, 3) for g in final_geoms],
                "polsby_popper": final_pp,
                "ndvi_mean": ndvi_means,
                "ndvi_p75": ndvi_p75s,
                "status_operacional": status_op,
                "geometry": final_geoms,
            },
            geometry="geometry",
            crs=crs_metric,
        )
    else:
        gdf = gpd.GeoDataFrame(
            columns=[
                "pivot_id",
                "class_id",
                "classe_pivo",
                "confidence",
                "area_ha",
                "polsby_popper",
                "ndvi_mean",
                "ndvi_p75",
                "status_operacional",
                "geometry",
            ],
            geometry="geometry",
            crs=crs_metric,
        )

    out_gpkg.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(out_gpkg, layer="detected_pivots", driver="GPKG", engine="pyogrio")
    LOGGER.info("Pivôs detectados exportados -> %s (%d feições) | QGIS RGB VRT -> %s", out_gpkg, len(gdf), rgb_qgis_vrt)
    return out_gpkg


ESA_WORLDCOVER_S3_URL_TEMPLATE = (
    "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/"
    "ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"
)


def _worldcover_tiles_for_bounds_wgs84(bounds_wgs84: tuple[float, float, float, float]) -> list[str]:
    """Retorna os códigos de tiles 3°x3° do ESA WorldCover v200 que intersectam ``(minx, miny, maxx, maxy)``."""
    min_lon, min_lat, max_lon, max_lat = bounds_wgs84
    lat_start = int(math.floor(min_lat / 3.0)) * 3
    lat_end = int(math.floor(max_lat / 3.0)) * 3
    lon_start = int(math.floor(min_lon / 3.0)) * 3
    lon_end = int(math.floor(max_lon / 3.0)) * 3

    tiles: list[str] = []
    for lat0 in range(lat_start, lat_end + 1, 3):
        for lon0 in range(lon_start, lon_end + 1, 3):
            ns = "S" if lat0 < 0 else "N"
            ew = "W" if lon0 < 0 else "E"
            tiles.append(f"{ns}{abs(lat0):02d}{ew}{abs(lon0):03d}")
    return tiles


def _is_valid_worldcover_tif(path: Path) -> bool:
    """Verifica se o GeoTIFF do ESA WorldCover está íntegro em disco."""
    if not path.is_file() or path.stat().st_size < 100_000:
        return False
    try:
        with rasterio.open(path) as src:
            return src.count >= 1 and src.width > 0 and src.height > 0
    except Exception:
        return False


def _ensure_worldcover_local_vrt(
    bounds_wgs84: tuple[float, float, float, float],
    wc_dir: Path,
) -> Path | None:
    """Baixa localmente (HTTP streaming ``requests``, sem ``/vsicurl/``) os tiles ESA WorldCover 10m e monta VRT."""
    from osgeo import gdal

    wc_dir.mkdir(parents=True, exist_ok=True)
    tiles = _worldcover_tiles_for_bounds_wgs84(bounds_wgs84)
    local_tifs: list[str] = []

    for tile in tiles:
        fname = f"ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"
        dest = wc_dir / fname
        if _is_valid_worldcover_tif(dest):
            LOGGER.info("ESA WorldCover cache hit: %s", dest.name)
            local_tifs.append(str(dest.resolve()))
            continue

        url = ESA_WORLDCOVER_S3_URL_TEMPLATE.format(tile=tile)
        tmp_path = dest.with_suffix(".tif.part")
        downloaded_ok = False
        for attempt in range(1, 4):
            try:
                with requests.get(url, stream=True, timeout=120) as resp:
                    if resp.status_code == 404:
                        LOGGER.info("Tile ESA WorldCover %s inexistente no bucket S3 (404); ignorando.", tile)
                        downloaded_ok = True
                        break
                    resp.raise_for_status()
                    expected = int(resp.headers.get("Content-Length", 0))
                    got = 0
                    with (
                        tmp_path.open("wb") as fh,
                        tqdm(
                            total=expected if expected > 0 else None,
                            unit="B",
                            unit_scale=True,
                            unit_divisor=1024,
                            desc=f"WorldCover {tile}",
                            dynamic_ncols=True,
                            mininterval=0.5,
                        ) as pbar,
                    ):
                        for chunk in resp.iter_content(chunk_size=8 * 1024 * 1024):
                            if chunk:
                                fh.write(chunk)
                                n = len(chunk)
                                got += n
                                pbar.update(n)

                if expected > 0 and got != expected:
                    raise IOError(f"Download incompleto {fname}: {got}/{expected} bytes.")
                if not _is_valid_worldcover_tif(tmp_path):
                    raise IOError(f"GeoTIFF inválido após download: {fname}")
                tmp_path.replace(dest)
                local_tifs.append(str(dest.resolve()))
                downloaded_ok = True
                break
            except Exception as exc:
                if tmp_path.exists():
                    tmp_path.unlink()
                LOGGER.warning("Tentativa %d/3 falhou para ESA WorldCover %s: %s", attempt, tile, exc)

        if not downloaded_ok:
            LOGGER.warning("Não foi possível baixar o tile ESA WorldCover %s.", tile)

    if not local_tifs:
        return None

    vrt_path = wc_dir / "esa_worldcover_2021_10m_wgs84.vrt"
    ds = gdal.BuildVRT(str(vrt_path), local_tifs, srcNodata=0, VRTNodata=0)
    if ds is None:
        raise RuntimeError(f"Falha ao construir VRT ESA WorldCover em {vrt_path}")
    ds.FlushCache()
    ds = None
    LOGGER.info("VRT local ESA WorldCover 10m pronto -> %s (%d tiles)", vrt_path, len(local_tifs))
    return vrt_path


def _apply_worldcover_zonal_filter(
    pivots: gpd.GeoDataFrame,
    wc_vrt: Path,
) -> gpd.GeoDataFrame:
    """Aplica pós-filtro zonal ESA WorldCover 10m (2021) eliminando água/veredas/urbano e dolinas secas.

    Regras aplicadas sobre os polígonos inferidos:
      1. Veto Absoluto: descarta se ``80 (Água) + 90 (Wetlands/Veredas) + 50 (Urbano) > 25%``.
      2. Veto de Dolinas / Cerrado Seco Falso: se ``iou_ana_max < 0.10`` e ``40 (Cropland) < 15%``:
         - Se ``status_operacional == 'INATIVO_POUSIO'`` e ``confidence < 0.86`` (ou ``ndvi_mean < 0.22`` com
           ``10+20+30 > 70%``), descarta (feição natural seca, não pivô).
         - Se ``status_operacional == 'ATIVO_IRRIGANDO'`` com ``confidence >= 0.75`` e ``area_ha >= 15.0``,
           mantém e marca ``conversao_nativa_pos2021 = True``.
    """
    if pivots.empty or not wc_vrt.is_file():
        out = pivots.copy()
        out["wc_cropland_pct"] = np.nan
        out["wc_natural_pct"] = np.nan
        out["wc_water_wet_urb_pct"] = np.nan
        out["conversao_nativa_pos2021"] = False
        return out

    pivots_wgs84 = pivots.to_crs("EPSG:4326")
    keep_mask = np.ones(len(pivots), dtype=bool)
    crop_pcts = np.full(len(pivots), np.nan, dtype=np.float64)
    nat_pcts = np.full(len(pivots), np.nan, dtype=np.float64)
    wwu_pcts = np.full(len(pivots), np.nan, dtype=np.float64)
    conv_flags = np.zeros(len(pivots), dtype=bool)

    vetoed_abs = 0
    vetoed_dolina = 0
    flagged_conv = 0

    with rasterio.open(wc_vrt) as src:
        full_win = Window(0, 0, src.width, src.height)
        for idx, (geom_wgs, row) in enumerate(
            tqdm(
                zip(pivots_wgs84.geometry, pivots.itertuples(index=False), strict=True),
                total=len(pivots),
                desc="Pós-filtro zonal ESA WorldCover 10m",
                unit="pivô",
                dynamic_ncols=True,
                mininterval=0.5,
            )
        ):
            try:
                win = rasterio.windows.from_bounds(*geom_wgs.bounds, transform=src.transform)
                win = win.round_offsets().round_lengths().intersection(full_win)
            except Exception:
                continue
            if win.width < 1 or win.height < 1:
                continue

            arr = src.read(1, window=win)
            w_tf = window_transform(win, src.transform)
            inside = geometry_mask(
                [geom_wgs],
                out_shape=arr.shape,
                transform=w_tf,
                invert=True,
                all_touched=False,
            )
            valid = inside & (arr > 0)
            n_px = int(np.sum(valid))
            if n_px == 0:
                continue

            vals = arr[valid]
            pct_wwu = 100.0 * float(np.sum((vals == 80) | (vals == 90) | (vals == 50))) / n_px
            pct_crop = 100.0 * float(np.sum(vals == 40)) / n_px
            pct_nat = 100.0 * float(np.sum((vals == 10) | (vals == 20) | (vals == 30))) / n_px

            wwu_pcts[idx] = round(pct_wwu, 2)
            crop_pcts[idx] = round(pct_crop, 2)
            nat_pcts[idx] = round(pct_nat, 2)

            # 1. Veto Absoluto: Água (80) + Wetlands/Veredas (90) + Urbano (50) > 25%
            if pct_wwu > 25.0:
                keep_mask[idx] = False
                vetoed_abs += 1
                continue

            # 2. Veto de Dolinas / Cerrado Seco Falso (fora da ANA 2022 e Cropland 2021 < 15%)
            iou_ana = float(getattr(row, "iou_ana_max", 0.0) or 0.0)
            status_op = str(getattr(row, "status_operacional", "ATIVO_IRRIGANDO"))
            conf = float(getattr(row, "confidence", 1.0) or 0.0)
            ndvi_m = float(getattr(row, "ndvi_mean", np.nan))
            area_ha = float(getattr(row, "area_ha", 0.0) or 0.0)

            if iou_ana < 0.10 and pct_crop < 15.0:
                is_dry_natural = (
                    (status_op == "INATIVO_POUSIO" and conf < 0.86)
                    or (np.isfinite(ndvi_m) and ndvi_m < 0.22 and pct_nat > 70.0)
                )
                if is_dry_natural:
                    keep_mask[idx] = False
                    vetoed_dolina += 1
                    continue
                if status_op == "ATIVO_IRRIGANDO" and conf >= 0.75 and area_ha >= 15.0:
                    conv_flags[idx] = True
                    flagged_conv += 1

    out = pivots.copy()
    out["wc_cropland_pct"] = crop_pcts
    out["wc_natural_pct"] = nat_pcts
    out["wc_water_wet_urb_pct"] = wwu_pcts
    out["conversao_nativa_pos2021"] = conv_flags
    filtered = out.loc[keep_mask].reset_index(drop=True)

    LOGGER.info(
        "Pós-filtro ESA WorldCover 10m (2021): %d -> %d pivôs válidos "
        "(veto água/vereda/urbano >25%%: -%d | veto dolina/cerrado seco: -%d | "
        "conversão nativa pós-2021 preliminar WC: %d)",
        len(pivots),
        len(filtered),
        vetoed_abs,
        vetoed_dolina,
        flagged_conv,
    )
    return filtered


PRODES_CERRADO_WFS_URL = "https://" + "terrabrasilis.dpi.inpe.br/geoserver/prodes-cerrado-nb/ows"
MB_NATIVE_CLASSES = (3, 4, 11, 12)
MB_PASTURE_CLASS = 15
MB_CROP_CLASSES = (18, 19, 20, 21, 39, 40, 41, 46, 47, 48, 62)


def _discover_prodes_wfs_typenames(wfs_url: str, timeout_s: int = 30) -> list[str]:
    """Descobre dinamicamente o layer yearly_deforestation no WFS PRODES Cerrado (INPE)."""
    import xml.etree.ElementTree as ET

    fallback = ["prodes-cerrado-nb:yearly_deforestation"]
    try:
        resp = requests.get(
            wfs_url,
            params={"service": "WFS", "version": "1.0.0", "request": "GetCapabilities"},
            timeout=timeout_s,
        )
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        names: list[str] = []
        for elem in root.iter():
            if elem.tag.endswith("Name") and elem.text:
                txt = elem.text.strip()
                if "yearly_deforestation" in txt.lower():
                    names.append(txt)
        if names:
            # Prioriza o nome exato yearly_deforestation
            names.sort(key=lambda n: (n.lower() != "prodes-cerrado-nb:yearly_deforestation", len(n), n))
            return names
    except Exception as exc:
        LOGGER.debug("GetCapabilities PRODES Cerrado falhou (%s); usando typename padrão.", exc)
    return fallback


def _filter_prodes_post2021(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Filtra feições PRODES Cerrado para supressão estritamente pós-2021 (year >= 2022)."""
    import re

    if gdf.empty:
        return gdf
    cols_lower = {c.lower(): c for c in gdf.columns}
    if "year" in cols_lower:
        yr = pd.to_numeric(gdf[cols_lower["year"]], errors="coerce")
        return gdf.loc[yr >= 2022].copy()
    if "ano" in cols_lower:
        yr = pd.to_numeric(gdf[cols_lower["ano"]], errors="coerce")
        return gdf.loc[yr >= 2022].copy()
    for cname in ("class_name", "classname", "classe"):
        if cname in cols_lower:
            yr = (
                gdf[cols_lower[cname]]
                .astype(str)
                .apply(lambda s: int(m.group(1)) if (m := re.search(r"(20\d{2})", s)) else -1)
            )
            return gdf.loc[yr >= 2022].copy()
    return gdf


def _fetch_prodes_cerrado_pos2021(
    bbox_wgs84: tuple[float, float, float, float],
    cache_path: Path,
    crs_metric: str = "EPSG:31983",
) -> gpd.GeoDataFrame:
    """Carrega cache local ou consulta WFS PRODES Cerrado (INPE) pós-2021 recortado ao bbox da Bacia 764."""
    if cache_path.is_file() and cache_path.stat().st_size > 0:
        try:
            cached = gpd.read_file(cache_path, engine="pyogrio")
            if cached.crs is None:
                cached = cached.set_crs(crs_metric)
            elif str(cached.crs) != crs_metric:
                cached = cached.to_crs(crs_metric)
            LOGGER.info(
                "PRODES Cerrado pós-2021 cache hit: %s (%d polígonos)",
                cache_path.name,
                len(cached),
            )
            return cached
        except Exception as exc:
            LOGGER.warning("Cache PRODES corrompido (%s); refazendo consulta WFS...", exc)

    minx, miny, maxx, maxy = bbox_wgs84
    typenames = _discover_prodes_wfs_typenames(PRODES_CERRADO_WFS_URL)
    LOGGER.info(
        "Consultando WFS PRODES Cerrado (INPE) para bbox (%.4f, %.4f, %.4f, %.4f)...",
        minx,
        miny,
        maxx,
        maxy,
    )

    features: list[dict[str, Any]] | None = None
    last_err: Exception | None = None
    for tname in typenames:
        # 1a tentativa: filtro CQL server-side (rápido, já traz apenas year >= 2022)
        cql_variants = [
            {
                "service": "WFS",
                "version": "1.0.0",
                "request": "GetFeature",
                "typeName": tname,
                "outputFormat": "application/json",
                "srsName": "EPSG:4326",
                "CQL_FILTER": f"BBOX(geom,{minx},{miny},{maxx},{maxy},'EPSG:4326') AND year >= 2022",
                "maxFeatures": "50000",
            },
            # 2a tentativa: bbox padrão WFS 1.0.0 sem CQL (imune ao nome da coluna geométrica)
            {
                "service": "WFS",
                "version": "1.0.0",
                "request": "GetFeature",
                "typeName": tname,
                "outputFormat": "application/json",
                "srsName": "EPSG:4326",
                "bbox": f"{minx},{miny},{maxx},{maxy}",
                "maxFeatures": "50000",
            },
        ]
        for params in cql_variants:
            try:
                resp = requests.get(PRODES_CERRADO_WFS_URL, params=params, timeout=120)
                resp.raise_for_status()
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "json" not in ctype and not resp.text.lstrip().startswith("{"):
                    raise ValueError(f"Resposta não-JSON do WFS ({ctype}): {resp.text[:200]}")
                payload = resp.json()
                if isinstance(payload, dict) and "features" in payload:
                    features = payload["features"]
                    LOGGER.info(
                        "WFS PRODES Cerrado (%s): %d feições recebidas.",
                        tname,
                        len(features),
                    )
                    break
            except Exception as exc:
                last_err = exc
                LOGGER.debug("Tentativa WFS PRODES (%s) falhou: %s", tname, exc)
        if features is not None:
            break

    if features is None:
        LOGGER.warning(
            "Falha ao consultar WFS PRODES Cerrado (%s). Prosseguindo apenas com MapBiomas 10m.",
            last_err,
        )
        return gpd.GeoDataFrame(columns=["geometry"], geometry="geometry", crs=crs_metric)

    if features:
        gdf = gpd.GeoDataFrame.from_features(features, crs="EPSG:4326")
        gdf = _filter_prodes_post2021(gdf)
        if not gdf.empty:
            gdf = gdf.to_crs(crs_metric)
            gdf["geometry"] = gdf.geometry.apply(lambda g: make_valid(g) if g is not None and not g.is_valid else g)
            gdf = gdf.loc[gdf.geometry.notna() & (~gdf.geometry.is_empty)].reset_index(drop=True)
        else:
            gdf = gpd.GeoDataFrame(columns=["geometry"], geometry="geometry", crs=crs_metric)
    else:
        gdf = gpd.GeoDataFrame(columns=["geometry"], geometry="geometry", crs=crs_metric)

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(cache_path, layer="prodes_cerrado_pos2021", driver="GPKG", engine="pyogrio")
    LOGGER.info(
        "PRODES Cerrado pós-2021 salvo em cache: %s (%d polígonos >= 2022)",
        cache_path,
        len(gdf),
    )
    return gdf


def _apply_mapbiomas_and_prodes_esg(
    pivots: gpd.GeoDataFrame,
    mb_tif_path: Path,
    prodes_cache_path: Path = Path("data/raw/external/prodes_cerrado_pos2021_bho764.gpkg"),
    crs_metric: str = "EPSG:31983",
) -> gpd.GeoDataFrame:
    """Substitui a validação ESG de conversão nativa pelo padrão MapBiomas 10m (Col. 4, 2021) + PRODES Cerrado (INPE).

    NÃO remove nenhum pivô (preserva integralmente o ``keep_mask`` de 1.061 pivôs).
    Calcula por pivô:
      - ``mb_nativa_pct``: classes nativas do Cerrado ``{3, 4, 11, 12}``.
      - ``mb_pastagem_pct``: classe ``15`` (Pastagem — NÃO é desmatamento nativo).
      - ``mb_lavoura_pct``: classes agrícolas/mosaico ``{18, 19, 20, 21, 39, 40, 41, 46, 47, 48, 62}``.
      - ``prodes_confirmado``: interseção espacial ``>= 10%`` da área do pivô com PRODES Cerrado pós-2021.
    Regra blindada:
      ``conversao_nativa_pos2021 = (novo_pos_ana == 1) & ((mb_nativa_pct >= 50.0) | prodes_confirmado)``.
    """
    out = pivots.copy()
    n_piv = len(out)
    if n_piv == 0:
        out["mb_nativa_pct"] = np.nan
        out["mb_pastagem_pct"] = np.nan
        out["mb_lavoura_pct"] = np.nan
        out["prodes_overlap_pct"] = 0.0
        out["prodes_confirmado"] = False
        return out

    if not mb_tif_path.is_file():
        raise FileNotFoundError(f"Raster MapBiomas 10m (2021) não encontrado: {mb_tif_path}")

    wc_conv_before = (
        out["conversao_nativa_pos2021"].fillna(False).astype(bool).to_numpy()
        if "conversao_nativa_pos2021" in out.columns
        else np.zeros(n_piv, dtype=bool)
    )

    mb_nativa_pcts = np.full(n_piv, np.nan, dtype=np.float64)
    mb_pastagem_pcts = np.full(n_piv, np.nan, dtype=np.float64)
    mb_lavoura_pcts = np.full(n_piv, np.nan, dtype=np.float64)

    with rasterio.open(mb_tif_path) as src:
        pivots_mb = out.to_crs(src.crs) if str(out.crs) != str(src.crs) else out
        full_win = Window(0, 0, src.width, src.height)
        for idx, geom in enumerate(
            tqdm(
                pivots_mb.geometry,
                total=n_piv,
                desc="Validação zonal MapBiomas 10m (2021)",
                unit="pivô",
                dynamic_ncols=True,
                mininterval=0.5,
            )
        ):
            if geom is None or geom.is_empty:
                continue
            try:
                win = rasterio.windows.from_bounds(*geom.bounds, transform=src.transform)
                win = win.round_offsets().round_lengths().intersection(full_win)
            except Exception:
                continue
            if win.width < 1 or win.height < 1:
                continue

            arr = src.read(1, window=win)
            w_tf = window_transform(win, src.transform)
            inside = geometry_mask(
                [geom],
                out_shape=arr.shape,
                transform=w_tf,
                invert=True,
                all_touched=False,
            )
            valid = inside & (arr > 0)
            n_px = int(np.sum(valid))
            if n_px == 0:
                continue

            vals = arr[valid]
            pct_nat = 100.0 * float(np.isin(vals, MB_NATIVE_CLASSES).sum()) / n_px
            pct_past = 100.0 * float(np.sum(vals == MB_PASTURE_CLASS)) / n_px
            pct_crop = 100.0 * float(np.isin(vals, MB_CROP_CLASSES).sum()) / n_px

            mb_nativa_pcts[idx] = round(pct_nat, 2)
            mb_pastagem_pcts[idx] = round(pct_past, 2)
            mb_lavoura_pcts[idx] = round(pct_crop, 2)

    # PRODES Cerrado (INPE) pós-2021 via WFS + cache local
    pivots_wgs84 = out.to_crs("EPSG:4326")
    minx, miny, maxx, maxy = (float(v) for v in pivots_wgs84.total_bounds)
    bbox_wgs84 = (minx - 0.05, miny - 0.05, maxx + 0.05, maxy + 0.05)
    prodes_gdf = _fetch_prodes_cerrado_pos2021(bbox_wgs84, prodes_cache_path, crs_metric=crs_metric)

    prodes_overlap_pcts = np.zeros(n_piv, dtype=np.float64)
    prodes_flags = np.zeros(n_piv, dtype=bool)

    if not prodes_gdf.empty:
        pivots_metric = out.to_crs(crs_metric) if str(out.crs) != crs_metric else out
        prodes_sindex = prodes_gdf.sindex
        prodes_geoms = prodes_gdf.geometry.to_numpy()
        for idx, geom in enumerate(
            tqdm(
                pivots_metric.geometry,
                total=n_piv,
                desc="Cruzamento espacial PRODES Cerrado pós-2021",
                unit="pivô",
                dynamic_ncols=True,
                mininterval=0.5,
            )
        ):
            if geom is None or geom.is_empty or geom.area <= 0.0:
                continue
            cand_idx = list(prodes_sindex.intersection(geom.bounds))
            if not cand_idx:
                continue
            inter_area = 0.0
            hits = []
            for ci in cand_idx:
                pg = prodes_geoms[ci]
                if pg is not None and not pg.is_empty and geom.intersects(pg):
                    hits.append(pg)
            if hits:
                union_hits = hits[0] if len(hits) == 1 else gpd.GeoSeries(hits).union_all()
                inter_area = float(geom.intersection(union_hits).area)
            ov_pct = 100.0 * inter_area / float(geom.area)
            prodes_overlap_pcts[idx] = round(ov_pct, 2)
            if ov_pct >= 10.0:
                prodes_flags[idx] = True

    out["mb_nativa_pct"] = mb_nativa_pcts
    out["mb_pastagem_pct"] = mb_pastagem_pcts
    out["mb_lavoura_pct"] = mb_lavoura_pcts
    out["prodes_overlap_pct"] = prodes_overlap_pcts
    out["prodes_confirmado"] = prodes_flags

    # Nova regra blindada para conversao_nativa_pos2021
    is_new_pos_ana = out["novo_pos_ana"].fillna(False).astype(int).to_numpy() == 1
    mb_nat_ok = np.nan_to_num(mb_nativa_pcts, nan=0.0) >= 50.0
    new_conv_mask = is_new_pos_ana & (mb_nat_ok | prodes_flags)
    out["conversao_nativa_pos2021"] = new_conv_mask

    # Relatório comparativo detalhado: WorldCover vs MapBiomas 10m + PRODES Cerrado
    n_wc_before = int(wc_conv_before.sum())
    n_new_after = int(new_conv_mask.sum())
    n_kept = int((wc_conv_before & new_conv_mask).sum())
    n_added = int((~wc_conv_before & new_conv_mask).sum())
    absolved_mask = wc_conv_before & (~new_conv_mask)
    n_absolved = int(absolved_mask.sum())

    past_arr = np.nan_to_num(mb_pastagem_pcts, nan=0.0)
    crop_arr = np.nan_to_num(mb_lavoura_pcts, nan=0.0)
    nat_arr = np.nan_to_num(mb_nativa_pcts, nan=0.0)
    n_abs_pasture_dom = int((absolved_mask & (past_arr >= 50.0)).sum())
    n_abs_pasture_maj = int((absolved_mask & (past_arr > nat_arr) & (past_arr >= crop_arr) & (past_arr > 0.0)).sum())
    n_abs_crop_maj = int((absolved_mask & (crop_arr > nat_arr) & (crop_arr > past_arr)).sum())
    n_prodes_total = int(prodes_flags.sum())
    n_prodes_in_conv = int((new_conv_mask & prodes_flags).sum())
    n_mb_only = int((new_conv_mask & mb_nat_ok & (~prodes_flags)).sum())
    n_prodes_only = int((new_conv_mask & (~mb_nat_ok) & prodes_flags).sum())

    cmp_table = Table(
        title="Auditoria ESG — Comparação ESA WorldCover vs. MapBiomas 10m (Col. 4) + PRODES Cerrado (INPE)",
        show_lines=True,
    )
    cmp_table.add_column("Métrica ESG (Bacia BHO 764)", style="cyan", no_wrap=False)
    cmp_table.add_column("Pivôs", justify="right", style="bold green")
    cmp_table.add_row("Total de pivôs auditados (keep_mask preservado 1:1)", f"{n_piv:,}")
    cmp_table.add_row("Marcados ANTES (ESA WorldCover Cropland < 15%)", f"{n_wc_before:,}")
    cmp_table.add_row("Confirmados DEPOIS (MapBiomas 10m >=50% Nativa OU PRODES >=10%)", f"{n_new_after:,}")
    cmp_table.add_row("  • Mantidos do conjunto WorldCover anterior", f"{n_kept:,}")
    cmp_table.add_row("  • Novos capturados por MapBiomas 10m + PRODES", f"{n_added:,}")
    cmp_table.add_row("  • Apenas MapBiomas >=50% Nativa / Apenas PRODES / Ambos", f"{n_mb_only:,} / {n_prodes_only:,} / {n_prodes_in_conv - n_prodes_only:,}")
    cmp_table.add_row("  • PRODES Cerrado pós-2021 confirmado (>=10% área, total / em conv.)", f"{n_prodes_total:,} / {n_prodes_in_conv:,}")
    cmp_table.add_row("Absolvidos do falso positivo WorldCover (total)", f"{n_absolved:,}")
    cmp_table.add_row("  • Absolvidos por serem Pastagem (Classe 15 >= 50%)", f"{n_abs_pasture_dom:,}")
    cmp_table.add_row("  • Absolvidos c/ Pastagem (Classe 15) como classe majoritária", f"{n_abs_pasture_maj:,}")
    cmp_table.add_row("  • Absolvidos c/ Lavoura/Mosaico como classe majoritária", f"{n_abs_crop_maj:,}")
    CONSOLE.print(cmp_table)

    LOGGER.info(
        "Validação ESG MapBiomas 10m + PRODES concluída: %d (WC) -> %d (MapBiomas+PRODES) | "
        "absolvidos: %d (Pastagem >=50%%: %d | Pastagem majoritária: %d) | PRODES confirmado: %d",
        n_wc_before,
        n_new_after,
        n_absolved,
        n_abs_pasture_dom,
        n_abs_pasture_maj,
        n_prodes_in_conv,
    )
    return out


def enrich_with_sicar(
    pivots_gdf: gpd.GeoDataFrame,
    outorgas_vig_gdf: gpd.GeoDataFrame,
    outorgas_venc_gdf: gpd.GeoDataFrame,
    otto_union: BaseGeometry | None,
    external_dir: Path,
    crs_metric: str = "EPSG:31983",
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, dict[str, Any]]:
    """Enriquece pivôs auditados com imóveis rurais do SICAR/CEFIR-BA (1:1 invariant) e gera ``imoveis_car_auditados``.

    Regras estritas:
      1. Carregamento recursivo de ``external_dir/sicar/**/*AREA_IMOVEL*.*`` com fallback seguro.
      2. Rigor jurídico: apenas ``ind_status in ['AT', 'PE']`` são regulares; ``SU``/``CA`` isolados para alerta.
      3. Tolerância de margem de rio: ``geometry.buffer(100)`` contra outorgas vigentes e vencidas.
      4. Anti-gleba-mãe sobreposta: seleciona matrícula operacional (``num_area >= area_ha * 0.7``) de menor área;
         aceita ``car_tem_outorga_vigente=True`` de sobrepostos apenas se ``num_area <= 80000`` ha (salvo se único).
      5. Reclassifica ``FORTE_INDICIO_SEM_OUTORGA`` / ``POSSIVEL_ADUCAO_LONGA`` com ``car_tem_outorga_vigente=True``
         para ``REGULAR_ADUCAO_MESMO_CAR``.
    """
    n_in = len(pivots_gdf)
    empty_imoveis = gpd.GeoDataFrame(
        columns=[
            "cod_imovel",
            "municipio",
            "ind_status",
            "num_area",
            "n_pivos",
            "pivos_ativos",
            "pivos_ativos_sem_outorga",
            "area_pivos_ativa_ha",
            "demanda_ativa_m3_h",
            "demanda_ativa_sem_outorga_m3_h",
            "n_outorgas_no_car",
            "vazao_vigente_no_car_m3_h",
            "car_tem_outorga_vigente",
            "car_tem_outorga_vencida",
            "balanco_car_m3_h",
            "geometry",
        ],
        geometry="geometry",
        crs=crs_metric,
    )

    sicar_root = Path(external_dir) / "sicar"
    valid_exts = {".gpkg", ".shp", ".geojson", ".parquet", ".geoparquet"}
    sicar_files = (
        sorted(p for p in sicar_root.rglob("*AREA_IMOVEL*.*") if p.is_file() and p.suffix.lower() in valid_exts)
        if sicar_root.is_dir()
        else []
    )
    if not sicar_files or pivots_gdf.empty:
        LOGGER.info(
            "SICAR/CEFIR: nenhum arquivo '*AREA_IMOVEL*' encontrado em %s (ou 0 pivôs). Prosseguindo sem enriquecimento fundiário.",
            sicar_root,
        )
        return pivots_gdf.copy(), empty_imoveis, {"available": False}

    # 1. Carregamento recursivo, concatenação, reprojeção para EPSG:31983, recorte +5 km e dedup por cod_imovel
    car_frames: list[gpd.GeoDataFrame] = []
    for fpath in tqdm(sicar_files, desc="Carregando imóveis SICAR/CEFIR", unit="arq", dynamic_ncols=True, mininterval=0.5):
        try:
            gdf = gpd.read_parquet(fpath) if fpath.suffix.lower() in {".parquet", ".geoparquet"} else gpd.read_file(fpath, engine="pyogrio")
            if gdf.empty:
                continue
            if gdf.crs is None:
                gdf = gdf.set_crs("EPSG:4326")
            if str(gdf.crs).upper() != crs_metric.upper():
                gdf = gdf.to_crs(crs_metric)
            car_frames.append(gdf)
        except Exception as exc:
            LOGGER.warning("Falha ao ler arquivo SICAR %s: %s", fpath.name, exc)

    if not car_frames:
        LOGGER.info("SICAR/CEFIR: arquivos lidos estavam vazios. Prosseguindo sem enriquecimento fundiário.")
        return pivots_gdf.copy(), empty_imoveis, {"available": False}

    car_all = gpd.GeoDataFrame(pd.concat(car_frames, ignore_index=True), crs=crs_metric)
    car_all = car_all[car_all.geometry.notna() & (~car_all.geometry.is_empty)].copy()

    # Garante geometrias válidas
    geoms_arr = car_all.geometry.to_numpy()
    invalid_mask = ~np.array([bool(g.is_valid) for g in geoms_arr], dtype=bool)
    if np.any(invalid_mask):
        geoms_arr = geoms_arr.copy()
        for idx_bad in np.where(invalid_mask)[0]:
            geoms_arr[idx_bad] = make_valid(geoms_arr[idx_bad])
        car_all["geometry"] = geoms_arr

    # Recorte espacial pela união das Ottobacias (+ 5 km)
    if otto_union is not None and not otto_union.is_empty:
        clip_gdf = gpd.GeoDataFrame({"_k": [1]}, geometry=[otto_union.buffer(5000.0)], crs=crs_metric)
        car_all = gpd.sjoin(car_all, clip_gdf[["geometry"]], how="inner", predicate="intersects")
        car_all = car_all.drop(columns=["index_right"], errors="ignore")

    if car_all.empty:
        LOGGER.info("SICAR/CEFIR: 0 imóveis intersectaram a bacia (+5 km).")
        return pivots_gdf.copy(), empty_imoveis, {"available": False}

    # Normalização de campos obrigatórios e deduplicação por cod_imovel
    if "cod_imovel" not in car_all.columns:
        car_all["cod_imovel"] = [f"CAR_{i:07d}" for i in range(len(car_all))]
    car_all["cod_imovel"] = car_all["cod_imovel"].astype(str).str.strip()
    if "municipio" not in car_all.columns:
        car_all["municipio"] = "NA"
    car_all["municipio"] = car_all["municipio"].fillna("NA").astype(str).str.strip()
    if "ind_status" not in car_all.columns:
        car_all["ind_status"] = "AT"
    car_all["ind_status"] = car_all["ind_status"].fillna("AT").astype(str).str.strip().str.upper()

    geom_area_ha = car_all.geometry.area / 10_000.0
    if "num_area" in car_all.columns:
        car_all["num_area"] = pd.to_numeric(car_all["num_area"], errors="coerce").fillna(geom_area_ha).round(2)
    else:
        car_all["num_area"] = geom_area_ha.round(2)

    # Prioriza AT > PE > SU > CA e registros mais recentes ao deduplicar por cod_imovel
    status_rank = {"AT": 0, "PE": 1, "SU": 2, "CA": 3}
    car_all["_st_rank"] = car_all["ind_status"].map(status_rank).fillna(9)
    car_all = car_all.sort_values(["_st_rank", "num_area"], ascending=[True, False]).drop_duplicates(
        subset=["cod_imovel"]
    ).drop(columns=["_st_rank"]).reset_index(drop=True)

    # 2. Rigor jurídico (AT/PE regulares vs SU/CA isolados) + tolerância de margem de rio (+100 m)
    car_reg = car_all[car_all["ind_status"].isin(["AT", "PE"])].copy().reset_index(drop=True)
    car_susp = car_all[car_all["ind_status"].isin(["SU", "CA"])].copy().reset_index(drop=True)

    LOGGER.info(
        "SICAR/CEFIR carregado (%d arquivos): %d imóveis únicos na bacia (+5 km) -> "
        "%d regulares (AT/PE) | %d suspensos/cancelados (SU/CA)",
        len(sicar_files),
        len(car_all),
        len(car_reg),
        len(car_susp),
    )

    car_reg["n_outorgas_no_car"] = 0
    car_reg["vazao_vigente_no_car_m3_h"] = 0.0
    car_reg["car_tem_outorga_vigente"] = False
    car_reg["car_tem_outorga_vencida"] = False

    if not car_reg.empty:
        car_buf100 = gpd.GeoDataFrame(
            {"cod_imovel": car_reg["cod_imovel"].values},
            geometry=car_reg.geometry.buffer(100.0),
            crs=crs_metric,
        )

        if not outorgas_vig_gdf.empty:
            vig_q = outorgas_vig_gdf[["geometry"]].copy()
            vig_q["_q"] = (
                pd.to_numeric(outorgas_vig_gdf["flow_m3_h"], errors="coerce").fillna(0.0)
                if "flow_m3_h" in outorgas_vig_gdf.columns
                else 0.0
            )
            vig_q["_oid"] = np.arange(len(vig_q))
            j_vig = gpd.sjoin(car_buf100, vig_q, how="inner", predicate="intersects").drop_duplicates(
                subset=["cod_imovel", "_oid"]
            )
            if not j_vig.empty:
                vig_agg = j_vig.groupby("cod_imovel").agg(
                    n_out=("_oid", "count"),
                    q_sum=("_q", "sum"),
                )
                car_reg["n_outorgas_no_car"] = car_reg["cod_imovel"].map(vig_agg["n_out"]).fillna(0).astype(int)
                car_reg["vazao_vigente_no_car_m3_h"] = car_reg["cod_imovel"].map(vig_agg["q_sum"]).fillna(0.0).round(2)
                car_reg["car_tem_outorga_vigente"] = car_reg["n_outorgas_no_car"] > 0

        if not outorgas_venc_gdf.empty:
            venc_pts = outorgas_venc_gdf[["geometry"]].copy()
            venc_pts["_vid"] = np.arange(len(venc_pts))
            j_venc = gpd.sjoin(car_buf100, venc_pts, how="inner", predicate="intersects").drop_duplicates(
                subset=["cod_imovel"]
            )
            if not j_venc.empty:
                venc_codes = set(j_venc["cod_imovel"].astype(str))
                car_reg["car_tem_outorga_vencida"] = car_reg["cod_imovel"].isin(venc_codes)

    # 3. Cruzamento Pivô (representative_point) x Imóvel com Regra Anti-Sobreposição (1:1 Invariant)
    piv_pts = gpd.GeoDataFrame(
        {
            "_piv_idx": np.arange(n_in, dtype=np.int64),
            "_piv_area_ha": pivots_gdf["area_ha"].to_numpy(dtype=np.float64),
        },
        geometry=pivots_gdf.geometry.representative_point(),
        crs=crs_metric,
    )

    reg_by_piv: dict[int, list[int]] = {}
    if not car_reg.empty:
        j_reg = gpd.sjoin(
            piv_pts[["_piv_idx", "geometry"]],
            car_reg[["geometry"]],
            how="inner",
            predicate="within",
        )
        for p_idx, c_idx in zip(j_reg["_piv_idx"].to_numpy(), j_reg["index_right"].to_numpy(), strict=True):
            reg_by_piv.setdefault(int(p_idx), []).append(int(c_idx))

    susp_by_piv: dict[int, list[int]] = {}
    if not car_susp.empty:
        j_susp = gpd.sjoin(
            piv_pts[["_piv_idx", "geometry"]],
            car_susp[["geometry"]],
            how="inner",
            predicate="within",
        )
        for p_idx, c_idx in zip(j_susp["_piv_idx"].to_numpy(), j_susp["index_right"].to_numpy(), strict=True):
            susp_by_piv.setdefault(int(p_idx), []).append(int(c_idx))

    # Pré-extrai arrays NumPy para resolução O(N) ultra-rápida sem overhead do pandas
    reg_cod = car_reg["cod_imovel"].to_numpy() if not car_reg.empty else np.array([])
    reg_mun = car_reg["municipio"].to_numpy() if not car_reg.empty else np.array([])
    reg_st = car_reg["ind_status"].to_numpy() if not car_reg.empty else np.array([])
    reg_area = car_reg["num_area"].to_numpy(dtype=np.float64) if not car_reg.empty else np.array([])
    reg_has_vig = car_reg["car_tem_outorga_vigente"].to_numpy(dtype=bool) if not car_reg.empty else np.array([])
    reg_q_vig = car_reg["vazao_vigente_no_car_m3_h"].to_numpy(dtype=np.float64) if not car_reg.empty else np.array([])

    susp_cod = car_susp["cod_imovel"].to_numpy() if not car_susp.empty else np.array([])
    susp_mun = car_susp["municipio"].to_numpy() if not car_susp.empty else np.array([])
    susp_st = car_susp["ind_status"].to_numpy() if not car_susp.empty else np.array([])
    susp_area = car_susp["num_area"].to_numpy(dtype=np.float64) if not car_susp.empty else np.array([])

    out_cod: list[str] = []
    out_mun: list[str] = []
    out_st: list[str] = []
    out_area: list[float] = []
    out_has_vig: list[bool] = []
    out_q_vig: list[float] = []

    piv_areas = pivots_gdf["area_ha"].to_numpy(dtype=np.float64)
    for i in range(n_in):
        p_ha = float(piv_areas[i])
        cands = reg_by_piv.get(i)
        if cands:
            # Matrícula principal: imóvel operacional (num_area >= area_ha * 0.7) de MENOR num_area
            op_cands = [c for c in cands if reg_area[c] >= p_ha * 0.7]
            if op_cands:
                primary = min(op_cands, key=lambda c: reg_area[c])
            else:
                primary = max(cands, key=lambda c: reg_area[c])

            # Anti-gleba-fantasma (> 80.000 ha): aceita outorga de sobrepostos apenas se num_area <= 80.000 ha,
            # salvo se for o único imóvel contendo o pivô
            if len(cands) == 1:
                elig = cands
            else:
                elig = [c for c in cands if reg_area[c] <= 80_000.0]
                if not elig:
                    elig = [primary]

            elig_with_vig = [c for c in elig if reg_has_vig[c]]
            has_vig = len(elig_with_vig) > 0
            if reg_has_vig[primary] and primary in elig:
                q_vig = float(reg_q_vig[primary])
            elif elig_with_vig:
                best_vig_c = min(elig_with_vig, key=lambda c: reg_area[c])
                q_vig = float(reg_q_vig[best_vig_c])
            else:
                q_vig = 0.0

            out_cod.append(str(reg_cod[primary]))
            out_mun.append(str(reg_mun[primary]))
            out_st.append(str(reg_st[primary]))
            out_area.append(round(float(reg_area[primary]), 2))
            out_has_vig.append(bool(has_vig))
            out_q_vig.append(round(q_vig, 2))
            continue

        # Fallback: verifica se cai em imóvel Suspenso (SU) ou Cancelado (CA)
        s_cands = susp_by_piv.get(i)
        if s_cands:
            op_s = [c for c in s_cands if susp_area[c] >= p_ha * 0.7]
            primary_s = min(op_s, key=lambda c: susp_area[c]) if op_s else max(s_cands, key=lambda c: susp_area[c])
            out_cod.append(str(susp_cod[primary_s]))
            out_mun.append(str(susp_mun[primary_s]))
            out_st.append(str(susp_st[primary_s]))
            out_area.append(round(float(susp_area[primary_s]), 2))
            out_has_vig.append(False)
            out_q_vig.append(0.0)
        else:
            out_cod.append("SEM_CADASTRO_CAR")
            out_mun.append("NA")
            out_st.append("SEM_CAR")
            out_area.append(float("nan"))
            out_has_vig.append(False)
            out_q_vig.append(0.0)

    pivots_out = pivots_gdf.copy().reset_index(drop=True)
    pivots_out["cod_imovel_car"] = out_cod
    pivots_out["municipio_car"] = out_mun
    pivots_out["status_car"] = out_st
    pivots_out["area_imovel_car_ha"] = out_area
    pivots_out["car_tem_outorga_vigente"] = out_has_vig
    pivots_out["vazao_vigente_no_car_m3_h"] = out_q_vig

    # Trava obrigatória 1:1 — proibido duplicar ou perder qualquer pivô
    assert len(pivots_out) == n_in, f"Violação do invariante 1:1 SICAR: {len(pivots_out)} != {n_in}"

    # 4. Refinamento Jurídico-Hídrico: absolve >5km e 2-5km quando há outorga vigente no mesmo CAR
    prev_status = pivots_out["status_auditoria"].astype(str)
    is_at = pivots_out["status_operacional"].astype(str).isin(("ATIVO_IRRIGANDO", "ATIVO"))
    car_vig = pivots_out["car_tem_outorga_vigente"].astype(bool)

    was_sem_out = prev_status == "FORTE_INDICIO_SEM_OUTORGA"
    was_ad_longa = prev_status == "POSSIVEL_ADUCAO_LONGA"

    reclass_mask = (was_sem_out | was_ad_longa) & car_vig
    pivots_out.loc[reclass_mask, "status_auditoria"] = "REGULAR_ADUCAO_MESMO_CAR"

    # Constrói layer leve 'imoveis_car_auditados' contendo APENAS os imóveis que possuem pivôs
    used_codes = set(pivots_out.loc[pivots_out["cod_imovel_car"] != "SEM_CADASTRO_CAR", "cod_imovel_car"])
    car_with_pivots = car_all[car_all["cod_imovel"].isin(used_codes)].copy()

    # Re-anexa atributos de outorga do CAR (regulares têm os valores calculados; SU/CA ficam 0/False)
    if not car_reg.empty:
        reg_meta = car_reg.set_index("cod_imovel")[
            ["n_outorgas_no_car", "vazao_vigente_no_car_m3_h", "car_tem_outorga_vigente", "car_tem_outorga_vencida"]
        ]
        car_with_pivots["n_outorgas_no_car"] = car_with_pivots["cod_imovel"].map(reg_meta["n_outorgas_no_car"]).fillna(0).astype(int)
        car_with_pivots["vazao_vigente_no_car_m3_h"] = car_with_pivots["cod_imovel"].map(reg_meta["vazao_vigente_no_car_m3_h"]).fillna(0.0).round(2)
        car_with_pivots["car_tem_outorga_vigente"] = car_with_pivots["cod_imovel"].map(reg_meta["car_tem_outorga_vigente"]).fillna(False).astype(bool)
        car_with_pivots["car_tem_outorga_vencida"] = car_with_pivots["cod_imovel"].map(reg_meta["car_tem_outorga_vencida"]).fillna(False).astype(bool)
    else:
        car_with_pivots["n_outorgas_no_car"] = 0
        car_with_pivots["vazao_vigente_no_car_m3_h"] = 0.0
        car_with_pivots["car_tem_outorga_vigente"] = False
        car_with_pivots["car_tem_outorga_vencida"] = False

    piv_car_tmp = pivots_out[pivots_out["cod_imovel_car"] != "SEM_CADASTRO_CAR"].copy()
    if not piv_car_tmp.empty and not car_with_pivots.empty:
        p_is_at = piv_car_tmp["status_operacional"].astype(str).isin(("ATIVO_IRRIGANDO", "ATIVO"))
        p_sem_at = p_is_at & (piv_car_tmp["status_auditoria"] == "FORTE_INDICIO_SEM_OUTORGA")
        piv_car_tmp["_at"] = p_is_at.astype(int)
        piv_car_tmp["_sem_at"] = p_sem_at.astype(int)
        piv_car_tmp["_area_at"] = np.where(p_is_at, piv_car_tmp["area_ha"], 0.0)
        piv_car_tmp["_dem_at"] = np.where(p_is_at, piv_car_tmp["demanda_estimada_m3_h"], 0.0)
        piv_car_tmp["_dem_sem_at"] = np.where(p_sem_at, piv_car_tmp["demanda_estimada_m3_h"], 0.0)

        farm_agg = (
            piv_car_tmp.groupby("cod_imovel_car", dropna=False)
            .agg(
                n_pivos=("pivot_id", "count"),
                pivos_ativos=("_at", "sum"),
                pivos_ativos_sem_outorga=("_sem_at", "sum"),
                area_pivos_ativa_ha=("_area_at", "sum"),
                demanda_ativa_m3_h=("_dem_at", "sum"),
                demanda_ativa_sem_outorga_m3_h=("_dem_sem_at", "sum"),
            )
            .reset_index()
            .rename(columns={"cod_imovel_car": "cod_imovel"})
        )
        imoveis_auditados = car_with_pivots[
            [
                "cod_imovel",
                "municipio",
                "ind_status",
                "num_area",
                "n_outorgas_no_car",
                "vazao_vigente_no_car_m3_h",
                "car_tem_outorga_vigente",
                "car_tem_outorga_vencida",
                "geometry",
            ]
        ].merge(farm_agg, on="cod_imovel", how="inner")
        imoveis_auditados["area_pivos_ativa_ha"] = imoveis_auditados["area_pivos_ativa_ha"].round(2)
        imoveis_auditados["demanda_ativa_m3_h"] = imoveis_auditados["demanda_ativa_m3_h"].round(2)
        imoveis_auditados["demanda_ativa_sem_outorga_m3_h"] = imoveis_auditados["demanda_ativa_sem_outorga_m3_h"].round(2)
        imoveis_auditados["balanco_car_m3_h"] = (
            imoveis_auditados["vazao_vigente_no_car_m3_h"] - imoveis_auditados["demanda_ativa_m3_h"]
        ).round(2)
        imoveis_auditados = imoveis_auditados.sort_values(
            ["demanda_ativa_sem_outorga_m3_h", "demanda_ativa_m3_h"], ascending=[False, False]
        ).reset_index(drop=True)
    else:
        imoveis_auditados = empty_imoveis

    sicar_stats: dict[str, Any] = {
        "available": True,
        "n_imoveis_com_pivos": len(imoveis_auditados),
        "absolvidos_gt5km_total": int((was_sem_out & car_vig).sum()),
        "absolvidos_gt5km_ativos": int((was_sem_out & car_vig & is_at).sum()),
        "absolvidos_2a5km_total": int((was_ad_longa & car_vig).sum()),
        "absolvidos_2a5km_ativos": int((was_ad_longa & car_vig & is_at).sum()),
        "confirmados_sem_outorga_total": int((was_sem_out & (~car_vig)).sum()),
        "confirmados_sem_outorga_ativos": int((was_sem_out & (~car_vig) & is_at).sum()),
        "pivos_car_suspenso": int(pivots_out["status_car"].isin(["SU", "CA"]).sum()),
        "pivos_sem_car": int((pivots_out["status_car"] == "SEM_CAR").sum()),
    }
    return pivots_out, imoveis_auditados, sicar_stats


def _write_qgis_qml_styles(styles_dir: Path) -> list[Path]:
    """Gera arquivos de estilo ``.qml`` (QGIS 3.x) para pivôs auditados (6 níveis c/ SICAR), outorgas e Ottobacias."""
    styles_dir.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []

    pivos_qml = styles_dir / "pivos_auditados.qml"
    pivos_qml.write_text(
        """<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>
<qgis version="3.34.0" styleCategories="Symbology">
  <renderer-v2 type="categorizedSymbol" attr="status_auditoria" symbollevels="0" enableorderby="0">
    <categories>
      <category value="REGULAR_DIRETO" label="Regular Direto (&lt;= 500 m, vigente)" symbol="0" render="true"/>
      <category value="REGULAR_ADUCAO_MESMO_CAR" label="Regular Adução Mesmo CAR (outorga vigente na fazenda)" symbol="1" render="true"/>
      <category value="POSSIVEL_ADUCAO_CURTA" label="Possível Adução Curta (500 m - 2 km, vigente)" symbol="2" render="true"/>
      <category value="POSSIVEL_ADUCAO_LONGA" label="Possível Adução Longa (2 km - 5 km, vigente)" symbol="3" render="true"/>
      <category value="OUTORGA_VENCIDA_PROXIMA" label="Outorga Vencida Próxima (&lt;= 3 km, sem vigente em 5 km)" symbol="4" render="true"/>
      <category value="FORTE_INDICIO_SEM_OUTORGA" label="Forte Indício Sem Outorga (&gt; 5 km e sem outorga no CAR)" symbol="5" render="true"/>
    </categories>
    <symbols>
      <symbol type="fill" name="0" alpha="0.70"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="16,185,129,120"/>
          <Option name="outline_color" type="QString" value="5,150,105,255"/>
          <Option name="outline_width" type="QString" value="0.5"/>
        </Option></layer></symbol>
      <symbol type="fill" name="1" alpha="0.72"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="0,204,153,130"/>
          <Option name="outline_color" type="QString" value="0,153,115,255"/>
          <Option name="outline_width" type="QString" value="0.55"/>
        </Option></layer></symbol>
      <symbol type="fill" name="2" alpha="0.70"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="56,189,248,120"/>
          <Option name="outline_color" type="QString" value="2,132,199,255"/>
          <Option name="outline_width" type="QString" value="0.5"/>
        </Option></layer></symbol>
      <symbol type="fill" name="3" alpha="0.75"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="245,158,11,130"/>
          <Option name="outline_color" type="QString" value="217,119,6,255"/>
          <Option name="outline_width" type="QString" value="0.55"/>
        </Option></layer></symbol>
      <symbol type="fill" name="4" alpha="0.78"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="147,51,234,140"/>
          <Option name="outline_color" type="QString" value="107,33,168,255"/>
          <Option name="outline_width" type="QString" value="0.65"/>
        </Option></layer></symbol>
      <symbol type="fill" name="5" alpha="0.80"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="239,68,68,150"/>
          <Option name="outline_color" type="QString" value="185,28,28,255"/>
          <Option name="outline_width" type="QString" value="0.7"/>
        </Option></layer></symbol>
    </symbols>
  </renderer-v2>
</qgis>
""",
        encoding="utf-8",
    )
    created.append(pivos_qml)

    outorgas_qml = styles_dir / "outorgas_irrigacao.qml"
    outorgas_qml.write_text(
        """<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>
<qgis version="3.34.0" styleCategories="Symbology">
  <renderer-v2 type="categorizedSymbol" attr="tipo_captacao" symbollevels="0" enableorderby="0">
    <categories>
      <category value="SUBTERRANEA" label="Outorga Subterrânea Vigente (Aquífero Urucuia)" symbol="0" render="true"/>
      <category value="SUPERFICIAL" label="Outorga Superficial Vigente (Rio / Canal)" symbol="1" render="true"/>
    </categories>
    <symbols>
      <symbol type="marker" name="0" alpha="1.0"><layer class="SimpleMarker" pass="0" enabled="1">
        <Option type="Map">
          <Option name="name" type="QString" value="diamond"/>
          <Option name="color" type="QString" value="139,92,246,255"/>
          <Option name="outline_color" type="QString" value="255,255,255,255"/>
          <Option name="size" type="QString" value="3.2"/>
        </Option></layer></symbol>
      <symbol type="marker" name="1" alpha="1.0"><layer class="SimpleMarker" pass="0" enabled="1">
        <Option type="Map">
          <Option name="name" type="QString" value="circle"/>
          <Option name="color" type="QString" value="6,182,212,255"/>
          <Option name="outline_color" type="QString" value="255,255,255,255"/>
          <Option name="size" type="QString" value="3.0"/>
        </Option></layer></symbol>
    </symbols>
  </renderer-v2>
</qgis>
""",
        encoding="utf-8",
    )
    created.append(outorgas_qml)

    otto_qml = styles_dir / "ottobacias_balanco.qml"
    otto_qml.write_text(
        """<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>
<qgis version="3.34.0" styleCategories="Symbology">
  <renderer-v2 type="graduatedSymbol" attr="area_ativa_sem_outorga_ha" symbollevels="0" enableorderby="0">
    <ranges>
      <range lower="0" upper="0.1" label="0 ha (Sem área ativa &gt; 5 km)" symbol="0" render="true"/>
      <range lower="0.1" upper="500" label="0.1 - 500 ha (Ativos &gt; 5 km)" symbol="1" render="true"/>
      <range lower="500" upper="2000" label="500 - 2.000 ha (Ativos &gt; 5 km)" symbol="2" render="true"/>
      <range lower="2000" upper="100000" label="&gt; 2.000 ha (Crítico Ativo)" symbol="3" render="true"/>
    </ranges>
    <symbols>
      <symbol type="fill" name="0" alpha="0.35"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="241,245,249,80"/>
          <Option name="outline_color" type="QString" value="100,116,139,255"/>
          <Option name="outline_width" type="QString" value="0.35"/>
        </Option></layer></symbol>
      <symbol type="fill" name="1" alpha="0.45"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="254,240,138,110"/>
          <Option name="outline_color" type="QString" value="100,116,139,255"/>
          <Option name="outline_width" type="QString" value="0.4"/>
        </Option></layer></symbol>
      <symbol type="fill" name="2" alpha="0.55"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="251,146,60,130"/>
          <Option name="outline_color" type="QString" value="124,45,18,255"/>
          <Option name="outline_width" type="QString" value="0.45"/>
        </Option></layer></symbol>
      <symbol type="fill" name="3" alpha="0.65"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="220,38,38,150"/>
          <Option name="outline_color" type="QString" value="127,29,29,255"/>
          <Option name="outline_width" type="QString" value="0.55"/>
        </Option></layer></symbol>
    </symbols>
  </renderer-v2>
</qgis>
""",
        encoding="utf-8",
    )
    created.append(otto_qml)
    return created


def audit_water_permits(cfg: dict[str, Any]) -> Path:
    """Etapa 05: Auditoria de outorgas (4 níveis), expansão pós-ANA, balanço hídrico e pacote QGIS."""
    crs_metric = str(cfg["project"]["crs_metric"])
    paths = cfg["paths"]
    audit_cfg = cfg["audit"]

    detected_path = Path(paths["detected_pivots_gpkg"])
    raw_gpkg = Path(paths["raw_gpkg"])
    audit_gpkg = Path(paths["audit_gpkg"])
    qgis_styles_dir = Path(paths.get("qgis_styles_dir", "data/outputs/qgis_styles"))
    subbasin_parquet = Path(paths["audit_subbasin_parquet"])
    subbasin_csv = Path(paths["audit_subbasin_csv"])

    if not detected_path.is_file():
        raise FileNotFoundError(
            f"Arquivo de pivôs detectados não encontrado: {detected_path}. Execute --step infer primeiro."
        )

    pivots = gpd.read_file(detected_path, engine="pyogrio")
    if pivots.crs is None or str(pivots.crs).upper() != crs_metric.upper():
        pivots = pivots.to_crs(crs_metric)

    # 1. Recorte estrito aos pivôs cujo centróide cai DENTRO das ottobacias Nível 6 filtradas
    otto_layer = _resolve_gpkg_layer(raw_gpkg, ("ottobacias", "ottobacias_bho"))
    ottobacias = gpd.GeoDataFrame()
    otto_id_col = "cobacia"
    if otto_layer is not None:
        ottobacias = gpd.read_file(raw_gpkg, layer=otto_layer, engine="pyogrio")
        if not ottobacias.empty and (ottobacias.crs is None or str(ottobacias.crs).upper() != crs_metric.upper()):
            ottobacias = ottobacias.to_crs(crs_metric)
        if not ottobacias.empty:
            otto_id_col = "cobacia" if "cobacia" in ottobacias.columns else ottobacias.columns[0]
            n_before_clip = len(pivots)
            centroids_gdf = gpd.GeoDataFrame(
                {"pivot_id": pivots["pivot_id"]},
                geometry=pivots.geometry.centroid,
                crs=crs_metric,
            )
            otto_join = gpd.sjoin(
                centroids_gdf,
                ottobacias[[otto_id_col, "geometry"]],
                how="inner",
                predicate="within",
            ).drop_duplicates(subset=["pivot_id"])
            cobacia_map = otto_join.set_index("pivot_id")[otto_id_col].astype(str).to_dict()
            pivots = pivots[pivots["pivot_id"].isin(cobacia_map)].copy().reset_index(drop=True)
            pivots["cobacia"] = pivots["pivot_id"].map(cobacia_map)
            LOGGER.info(
                "Recorte estrito pelas Ottobacias Nível 6 (centróide within): %d -> [bold green]%d[/bold green] pivôs.",
                n_before_clip,
                len(pivots),
            )
    else:
        LOGGER.warning("Camada 'ottobacias' não encontrada em %s.", raw_gpkg)
        pivots["cobacia"] = "BACIA_CORRENTINA"

    # 1b. Recalcula NDVI físico direto dos uint16 *_B08.tif e *_B04.tif (offset = 0.0) sem re-rodar GPU
    inf_cfg = cfg.get("inference", {})
    rad_cfg = cfg.get("radiometry", {})
    s2_infer_dir = Path(paths.get("s2_infer_dir", "data/interim/s2_infer"))
    ndvi_mean_thr = float(inf_cfg.get("active_ndvi_mean_threshold", 0.32))
    ndvi_p75_thr = float(inf_cfg.get("active_ndvi_p75_threshold", 0.42))
    nodata_val = float(rad_cfg.get("nodata_value", 0.0))
    if not pivots.empty and s2_infer_dir.is_dir() and list(s2_infer_dir.glob("*_B08.tif")) and list(s2_infer_dir.glob("*_B04.tif")):
        ndvi_means, ndvi_p75s, status_op = compute_ndvi_from_raw_s2_bands(
            pivots.geometry.tolist(),
            s2_infer_dir=s2_infer_dir,
            target_crs=crs_metric,
            nodata_value=nodata_val,
            ndvi_mean_thr=ndvi_mean_thr,
            ndvi_p75_thr=ndvi_p75_thr,
        )
        pivots["ndvi_mean"] = ndvi_means
        pivots["ndvi_p75"] = ndvi_p75s
        pivots["status_operacional"] = status_op

    # 2. Comparação temporal 2025 vs pivots_ana (oficiais ANA 2022) + Pós-filtro ESA WorldCover 10m
    pivots["area_ha"] = (pivots.geometry.area / 10_000.0).round(3)
    novo_iou_thr = float(audit_cfg.get("novo_pos_ana_iou_threshold", 0.10))
    recovery_iou_thr = float(audit_cfg.get("ana_recovery_iou_threshold", 0.30))
    ana_layer = _resolve_gpkg_layer(raw_gpkg, ("pivots_ana",))
    pivots_ana = gpd.GeoDataFrame()
    if ana_layer is not None and not pivots.empty:
        pivots_ana = gpd.read_file(raw_gpkg, layer=ana_layer, engine="pyogrio")
        if not pivots_ana.empty:
            if pivots_ana.crs is None or str(pivots_ana.crs).upper() != crs_metric.upper():
                pivots_ana = pivots_ana.to_crs(crs_metric)
            ana_geoms = pivots_ana.geometry.to_numpy()
            ana_tree = STRtree(ana_geoms)
            max_ious: list[float] = []
            is_new_flags: list[bool] = []
            for det_geom in pivots.geometry:
                cands = ana_tree.query(det_geom, predicate="intersects")
                best_iou = 0.0
                for c_idx in cands:
                    ana_g = ana_geoms[int(c_idx)]
                    inter_a = float(det_geom.intersection(ana_g).area)
                    if inter_a <= 0.0:
                        continue
                    union_a = float(det_geom.union(ana_g).area)
                    if union_a > 0.0:
                        best_iou = max(best_iou, inter_a / union_a)
                max_ious.append(round(best_iou, 4))
                is_new_flags.append(best_iou < novo_iou_thr)
            pivots["iou_ana_max"] = max_ious
            pivots["novo_pos_ana"] = is_new_flags
        else:
            pivots["iou_ana_max"] = 0.0
            pivots["novo_pos_ana"] = False
    else:
        pivots["iou_ana_max"] = 0.0
        pivots["novo_pos_ana"] = False

    # 2b. Pós-filtro zonal com ESA WorldCover 10m (v200, 2021) antes da auditoria jurídica
    wc_dir = Path(paths.get("worldcover_dir", "data/interim/worldcover"))
    if not pivots.empty:
        ref_wgs = (ottobacias if not ottobacias.empty else pivots).to_crs("EPSG:4326")
        b_wgs = tuple(float(v) for v in ref_wgs.total_bounds)
        wc_vrt = _ensure_worldcover_local_vrt(b_wgs, wc_dir)
        if wc_vrt is not None:
            pivots = _apply_worldcover_zonal_filter(pivots, wc_vrt)
        else:
            pivots["wc_cropland_pct"] = np.nan
            pivots["wc_natural_pct"] = np.nan
            pivots["wc_water_wet_urb_pct"] = np.nan
            pivots["conversao_nativa_pos2021"] = False
    else:
        pivots["wc_cropland_pct"] = np.nan
        pivots["wc_natural_pct"] = np.nan
        pivots["wc_water_wet_urb_pct"] = np.nan
        pivots["conversao_nativa_pos2021"] = False

    # 2b-bis. Validação ESG Nacional: MapBiomas 10m (Col. 4, 2021) + PRODES Cerrado (INPE)
    mb_tif_path = Path(paths.get("mapbiomas_2021_tif", "data/raw/external/mapbiomas_10m_2021_bho764.tif"))
    prodes_cache_path = Path(paths.get("prodes_cerrado_cache", "data/raw/external/prodes_cerrado_pos2021_bho764.gpkg"))
    if not pivots.empty:
        pivots = _apply_mapbiomas_and_prodes_esg(
            pivots,
            mb_tif_path,
            prodes_cache_path=prodes_cache_path,
            crs_metric=crs_metric,
        )
    else:
        pivots["mb_nativa_pct"] = np.nan
        pivots["mb_pastagem_pct"] = np.nan
        pivots["mb_lavoura_pct"] = np.nan
        pivots["prodes_overlap_pct"] = 0.0
        pivots["prodes_confirmado"] = False

    # 2c. Taxa de Recuperação sobre Base Oficial ANA 2022 (IoU >= 0.30) após filtro WorldCover
    ana_s2_covered_count = 0
    ana_recovered_count = 0
    if not pivots_ana.empty and not pivots.empty:
        ana_in_basin = pivots_ana
        if not ottobacias.empty:
            ana_cent = gpd.GeoDataFrame(
                {"_ana_idx": np.arange(len(pivots_ana))},
                geometry=pivots_ana.geometry.centroid,
                crs=crs_metric,
            )
            ana_j = gpd.sjoin(ana_cent, ottobacias[["geometry"]], how="inner", predicate="within")
            ana_in_basin = pivots_ana.iloc[ana_j["_ana_idx"].unique()].reset_index(drop=True)

        cov_vrt = s2_infer_dir / f"{s2_infer_dir.name}_B04_{crs_metric.replace(':', '_')}_10m.vrt"
        if not cov_vrt.is_file():
            legacy_cov_vrt = s2_infer_dir / f"s2_correntina_2025_B04_{crs_metric.replace(':', '_')}_10m.vrt"
            cov_vrt = legacy_cov_vrt if legacy_cov_vrt.is_file() else Path(paths["inference_mosaic_vrt"])

        ana_covered_geoms: list[BaseGeometry] = []
        if cov_vrt.is_file() and not ana_in_basin.empty:
            with rasterio.open(cov_vrt) as cov_src:
                full_cov_win = Window(0, 0, cov_src.width, cov_src.height)
                for ag in ana_in_basin.geometry:
                    try:
                        w = rasterio.windows.from_bounds(*ag.bounds, transform=cov_src.transform)
                        w = w.round_offsets().round_lengths().intersection(full_cov_win)
                    except Exception:
                        continue
                    if w.width < 1 or w.height < 1:
                        continue
                    chip_val = cov_src.read(1, window=w)
                    if np.any(chip_val > nodata_val):
                        ana_covered_geoms.append(ag)
        else:
            ana_covered_geoms = list(ana_in_basin.geometry.values)

        ana_s2_covered_count = len(ana_covered_geoms)
        if ana_covered_geoms:
            det_geoms_arr = pivots.geometry.to_numpy()
            det_tree = STRtree(det_geoms_arr)
            for ag in ana_covered_geoms:
                cands = det_tree.query(ag, predicate="intersects")
                best_iou = 0.0
                for c_idx in cands:
                    dg = det_geoms_arr[int(c_idx)]
                    inter_a = float(ag.intersection(dg).area)
                    if inter_a <= 0.0:
                        continue
                    union_a = float(ag.union(dg).area)
                    if union_a > 0.0:
                        best_iou = max(best_iou, inter_a / union_a)
                if best_iou >= recovery_iou_thr:
                    ana_recovered_count += 1

        LOGGER.info(
            "Expansão pós-ANA 2022 (IoU < %.2f vs %d pivôs ANA): %d novos pivôs / %d | "
            "Recuperação ANA 2022 (IoU >= %.2f): %d / %d (%.1f%%)",
            novo_iou_thr,
            len(pivots_ana),
            int(pivots["novo_pos_ana"].sum()),
            len(pivots),
            recovery_iou_thr,
            ana_recovered_count,
            ana_s2_covered_count,
            100.0 * ana_recovered_count / max(1, ana_s2_covered_count),
        )

    # 3. Demanda hídrica ponderada pelo NDVI APENAS em ATIVO_IRRIGANDO (0 para INATIVO_POUSIO):
    #    curva NDVI -> Kc: lâmina líquida linear de 2.5 mm/dia (ndvi=0.32) a 5.8 mm/dia (ndvi>=0.72),
    #    dividida pela eficiência do pivô central (0.85) e convertida para m³/h em 20 h/dia de bombeamento.
    ndvi_kc_min = float(audit_cfg.get("ndvi_kc_min", 0.32))
    ndvi_kc_max = float(audit_cfg.get("ndvi_kc_max", 0.72))
    net_min_mm = float(audit_cfg.get("net_depth_min_mm_day", 2.5))
    net_max_mm = float(audit_cfg.get("net_depth_max_mm_day", 5.8))
    pivot_eff = float(audit_cfg.get("pivot_efficiency", 0.85))
    pump_hours = float(audit_cfg.get("pumping_hours_per_day", 20.0))
    days_month = int(audit_cfg.get("irrigation_days_per_month", 30))

    pivots["area_ha"] = (pivots.geometry.area / 10_000.0).round(3)
    if "status_operacional" not in pivots.columns:
        pivots["status_operacional"] = "ATIVO_IRRIGANDO"
    is_active = pivots["status_operacional"].astype(str).isin(("ATIVO_IRRIGANDO", "ATIVO"))

    ndvi_arr = pd.to_numeric(pivots.get("ndvi_mean", pd.Series(ndvi_kc_min, index=pivots.index)), errors="coerce").fillna(ndvi_kc_min).to_numpy(dtype=np.float64)
    kc_frac = np.clip((ndvi_arr - ndvi_kc_min) / max(1e-6, ndvi_kc_max - ndvi_kc_min), 0.0, 1.0)
    lamina_liq = np.where(is_active, net_min_mm + kc_frac * (net_max_mm - net_min_mm), 0.0)
    lamina_bruta = np.where(is_active, lamina_liq / pivot_eff, 0.0)

    pivots["lamina_liquida_mm_dia"] = np.round(lamina_liq, 2)
    pivots["lamina_bruta_mm_dia"] = np.round(lamina_bruta, 2)
    pivots["demanda_m3_dia"] = np.where(is_active, pivots["area_ha"].to_numpy(dtype=np.float64) * 10.0 * lamina_bruta, 0.0).round(2)
    pivots["demanda_estimada_m3_h"] = (pivots["demanda_m3_dia"] / pump_hours).round(3)
    pivots["demanda_l_s"] = (pivots["demanda_estimada_m3_h"] / 3.6).round(3)
    pivots["demanda_m3_mes"] = (pivots["demanda_m3_dia"] * days_month).round(2)

    # 4. Cruzamento jurídico-hídrico: primeiro com outorgas VIGENTES ('outorgas_irrigacao'),
    #    depois checando outorgas VENCIDAS ('outorgas_irrigacao_vencidas') em <= 3000 m
    direct_buf = float(audit_cfg.get("direct_buffer_m", 500.0))
    short_buf = float(audit_cfg.get("short_adduction_buffer_m", 2000.0))
    long_buf = float(audit_cfg.get("long_adduction_buffer_m", 5000.0))
    expired_buf = float(audit_cfg.get("expired_permit_buffer_m", 3000.0))
    out_nearest_max_m = float(audit_cfg.get("outorga_nearest_max_distance_m", 3000.0))

    def _prepare_permits_df(df: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
        if df.empty:
            return df
        out_df = df.to_crs(crs_metric) if (df.crs is None or str(df.crs).upper() != crs_metric.upper()) else df.copy()
        if "flow_m3_h" in out_df.columns:
            out_df["flow_m3_h"] = pd.to_numeric(out_df["flow_m3_h"], errors="coerce").fillna(0.0)
        elif "vazao_m3_h" in out_df.columns:
            out_df["flow_m3_h"] = pd.to_numeric(out_df["vazao_m3_h"], errors="coerce").fillna(0.0)
        else:
            out_df["flow_m3_h"] = 0.0
        out_df["vazao_m3_h"] = out_df["flow_m3_h"]
        if "tipo_captacao" not in out_df.columns:
            out_df["tipo_captacao"] = "SUBTERRANEA"
        else:
            out_df["tipo_captacao"] = out_df["tipo_captacao"].astype(str).str.upper()
        return out_df.reset_index(drop=True)

    outorgas_layer = _resolve_gpkg_layer(raw_gpkg, ("outorgas_irrigacao", "outorgas"))
    outorgas = gpd.GeoDataFrame()
    if outorgas_layer is not None:
        outorgas_all = gpd.read_file(raw_gpkg, layer=outorgas_layer, engine="pyogrio")
        if outorgas_layer == "outorgas_irrigacao":
            outorgas = outorgas_all.copy()
        elif "is_irrigacao" in outorgas_all.columns:
            outorgas = outorgas_all[outorgas_all["is_irrigacao"].astype(bool)].copy()
        elif "finalidade" in outorgas_all.columns:
            outorgas = outorgas_all[outorgas_all["finalidade"].astype(str).str.upper().str.contains("IRRIG", na=False)].copy()
        elif "purpose" in outorgas_all.columns:
            outorgas = outorgas_all[outorgas_all["purpose"].astype(str).str.upper().str.contains("IRRIG", na=False)].copy()
        else:
            outorgas = outorgas_all.copy()
        if "vigente" in outorgas.columns:
            outorgas = outorgas[outorgas["vigente"].astype(bool)].copy()
        outorgas = _prepare_permits_df(outorgas)
        sub_vig_q = float(outorgas.loc[outorgas["tipo_captacao"] == "SUBTERRANEA", "flow_m3_h"].sum()) if not outorgas.empty else 0.0
        sup_vig_q = float(outorgas.loc[outorgas["tipo_captacao"] == "SUPERFICIAL", "flow_m3_h"].sum()) if not outorgas.empty else 0.0
        LOGGER.info(
            "Outorgas de irrigação VIGENTES (%s): %d pontos | Sub=%.1f + Sup=%.1f = %.1f m³/h.",
            outorgas_layer,
            len(outorgas),
            sub_vig_q,
            sup_vig_q,
            sub_vig_q + sup_vig_q,
        )
    else:
        LOGGER.warning("Camada 'outorgas_irrigacao' / 'outorgas' não encontrada em %s.", raw_gpkg)

    vencidas_layer = _resolve_gpkg_layer(raw_gpkg, ("outorgas_irrigacao_vencidas",))
    outorgas_vencidas = gpd.GeoDataFrame()
    if vencidas_layer is not None:
        outorgas_vencidas = _prepare_permits_df(gpd.read_file(raw_gpkg, layer=vencidas_layer, engine="pyogrio"))
        LOGGER.info("Outorgas de irrigação VENCIDAS (%s): %d pontos.", vencidas_layer, len(outorgas_vencidas))

    # Reavaliação de vigência para campanhas posteriores a 2025-08-01 (mantém NaT como vigente, igual ao Módulo 01)
    vigencia_cutoff_raw = audit_cfg.get("vigencia_cutoff")
    if vigencia_cutoff_raw and not outorgas.empty and "valid_until" in outorgas.columns:
        cutoff_ts = pd.to_datetime(vigencia_cutoff_raw, errors="coerce")
        if pd.notna(cutoff_ts) and cutoff_ts > pd.Timestamp("2025-08-01"):
            valid_dt = pd.to_datetime(
                outorgas["valid_until"].astype(str).str.slice(0, 10),
                format="mixed",
                dayfirst=True,
                errors="coerce",
            )
            expired_mask = valid_dt.notna() & (valid_dt < cutoff_ts)
            n_newly_expired = int(expired_mask.sum())
            if n_newly_expired > 0:
                newly_expired = outorgas.loc[expired_mask].copy()
                if "vigente" in newly_expired.columns:
                    newly_expired["vigente"] = False
                outorgas = outorgas.loc[~expired_mask].reset_index(drop=True)
                if outorgas_vencidas.empty:
                    outorgas_vencidas = newly_expired.reset_index(drop=True)
                else:
                    outorgas_vencidas = gpd.GeoDataFrame(
                        pd.concat([outorgas_vencidas, newly_expired], ignore_index=True),
                        crs=crs_metric,
                    )
            LOGGER.info(
                "Corte de vigência (%s): %d outorgas expiraram após 2025-08-01 e foram movidas para VENCIDAS (%d vigentes | %d vencidas).",
                cutoff_ts.strftime("%Y-%m-%d"),
                n_newly_expired,
                len(outorgas),
                len(outorgas_vencidas),
            )

    # Distância à outorga VIGENTE mais próxima
    if outorgas.empty or pivots.empty:
        if outorgas.empty:
            LOGGER.warning("Nenhuma outorga VIGENTE de irrigação encontrada.")
        pivots["dist_outorga_m"] = np.nan
        pivots["permit_id_prox"] = "NA"
        pivots["tipo_captacao"] = "NA"
        pivots["origem_manancial_prox"] = "NA"
        pivots["vazao_outorgada_prox_m3_h"] = np.nan
    else:
        out_cols = ["geometry"]
        for opt_c in ("permit_id", "tipo_captacao", "origem_manancial", "flow_m3_h"):
            if opt_c in outorgas.columns:
                out_cols.insert(0, opt_c)

        nearest = gpd.sjoin_nearest(
            pivots[["pivot_id", "geometry"]],
            outorgas[out_cols],
            how="left",
            distance_col="dist_outorga_m",
        ).drop_duplicates(subset=["pivot_id"])

        pivots["dist_outorga_m"] = pivots["pivot_id"].map(nearest.set_index("pivot_id")["dist_outorga_m"]).round(2)
        pivots["permit_id_prox"] = (
            pivots["pivot_id"].map(nearest.set_index("pivot_id")["permit_id"].astype(str)).fillna("NA")
            if "permit_id" in nearest.columns
            else "NA"
        )
        pivots["tipo_captacao"] = (
            pivots["pivot_id"].map(nearest.set_index("pivot_id")["tipo_captacao"].astype(str)).fillna("NA")
            if "tipo_captacao" in nearest.columns
            else "NA"
        )
        pivots["origem_manancial_prox"] = (
            pivots["pivot_id"].map(nearest.set_index("pivot_id")["origem_manancial"].astype(str)).fillna("NA")
            if "origem_manancial" in nearest.columns
            else pivots["tipo_captacao"]
        )
        pivots["vazao_outorgada_prox_m3_h"] = (
            pivots["pivot_id"].map(nearest.set_index("pivot_id")["flow_m3_h"]).astype(float).round(2)
            if "flow_m3_h" in nearest.columns
            else np.nan
        )

    # Distância à outorga VENCIDA mais próxima
    if not outorgas_vencidas.empty and not pivots.empty:
        venc_cols = ["geometry"]
        if "permit_id" in outorgas_vencidas.columns:
            venc_cols.insert(0, "permit_id")
        nearest_venc = gpd.sjoin_nearest(
            pivots[["pivot_id", "geometry"]],
            outorgas_vencidas[venc_cols],
            how="left",
            distance_col="dist_outorga_vencida_m",
        ).drop_duplicates(subset=["pivot_id"])
        pivots["dist_outorga_vencida_m"] = pivots["pivot_id"].map(
            nearest_venc.set_index("pivot_id")["dist_outorga_vencida_m"]
        ).round(2)
        pivots["permit_id_vencida_prox"] = (
            pivots["pivot_id"].map(nearest_venc.set_index("pivot_id")["permit_id"].astype(str)).fillna("NA")
            if "permit_id" in nearest_venc.columns
            else "NA"
        )
    else:
        pivots["dist_outorga_vencida_m"] = np.nan
        pivots["permit_id_vencida_prox"] = "NA"

    def _classify_5_tiers(dist_vig: float, dist_venc: float) -> str:
        if pd.notna(dist_vig):
            if dist_vig <= direct_buf:
                return "REGULAR_DIRETO"
            if dist_vig <= short_buf:
                return "POSSIVEL_ADUCAO_CURTA"
            if dist_vig <= long_buf:
                return "POSSIVEL_ADUCAO_LONGA"
        if pd.notna(dist_venc) and dist_venc <= expired_buf:
            return "OUTORGA_VENCIDA_PROXIMA"
        return "FORTE_INDICIO_SEM_OUTORGA"

    if not pivots.empty:
        pivots["status_auditoria"] = [
            _classify_5_tiers(dv, de)
            for dv, de in zip(pivots["dist_outorga_m"], pivots["dist_outorga_vencida_m"], strict=True)
        ]
    else:
        pivots["status_auditoria"] = pd.Series(dtype=str)

    # 4b. Enriquecimento Fundiário SICAR / CEFIR-BA (1:1 invariant + reclassificação REGULAR_ADUCAO_MESMO_CAR)
    external_dir = Path(paths.get("external_dir", "data/raw/external"))
    otto_union_geom = ottobacias.geometry.union_all() if not ottobacias.empty else None
    pivots, imoveis_car_auditados, sicar_stats = enrich_with_sicar(
        pivots_gdf=pivots,
        outorgas_vig_gdf=outorgas,
        outorgas_venc_gdf=outorgas_vencidas,
        otto_union=otto_union_geom,
        external_dir=external_dir,
        crs_metric=crs_metric,
    )
    is_active = pivots["status_operacional"].astype(str).isin(("ATIVO_IRRIGANDO", "ATIVO"))

    # 5. Balanço hídrico por Ottobacia Nível 6:
    #    - Conflito e ranking consideram ESTRITAMENTE pivôs ATIVO_IRRIGANDO
    #    - Vazão outorgada (VIGENTES) separada em vazao_subterranea_m3_h + vazao_superficial_m3_h
    otto_enriched = gpd.GeoDataFrame()
    agg_df = pd.DataFrame()
    if not ottobacias.empty:
        is_sem_out_ativo = is_active & (pivots["status_auditoria"] == "FORTE_INDICIO_SEM_OUTORGA")
        is_venc_ativo = is_active & (pivots["status_auditoria"] == "OUTORGA_VENCIDA_PROXIMA")

        pivots["_is_ativo"] = is_active.astype(int)
        pivots["_is_inativo"] = (~is_active).astype(int)
        pivots["_is_sem_outorga_ativo"] = is_sem_out_ativo.astype(int)
        pivots["_is_vencida_ativo"] = is_venc_ativo.astype(int)
        pivots["_area_ativa_ha"] = np.where(is_active, pivots["area_ha"], 0.0)
        pivots["_area_ativa_sem_outorga_ha"] = np.where(is_sem_out_ativo, pivots["area_ha"], 0.0)
        pivots["_demanda_sem_outorga_m3_h"] = np.where(is_sem_out_ativo, pivots["demanda_estimada_m3_h"], 0.0)

        if not pivots.empty:
            piv_agg = (
                pivots.groupby("cobacia", dropna=False)
                .agg(
                    total_pivos=("pivot_id", "count"),
                    pivos_ativos=("_is_ativo", "sum"),
                    pivos_inativos=("_is_inativo", "sum"),
                    pivos_novos_pos_ana=("novo_pos_ana", "sum"),
                    pivos_ativos_sem_outorga_5km=("_is_sem_outorga_ativo", "sum"),
                    pivos_ativos_outorga_vencida=("_is_vencida_ativo", "sum"),
                    area_total_ha=("area_ha", "sum"),
                    area_ativa_ha=("_area_ativa_ha", "sum"),
                    area_ativa_sem_outorga_ha=("_area_ativa_sem_outorga_ha", "sum"),
                    demanda_estimada_m3_h=("demanda_estimada_m3_h", "sum"),
                    demanda_sem_outorga_m3_h=("_demanda_sem_outorga_m3_h", "sum"),
                    demanda_total_l_s=("demanda_l_s", "sum"),
                    demanda_total_m3_mes=("demanda_m3_mes", "sum"),
                )
                .reset_index()
            )
            piv_agg["pivos_sem_outorga_5km"] = piv_agg["pivos_ativos_sem_outorga_5km"]
            piv_agg["area_sem_outorga_ha"] = piv_agg["area_ativa_sem_outorga_ha"]
        else:
            piv_agg = pd.DataFrame(columns=["cobacia"])

        pivots = pivots.drop(
            columns=[
                "_is_ativo",
                "_is_inativo",
                "_is_sem_outorga_ativo",
                "_is_vencida_ativo",
                "_area_ativa_ha",
                "_area_ativa_sem_outorga_ha",
                "_demanda_sem_outorga_m3_h",
            ]
        )

        # Associa cada outorga VIGENTE de irrigação à Ottobacia mais próxima (sjoin_nearest até 3 km)
        if not outorgas.empty:
            out_tmp = outorgas[["flow_m3_h", "tipo_captacao", "geometry"]].copy()
            out_tmp["_out_idx"] = np.arange(len(out_tmp))
            out_tmp["_q_sub"] = np.where(out_tmp["tipo_captacao"] == "SUBTERRANEA", out_tmp["flow_m3_h"], 0.0)
            out_tmp["_q_sup"] = np.where(out_tmp["tipo_captacao"] == "SUPERFICIAL", out_tmp["flow_m3_h"], 0.0)
            out_join = gpd.sjoin_nearest(
                out_tmp,
                ottobacias[[otto_id_col, "geometry"]],
                how="inner",
                max_distance=out_nearest_max_m,
                distance_col="_dist_otto_m",
            )
            out_join = out_join.sort_values("_dist_otto_m").drop_duplicates(subset=["_out_idx"])
            out_agg = (
                out_join.groupby(otto_id_col, dropna=False)
                .agg(
                    n_outorgas_irrigacao=("_out_idx", "count"),
                    vazao_subterranea_m3_h=("_q_sub", "sum"),
                    vazao_superficial_m3_h=("_q_sup", "sum"),
                    vazao_outorgada_m3_h=("flow_m3_h", "sum"),
                )
                .reset_index()
                .rename(columns={otto_id_col: "cobacia"})
            )
            out_agg["cobacia"] = out_agg["cobacia"].astype(str)
        else:
            out_agg = pd.DataFrame(
                columns=[
                    "cobacia",
                    "n_outorgas_irrigacao",
                    "vazao_subterranea_m3_h",
                    "vazao_superficial_m3_h",
                    "vazao_outorgada_m3_h",
                ]
            )

        otto_base = ottobacias.copy()
        otto_base["cobacia"] = otto_base[otto_id_col].astype(str)
        if "cobacia_n4" not in otto_base.columns:
            otto_base["cobacia_n4"] = otto_base["cobacia"].str[:4]
        otto_enriched = otto_base.merge(piv_agg, on="cobacia", how="left").merge(out_agg, on="cobacia", how="left")

        int_cols = [
            "total_pivos",
            "pivos_ativos",
            "pivos_inativos",
            "pivos_novos_pos_ana",
            "pivos_ativos_sem_outorga_5km",
            "pivos_sem_outorga_5km",
            "pivos_ativos_outorga_vencida",
            "n_outorgas_irrigacao",
        ]
        flt_cols = [
            "area_total_ha",
            "area_ativa_ha",
            "area_ativa_sem_outorga_ha",
            "area_sem_outorga_ha",
            "demanda_estimada_m3_h",
            "demanda_sem_outorga_m3_h",
            "demanda_total_l_s",
            "demanda_total_m3_mes",
            "vazao_subterranea_m3_h",
            "vazao_superficial_m3_h",
            "vazao_outorgada_m3_h",
        ]
        for col in int_cols:
            if col not in otto_enriched.columns:
                otto_enriched[col] = 0
            otto_enriched[col] = otto_enriched[col].fillna(0).astype(int)
        for col in flt_cols:
            if col not in otto_enriched.columns:
                otto_enriched[col] = 0.0
            otto_enriched[col] = otto_enriched[col].fillna(0.0).round(2)

        otto_enriched["pct_area_ativa_sem_outorga"] = (
            100.0 * otto_enriched["area_ativa_sem_outorga_ha"] / otto_enriched["area_ativa_ha"].replace(0.0, np.nan)
        ).fillna(0.0).round(2)
        otto_enriched["balanco_hidrico_m3_h"] = (
            otto_enriched["vazao_outorgada_m3_h"] - otto_enriched["demanda_estimada_m3_h"]
        ).round(2)
        otto_enriched["razao_demanda_outorga"] = (
            otto_enriched["demanda_estimada_m3_h"] / otto_enriched["vazao_outorgada_m3_h"].replace(0.0, np.nan)
        ).round(2)

        # Ordena estritamente por conflito ativo (demanda_sem_outorga_m3_h e area_ativa_sem_outorga_ha)
        agg_df = (
            pd.DataFrame(otto_enriched.drop(columns=["geometry"]))
            .sort_values(["demanda_sem_outorga_m3_h", "area_ativa_sem_outorga_ha"], ascending=[False, False])
            .reset_index(drop=True)
        )
        subbasin_parquet.parent.mkdir(parents=True, exist_ok=True)
        agg_df.to_parquet(subbasin_parquet, index=False)
        agg_df.to_csv(subbasin_csv, index=False)

    # 6. Exporta GeoPackage completo (correntina_pivot_audit.gpkg) + estilos QGIS .qml
    audit_gpkg.parent.mkdir(parents=True, exist_ok=True)
    if audit_gpkg.exists():
        audit_gpkg.unlink()
    pivots.to_file(audit_gpkg, layer="pivos_auditados", driver="GPKG", engine="pyogrio")
    if not otto_enriched.empty:
        otto_enriched.to_file(audit_gpkg, layer="ottobacias_balanco", driver="GPKG", engine="pyogrio", mode="a")
    if not outorgas.empty:
        outorgas.to_file(audit_gpkg, layer="outorgas_irrigacao", driver="GPKG", engine="pyogrio", mode="a")
    if not outorgas_vencidas.empty:
        outorgas_vencidas.to_file(audit_gpkg, layer="outorgas_irrigacao_vencidas", driver="GPKG", engine="pyogrio", mode="a")
    if not imoveis_car_auditados.empty:
        imoveis_car_auditados.to_file(audit_gpkg, layer="imoveis_car_auditados", driver="GPKG", engine="pyogrio", mode="a")

    qml_files = _write_qgis_qml_styles(qgis_styles_dir)

    # 7. Relatório Executivo Completo no Terminal
    kpi = Table(title=f"RELATÓRIO EXECUTIVO — AUDITORIA HÍDRICA CORRENTINA ({audit_gpkg})", show_lines=True)
    kpi.add_column("Indicador", style="cyan")
    kpi.add_column("Valor", justify="right", style="bold green")

    n_tot = len(pivots)
    n_at = int(is_active.sum()) if n_tot else 0
    n_in = n_tot - n_at
    n_new = int(pivots["novo_pos_ana"].sum()) if n_tot else 0
    n_conv = int(pivots["conversao_nativa_pos2021"].sum()) if (n_tot and "conversao_nativa_pos2021" in pivots.columns) else 0
    area_tot = float(pivots["area_ha"].sum()) if n_tot else 0.0
    area_at = float(pivots.loc[is_active, "area_ha"].sum()) if n_tot else 0.0
    dem_m3h = float(pivots["demanda_estimada_m3_h"].sum()) if n_tot else 0.0
    sub_m3h = float(otto_enriched["vazao_subterranea_m3_h"].sum()) if (not otto_enriched.empty and "vazao_subterranea_m3_h" in otto_enriched.columns) else 0.0
    sup_m3h = float(otto_enriched["vazao_superficial_m3_h"].sum()) if (not otto_enriched.empty and "vazao_superficial_m3_h" in otto_enriched.columns) else 0.0
    out_m3h = sub_m3h + sup_m3h
    avg_bruta = float(pivots.loc[is_active, "lamina_bruta_mm_dia"].mean()) if n_at else 0.0

    kpi.add_row("Total de pivôs auditados na Bacia 764 (pós-WorldCover 10m)", f"{n_tot:,}")
    kpi.add_row(f"  • ATIVO_IRRIGANDO (NDVI mean >= {ndvi_mean_thr:.2f} ou p75 >= {ndvi_p75_thr:.2f})", f"{n_at:,} ({area_at:,.1f} ha)")
    kpi.add_row("  • INATIVO_POUSIO", f"{n_in:,} ({area_tot - area_at:,.1f} ha)")
    kpi.add_row("  • Expansão Pós-ANA 2022 (novo_pos_ana, IoU < 0.10)", f"{n_new:,} ({100.0 * n_new / max(1, n_tot):.1f}%)")
    kpi.add_row("  • Conversão Nativa Pós-2021 (MapBiomas 10m Col.4 + PRODES)", f"{n_conv:,}")
    if n_tot and "prodes_confirmado" in pivots.columns:
        n_prodes = int(pivots["prodes_confirmado"].fillna(False).astype(bool).sum())
        kpi.add_row("  • PRODES Cerrado pós-2021 confirmado (>=10% área do pivô)", f"{n_prodes:,}")
    if ana_s2_covered_count > 0:
        kpi.add_row(
            f"Taxa de Recuperação sobre Base Oficial ANA 2022 (IoU >= {recovery_iou_thr:.2f})",
            f"{ana_recovered_count:,} / {ana_s2_covered_count:,} pivôs cobertos S2 ({100.0 * ana_recovered_count / ana_s2_covered_count:.1f}%)",
        )
    kpi.add_row(
        f"Demanda Hídrica NDVI-Kc (média bruta {avg_bruta:.2f} mm/dia, {pump_hours:.0f} h/dia)",
        f"{dem_m3h:,.1f} m³/h ({dem_m3h / 3.6:,.2f} L/s)",
    )
    kpi.add_row(
        "Vazão Outorgada VIGENTE Total (Subterrânea + Superficial)",
        f"{out_m3h:,.1f} m³/h (Sub: {sub_m3h:,.1f} | Sup: {sup_m3h:,.1f})",
    )
    kpi.add_row(
        "Outorgas de Irrigação na Bacia (+3 km)",
        f"{len(outorgas):,} vigentes | {len(outorgas_vencidas):,} vencidas",
    )
    kpi.add_row("Balanço Hídrico Agregado (Outorgada Vigente - Estimada)", f"{out_m3h - dem_m3h:+,.1f} m³/h")
    kpi.add_row("Pacote QGIS exportado", f"{audit_gpkg.name} + {len(qml_files)} estilos .qml em {qgis_styles_dir}")
    CONSOLE.print(kpi)

    status_tbl = Table(title="Classificação Jurídico-Hídrica (6 Níveis — Vigentes + SICAR + Vencidas)", show_lines=True)
    status_tbl.add_column("Status Auditoria", style="cyan")
    status_tbl.add_column("Pivôs", justify="right", style="bold green")
    status_tbl.add_column("Ativos", justify="right")
    status_tbl.add_column("Área Ativa (ha)", justify="right")
    status_tbl.add_column("Demanda Ativa (m³/h)", justify="right", style="magenta")

    tier_order = [
        "REGULAR_DIRETO",
        "REGULAR_ADUCAO_MESMO_CAR",
        "POSSIVEL_ADUCAO_CURTA",
        "POSSIVEL_ADUCAO_LONGA",
        "OUTORGA_VENCIDA_PROXIMA",
        "FORTE_INDICIO_SEM_OUTORGA",
    ]
    if not pivots.empty:
        for tier in tier_order:
            grp = pivots[pivots["status_auditoria"] == tier]
            if grp.empty:
                continue
            grp_is_at = grp["status_operacional"].isin(("ATIVO_IRRIGANDO", "ATIVO"))
            status_tbl.add_row(
                tier,
                f"{len(grp):,}",
                f"{int(grp_is_at.sum()):,}",
                f"{grp.loc[grp_is_at, 'area_ha'].sum():,.1f}",
                f"{grp['demanda_estimada_m3_h'].sum():,.1f}",
            )
    CONSOLE.print(status_tbl)

    if sicar_stats.get("available"):
        sicar_tbl = Table(title="=== AUDITORIA FUNDIÁRIA SICAR / CEFIR ===", show_lines=True)
        sicar_tbl.add_column("Indicador Fundiário", style="cyan")
        sicar_tbl.add_column("Valor", justify="right", style="bold green")
        sicar_tbl.add_row("Imóveis CAR com pivôs exportados (imoveis_car_auditados)", f"{sicar_stats['n_imoveis_com_pivos']:,}")
        sicar_tbl.add_row(
            "Pivôs > 5 km absolvidos por canal no mesmo CAR (REGULAR_ADUCAO_MESMO_CAR)",
            f"{sicar_stats['absolvidos_gt5km_total']:,} ({sicar_stats['absolvidos_gt5km_ativos']:,} ativos)",
        )
        sicar_tbl.add_row(
            "Pivôs 2–5 km confirmados no mesmo CAR (REGULAR_ADUCAO_MESMO_CAR)",
            f"{sicar_stats['absolvidos_2a5km_total']:,} ({sicar_stats['absolvidos_2a5km_ativos']:,} ativos)",
        )
        sicar_tbl.add_row(
            "Confirmados SEM OUTORGA na fazenda inteira (> 5 km & CAR sem outorga)",
            f"{sicar_stats['confirmados_sem_outorga_total']:,} ({sicar_stats['confirmados_sem_outorga_ativos']:,} ativos)",
        )
        sicar_tbl.add_row("Pivôs em imóveis CAR Suspensos / Cancelados (SU / CA)", f"{sicar_stats['pivos_car_suspenso']:,}")
        sicar_tbl.add_row("Pivôs sem matrícula CAR regular (SEM_CAR)", f"{sicar_stats['pivos_sem_car']:,}")
        CONSOLE.print(sicar_tbl)

        if not imoveis_car_auditados.empty:
            crit_farms = imoveis_car_auditados[imoveis_car_auditados["demanda_ativa_sem_outorga_m3_h"] > 0].head(10)
            if not crit_farms.empty:
                farm_tbl = Table(
                    title="Top 10 Matrículas CAR Críticas — Demanda Ativa Sem Outorga na Fazenda",
                    show_lines=True,
                )
                farm_tbl.add_column("cod_imovel (SICAR)", style="cyan")
                farm_tbl.add_column("Município")
                farm_tbl.add_column("Status", justify="center")
                farm_tbl.add_column("Área CAR (ha)", justify="right")
                farm_tbl.add_column("Ativos (>5km)", justify="right")
                farm_tbl.add_column("Demanda Sem Outorga (m³/h)", justify="right", style="bold red")
                farm_tbl.add_column("Vazão CAR (m³/h)", justify="right", style="green")
                for frow in crit_farms.itertuples(index=False):
                    farm_tbl.add_row(
                        str(frow.cod_imovel),
                        str(frow.municipio),
                        str(frow.ind_status),
                        f"{frow.num_area:,.1f}",
                        f"{frow.pivos_ativos} ({frow.pivos_ativos_sem_outorga})",
                        f"{frow.demanda_ativa_sem_outorga_m3_h:,.1f}",
                        f"{frow.vazao_vigente_no_car_m3_h:,.1f}",
                    )
                CONSOLE.print(farm_tbl)

    if not agg_df.empty:
        # 7a. Balanço consolidado pelas macro sub-bacias Nível 4 (cobacia_n4: 7641 a 7649)
        if "cobacia_n4" not in agg_df.columns:
            agg_df["cobacia_n4"] = agg_df["cobacia"].astype(str).str[:4]
        macro_df = (
            agg_df.groupby("cobacia_n4", dropna=False)
            .agg(
                n_subbacias_n6=("cobacia", "count"),
                total_pivos=("total_pivos", "sum"),
                pivos_ativos=("pivos_ativos", "sum"),
                pivos_novos_pos_ana=("pivos_novos_pos_ana", "sum"),
                area_ativa_sem_outorga_ha=("area_ativa_sem_outorga_ha", "sum"),
                demanda_estimada_m3_h=("demanda_estimada_m3_h", "sum"),
                vazao_subterranea_m3_h=("vazao_subterranea_m3_h", "sum"),
                vazao_superficial_m3_h=("vazao_superficial_m3_h", "sum"),
                vazao_outorgada_m3_h=("vazao_outorgada_m3_h", "sum"),
            )
            .reset_index()
            .sort_values("cobacia_n4")
        )
        macro_df["balanco_hidrico_m3_h"] = (
            macro_df["vazao_outorgada_m3_h"] - macro_df["demanda_estimada_m3_h"]
        ).round(2)

        macro_tbl = Table(
            title="Balanço Hídrico Consolidado — Macro Sub-bacias (cobacia_n4, Outorgas Vigentes)",
            show_lines=True,
        )
        macro_tbl.add_column("Cobacia N4", style="cyan")
        macro_tbl.add_column("N6", justify="right")
        macro_tbl.add_column("Pivôs (Ativos)", justify="right")
        macro_tbl.add_column("Área Ativa >5km (ha)", justify="right", style="bold red")
        macro_tbl.add_column("Demanda (m³/h)", justify="right")
        macro_tbl.add_column("Subterrânea (m³/h)", justify="right", style="green")
        macro_tbl.add_column("Superficial (m³/h)", justify="right", style="cyan")
        macro_tbl.add_column("Balanço (m³/h)", justify="right", style="magenta")

        for row in macro_df.itertuples(index=False):
            macro_tbl.add_row(
                str(row.cobacia_n4),
                str(row.n_subbacias_n6),
                f"{row.total_pivos} ({row.pivos_ativos})",
                f"{row.area_ativa_sem_outorga_ha:,.1f}",
                f"{row.demanda_estimada_m3_h:,.1f}",
                f"{row.vazao_subterranea_m3_h:,.1f}",
                f"{row.vazao_superficial_m3_h:,.1f}",
                f"{row.balanco_hidrico_m3_h:+,.1f}",
            )
        CONSOLE.print(macro_tbl)

        # 7b. Top 10 Ottobacias Nível 6 mais críticas (APENAS ATIVO_IRRIGANDO, ordenadas por demanda_sem_outorga_m3_h)
        top_tbl = Table(
            title="Top 10 Ottobacias Nível 6 Mais Críticas — Conflito Ativo Sem Outorga (> 5 km)",
            show_lines=True,
        )
        top_tbl.add_column("Cobacia N6", style="cyan")
        top_tbl.add_column("Ativos (>5km)", justify="right")
        top_tbl.add_column("Área Ativa >5km (ha)", justify="right", style="bold red")
        top_tbl.add_column("Demanda >5km (m³/h)", justify="right", style="bold yellow")
        top_tbl.add_column("Demanda Total (m³/h)", justify="right")
        top_tbl.add_column("Outorgada Vig. (m³/h)", justify="right", style="green")
        top_tbl.add_column("Balanço (m³/h)", justify="right", style="magenta")

        top_candidates = agg_df[agg_df["pivos_ativos"] > 0].head(10)
        for row in top_candidates.itertuples(index=False):
            top_tbl.add_row(
                str(row.cobacia),
                f"{row.pivos_ativos} ({row.pivos_ativos_sem_outorga_5km})",
                f"{row.area_ativa_sem_outorga_ha:,.1f}",
                f"{row.demanda_sem_outorga_m3_h:,.1f}",
                f"{row.demanda_estimada_m3_h:,.1f}",
                f"{row.vazao_outorgada_m3_h:,.1f}",
                f"{row.balanco_hidrico_m3_h:+,.1f}",
            )
        CONSOLE.print(top_tbl)

    return audit_gpkg


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Orquestrador MATOPIBA: ingest, dataset, train, infer, audit/analyze, maps ou all."
    )
    parser.add_argument(
        "--step",
        choices=("ingest", "dataset", "train", "infer", "audit", "analyze", "maps", "all"),
        default="all",
        help="Etapa a executar: ingest, dataset, train, infer, audit/analyze, maps ou all.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/project_config.yaml"),
        help="Caminho para configs/project_config.yaml.",
    )
    parser.add_argument(
        "--weights",
        type=Path,
        default=None,
        help="Caminho opcional para pesos .pt ao rodar --step infer.",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Ignora checkpoints anteriores (last.pt) e inicia treinamento do zero.",
    )
    parser.add_argument(
        "--campaign",
        type=str,
        default=None,
        help="Campanha anual opcional definida em configs/project_config.yaml (ex.: 2025, 2026).",
    )
    parser.add_argument(
        "--download-only",
        action="store_true",
        help="Com --step infer, apenas baixa as cenas STAC e monta os VRTs locais sem rodar GPU/YOLO.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = load_project_config(args.config)
    cfg = apply_campaign_overrides(cfg, args.campaign)

    if args.step in ("ingest", "all"):
        mod_ingest = importlib.import_module("src.01_ingest_vectors")
        mod_ingest.run_ingestion(config_path=args.config)
    if args.step in ("dataset", "all"):
        mod_dataset = importlib.import_module("src.02_build_dataset")
        mod_dataset.run_build_dataset(config_path=args.config)

    weights_path: Path | None = args.weights
    if args.step in ("train", "all"):
        weights_path = train_model(cfg, fresh=args.fresh)
    if args.step in ("infer", "all"):
        infer_basin(cfg, weights_path=weights_path, download_only=args.download_only)
    if args.step in ("audit", "analyze", "all"):
        audit_water_permits(cfg)
    if args.step in ("maps", "all"):
        qgis_prefix = "/home/maryna/anaconda3/envs/qgis_ltr"
        qgis_python = Path(qgis_prefix) / "bin" / "python"
        clean_env = os.environ.copy()
        for drop_k in ("PYTHONHOME", "CONDA_PREFIX", "GDAL_DRIVER_PATH"):
            clean_env.pop(drop_k, None)
        clean_env["PYTHONPATH"] = f"{qgis_prefix}/share/qgis/python:{qgis_prefix}/share/qgis/python/plugins"
        clean_env["LD_LIBRARY_PATH"] = f"{qgis_prefix}/lib"
        clean_env["PROJ_LIB"] = f"{qgis_prefix}/share/proj"
        clean_env["PROJ_DATA"] = f"{qgis_prefix}/share/proj"
        clean_env["GDAL_DATA"] = f"{qgis_prefix}/share/gdal"
        clean_env["QT_QPA_PLATFORM"] = "offscreen"
        cmd = [str(qgis_python), "src/06_generate_maps.py", "--config", str(args.config)]
        LOGGER.info("Executando PyQGIS headless (%s)...", " ".join(cmd))
        subprocess.run(cmd, env=clean_env, check=True)


if __name__ == "__main__":
    main()
