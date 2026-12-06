"""Deterministic Sentinel-2 L2A True Color RGB (B04, B03, B02) & NDVI radiometry utilities.

Shared between dataset chip generation (``02_build_dataset.py``) and
basin-wide sliding-window inference (``04_infer_basin.py`` / ``pipeline_pivos.py``)
to guarantee zero radiometric train/inference skew.

True Color RGB convention for YOLOv11 (COCO/ImageNet prior alignment):
    - Channel 0 (R): B04 (Red, 10 m)
    - Channel 1 (G): B03 (Green, 10 m)
    - Channel 2 (B): B02 (Blue, 10 m)
    - Copernicus True Color L2A stretch: clip [100, 2500] -> [0, 1] -> val**(1/1.8) -> uint8 [0, 255]
    - B08 (NIR, 10 m) is kept on disk strictly for physical post-inference NDVI.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
import xarray as xr


@dataclass(frozen=True, slots=True)
class BoaOffsetReport:
    """Diagnostic summary of Sentinel-2 L2A PB >= 04.00 (+1000) BOA_ADD_OFFSET detection."""

    offset_dn: float
    b02_p01: float
    b02_p50: float
    method: str
    source_path: str


def detect_s2_boa_offset(
    raster_or_dir: str | Path,
    b02_band_index: int = 3,
    p01_threshold: float = 650.0,
    stac_properties: Mapping[str, Any] | None = None,
) -> BoaOffsetReport:
    """Return fixed ``offset_dn = 0.0`` for AWS Earth Search ``sentinel-2-l2a`` COGs.

    AWS Earth Search ``sentinel-2-l2a`` already compensates ESA PB >= 04.00 ``BOA_ADD_OFFSET``
    at source for both 2022 and 2025 scenes. Subtracting 1000 destroys dark pixels and
    artificially inflates NDVI.
    """
    return BoaOffsetReport(
        offset_dn=0.0,
        b02_p01=float("nan"),
        b02_p50=float("nan"),
        method="aws_earth_search_fixed_zero",
        source_path=str(raster_or_dir),
    )


def resolve_radiometric_parity(
    infer_source: str | Path,
    train_source: str | Path | None = None,
    p01_threshold: float = 650.0,
) -> tuple[float, float, dict[str, Any]]:
    """Return ``(0.0, 0.0, diagnostics)`` guaranteeing exact 1:1 train/infer radiometry on AWS Earth Search."""
    diag: dict[str, Any] = {
        "infer_b02_p01": float("nan"),
        "infer_b02_p50": float("nan"),
        "infer_offset_dn": 0.0,
        "train_b02_p01": float("nan"),
        "train_b02_p50": float("nan"),
        "train_offset_dn": 0.0,
        "applied_rgb_offset_dn": 0.0,
        "applied_ndvi_offset_dn": 0.0,
    }
    return 0.0, 0.0, diag


@dataclass(frozen=True, slots=True)
class TrueColorConfig:
    """Copernicus True Color L2A scaling parameters for natural RGB [B04, B03, B02]."""

    clip_range: tuple[float, float] = (100.0, 2500.0)
    gamma: float = 1.8
    nodata_value: float = 0.0

    @classmethod
    def from_config(cls, project_cfg: Mapping[str, Any]) -> TrueColorConfig:
        """Instantiate ``TrueColorConfig`` from the loaded project YAML dict."""
        rad = project_cfg.get("radiometry", {})
        clip_r = tuple(float(v) for v in rad.get("rgb_clip_range", (100.0, 2500.0)))
        if len(clip_r) != 2:
            raise ValueError("radiometry.rgb_clip_range must contain exactly [vmin, vmax].")
        return cls(
            clip_range=(clip_r[0], clip_r[1]),
            gamma=float(rad.get("gamma", 1.8)),
            nodata_value=float(rad.get("nodata_value", 0.0)),
        )


@dataclass(frozen=True, slots=True)
class FalseColorConfig:
    """Fixed surface-reflectance scaling parameters for False-Color RGB export."""

    b08_range: tuple[float, float] = (0.0, 4000.0)
    b04_range: tuple[float, float] = (0.0, 3000.0)
    b03_range: tuple[float, float] = (0.0, 3000.0)
    gamma: float = 1.0
    nodata_value: float = 0.0

    @classmethod
    def from_config(cls, project_cfg: Mapping[str, Any]) -> FalseColorConfig:
        """Instantiate ``FalseColorConfig`` from the loaded project YAML dict."""
        rad = project_cfg.get("radiometry", {})
        b08_r = tuple(float(v) for v in rad.get("b08_range", (0.0, 4000.0)))
        b04_r = tuple(float(v) for v in rad.get("b04_range", (0.0, 3000.0)))
        b03_r = tuple(float(v) for v in rad.get("b03_range", (0.0, 3000.0)))
        if len(b08_r) != 2 or len(b04_r) != 2 or len(b03_r) != 2:
            raise ValueError("Radiometry band ranges must each contain exactly [vmin, vmax].")
        return cls(
            b08_range=(b08_r[0], b08_r[1]),
            b04_range=(b04_r[0], b04_r[1]),
            b03_range=(b03_r[0], b03_r[1]),
            gamma=float(rad.get("gamma", 1.0)),
            nodata_value=float(rad.get("nodata_value", 0.0)),
        )


def normalize_band_to_uint8(
    band: np.ndarray,
    vmin: float,
    vmax: float,
    gamma: float = 1.0,
    nodata_value: float | None = 0.0,
) -> np.ndarray:
    """Deterministically clip and scale a reflectance band to ``uint8 [0, 255]``.

    Parameters
    ----------
    band:
        2D array of Sentinel-2 L2A surface reflectance DN values (typically 0..10000).
    vmin, vmax:
        Fixed lower and upper clip bounds in L2A DN units.
    gamma:
        Optional power-law gamma (> 0). ``1.0`` applies linear scaling.
    nodata_value:
        Value representing nodata pixels in ``band`` (mapped strictly to ``0``).

    Returns
    -------
    np.ndarray
        2D ``uint8`` array of identical shape.
    """
    if vmax <= vmin:
        raise ValueError(f"vmax ({vmax}) must be strictly greater than vmin ({vmin}).")
    if gamma <= 0.0:
        raise ValueError(f"gamma must be positive, got {gamma}.")

    arr = np.asarray(band, dtype=np.float32)
    invalid_mask = ~np.isfinite(arr)
    if nodata_value is not None:
        invalid_mask |= arr == np.float32(nodata_value)

    scaled = np.clip((arr - np.float32(vmin)) / np.float32(vmax - vmin), 0.0, 1.0)
    if gamma != 1.0:
        scaled = np.power(scaled, np.float32(1.0 / gamma))

    out = np.rint(scaled * 255.0).astype(np.uint8)
    out[invalid_mask] = 0
    return out


def build_true_color_rgb(
    b04: np.ndarray,
    b03: np.ndarray,
    b02: np.ndarray,
    config: TrueColorConfig,
) -> np.ndarray:
    """Construct a Copernicus True Color ``(H, W, 3)`` uint8 RGB image ``[B04, B03, B02]``.

    Applies deterministic clip ``[100, 2500]`` -> linear ``[0.0, 1.0]`` ->
    gamma ``val ** (1.0 / 1.8)`` -> ``uint8 [0, 255]`` while zeroing raw NoData pixels.
    """
    if not (b04.shape == b03.shape == b02.shape):
        raise ValueError(
            f"Band shapes must match: B04={b04.shape}, B03={b03.shape}, B02={b02.shape}."
        )

    r_f = np.asarray(b04, dtype=np.float32)
    g_f = np.asarray(b03, dtype=np.float32)
    b_f = np.asarray(b02, dtype=np.float32)

    nodata = np.float32(config.nodata_value)
    invalid = (
        ~np.isfinite(r_f)
        | ~np.isfinite(g_f)
        | ~np.isfinite(b_f)
        | ((r_f == nodata) & (g_f == nodata) & (b_f == nodata))
    )

    vmin, vmax = config.clip_range
    r_ch = normalize_band_to_uint8(r_f, vmin, vmax, config.gamma, nodata_value=None)
    g_ch = normalize_band_to_uint8(g_f, vmin, vmax, config.gamma, nodata_value=None)
    b_ch = normalize_band_to_uint8(b_f, vmin, vmax, config.gamma, nodata_value=None)

    rgb = np.stack([r_ch, g_ch, b_ch], axis=-1)
    rgb[invalid] = 0
    return rgb


def build_true_color_from_stack(
    stack_chw: np.ndarray,
    config: TrueColorConfig,
    dn_offset: float = 0.0,
    boa_offset_dn: float = 0.0,
) -> np.ndarray:
    """Convert a rasterio-ordered ``(3+, H, W)`` stack whose first 3 channels are ``[B04, B03, B02]``
    to a Copernicus True Color ``(H, W, 3)`` ``uint8`` RGB image.

    Parameters
    ----------
    dn_offset:
        Signed additive DN adjustment (legacy convention, e.g. ``-1000.0``).
    boa_offset_dn:
        Positive BOA offset to subtract from valid pixels before the ``[100, 2500]`` stretch
        (e.g. ``1000.0`` -> ``np.clip(dn - 1000.0, 0.0, None)``). Takes precedence when non-zero.
    """
    if stack_chw.ndim != 3 or stack_chw.shape[0] < 3:
        raise ValueError(
            f"Expected (3+, H, W) reflectance stack starting with [B04, B03, B02], got shape {stack_chw.shape}."
        )
    rgb_stack = stack_chw[:3]
    signed_shift = -float(boa_offset_dn) if boa_offset_dn != 0.0 else float(dn_offset)
    if signed_shift != 0.0:
        rgb_stack = harmonize_s2_dn(rgb_stack, dn_offset=signed_shift, nodata_value=config.nodata_value)
    return build_true_color_rgb(rgb_stack[0], rgb_stack[1], rgb_stack[2], config)


def build_false_color_rgb(
    b08: np.ndarray,
    b04: np.ndarray,
    b03: np.ndarray,
    config: FalseColorConfig,
) -> np.ndarray:
    """Construct a 3-channel ``(H, W, 3)`` uint8 False-Color NIR image.

    Pixels where any of the three input bands is NaN or equals ``config.nodata_value``
    are zeroed consistently across all channels so nodata footprints remain clean.
    """
    if not (b08.shape == b04.shape == b03.shape):
        raise ValueError(
            f"Band shapes must match: B08={b08.shape}, B04={b04.shape}, B03={b03.shape}."
        )

    b08_f = np.asarray(b08, dtype=np.float32)
    b04_f = np.asarray(b04, dtype=np.float32)
    b03_f = np.asarray(b03, dtype=np.float32)

    nodata = np.float32(config.nodata_value)
    invalid = (
        ~np.isfinite(b08_f)
        | ~np.isfinite(b04_f)
        | ~np.isfinite(b03_f)
        | ((b08_f == nodata) & (b04_f == nodata) & (b03_f == nodata))
    )

    r_ch = normalize_band_to_uint8(
        b08_f, config.b08_range[0], config.b08_range[1], config.gamma, nodata_value=None
    )
    g_ch = normalize_band_to_uint8(
        b04_f, config.b04_range[0], config.b04_range[1], config.gamma, nodata_value=None
    )
    b_ch = normalize_band_to_uint8(
        b03_f, config.b03_range[0], config.b03_range[1], config.gamma, nodata_value=None
    )

    rgb = np.stack([r_ch, g_ch, b_ch], axis=-1)
    rgb[invalid] = 0
    return rgb


def harmonize_s2_dn(
    arr: np.ndarray,
    dn_offset: float = 0.0,
    nodata_value: float = 0.0,
) -> np.ndarray:
    """Apply Sentinel-2 Processing Baseline >= 4.0 BOA_ADD_OFFSET correction in DN units.

    For PB >= 4.0 scenes carrying an uncompensated +1000 DN bias (``dn_offset = -1000.0``),
    valid pixels (!= nodata_value) are shifted via ``np.clip(dn + dn_offset, 0.0, None)``
    while raw nodata pixels remain strictly ``0.0``.
    """
    out = np.asarray(arr, dtype=np.float32)
    if dn_offset == 0.0:
        return out
    valid = np.isfinite(out) & (out != np.float32(nodata_value))
    shifted = np.zeros_like(out, dtype=np.float32)
    shifted[valid] = np.clip(out[valid] + np.float32(dn_offset), 0.0, None)
    return shifted


def build_false_color_from_stack(
    stack_chw: np.ndarray,
    config: FalseColorConfig,
    dn_offset: float = 0.0,
) -> np.ndarray:
    """Convert a rasterio-ordered ``(3, H, W)`` reflectance array ``[B08, B04, B03]``
    to a ``(H, W, 3)`` ``uint8`` False-Color NIR image."""
    if stack_chw.ndim != 3 or stack_chw.shape[0] != 3:
        raise ValueError(
            f"Expected (3, H, W) reflectance stack [B08, B04, B03], got shape {stack_chw.shape}."
        )
    if dn_offset != 0.0:
        stack_chw = harmonize_s2_dn(stack_chw, dn_offset=dn_offset, nodata_value=config.nodata_value)
    return build_false_color_rgb(stack_chw[0], stack_chw[1], stack_chw[2], config)


def compute_ndvi(
    b08: np.ndarray,
    b04: np.ndarray,
    nodata_value: float | None = 0.0,
    boa_offset_dn: float = 0.0,
) -> np.ndarray:
    """Compute float32 physical NDVI ``(b08 - b04) / (b08 + b04 + 1e-6)`` without -1000 offset subtraction."""
    nir_raw = np.asarray(b08, dtype=np.float32)
    red_raw = np.asarray(b04, dtype=np.float32)

    invalid = ~np.isfinite(nir_raw) | ~np.isfinite(red_raw)
    if nodata_value is not None:
        nd = np.float32(nodata_value)
        invalid |= (nir_raw <= nd) | (red_raw <= nd)

    denom = nir_raw + red_raw
    invalid |= denom <= 0.0

    ndvi = np.full(nir_raw.shape, np.nan, dtype=np.float32)
    valid = ~invalid
    ndvi[valid] = np.clip((nir_raw[valid] - red_raw[valid]) / (denom[valid] + np.float32(1e-6)), -1.0, 1.0)
    return ndvi


def compute_ndvi_boa(
    b08: np.ndarray,
    b04: np.ndarray,
    boa_offset_dn: float = 0.0,
    nodata_value: float = 0.0,
) -> np.ndarray:
    """Explicit alias for physical BOA-reflectance NDVI ``(rho_nir - rho_red) / (rho_nir + rho_red + 1e-6)``."""
    return compute_ndvi(b08, b04, nodata_value=nodata_value, boa_offset_dn=boa_offset_dn)


def apply_scl_cloud_mask(
    dataset: xr.Dataset,
    scl_band: str = "SCL",
    masked_classes: Sequence[int] = (0, 1, 3, 8, 9, 10),
    spectral_bands: Sequence[str] = ("B08", "B04", "B03"),
) -> xr.Dataset:
    """Mask Sentinel-2 cloud, cloud-shadow, cirrus, and defective pixels using SCL.

    Parameters
    ----------
    dataset:
        xarray Dataset loaded via ``odc.stac.load`` containing spectral bands and ``SCL``.
    scl_band:
        Name of the Scene Classification Layer variable in ``dataset``.
    masked_classes:
        SCL integer class codes to convert to ``NaN`` prior to temporal compositing.
    spectral_bands:
        Spectral band variables to mask and return.
    """
    present_bands = [b for b in spectral_bands if b in dataset.data_vars]
    if not present_bands:
        raise ValueError(f"None of {spectral_bands} found in dataset: {list(dataset.data_vars)}")

    spectral = dataset[present_bands].astype("float32")
    # Convert raw 0 reflectance (fill values) to NaN before compositing
    spectral = spectral.where(spectral > 0)

    if scl_band in dataset.data_vars and masked_classes:
        scl = dataset[scl_band]
        clear_mask = ~scl.isin(list(masked_classes))
        spectral = spectral.where(clear_mask)

    return spectral


def compute_valid_pixel_ratio(rgb_uint8: np.ndarray) -> float:
    """Return fraction of pixels in ``(H, W, 3)`` RGB image that are non-zero (valid)."""
    if rgb_uint8.size == 0:
        return 0.0
    valid = np.any(rgb_uint8 > 0, axis=-1)
    return float(np.mean(valid))
