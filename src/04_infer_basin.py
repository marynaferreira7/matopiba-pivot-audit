"""Module 04 — Standalone entrypoint for basin-wide True Color RGB inference + physical NDVI (``pixi run infer``)."""

from __future__ import annotations

import argparse
from pathlib import Path

from src.pipeline_pivos import apply_campaign_overrides, infer_basin, load_project_config


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run sliding-window YOLOv11l-seg True Color RGB inference and physical NDVI classification."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/project_config.yaml"),
        help="Path to configs/project_config.yaml",
    )
    parser.add_argument(
        "--weights",
        type=Path,
        default=None,
        help="Optional path to trained YOLOv11 .pt weights.",
    )
    parser.add_argument(
        "--campaign",
        type=str,
        default=None,
        help="Optional annual campaign key from configs/project_config.yaml (e.g., 2025, 2026).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = load_project_config(args.config)
    cfg = apply_campaign_overrides(cfg, args.campaign)
    infer_basin(cfg, weights_path=args.weights)


if __name__ == "__main__":
    main()
