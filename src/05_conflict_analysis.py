"""Module 05 — Standalone entrypoint for water-permit conflict audit & Ottobacia ranking (``pixi run analyze``)."""

from __future__ import annotations

import argparse
from pathlib import Path

from src.pipeline_pivos import apply_campaign_overrides, audit_water_permits, enrich_with_sicar, load_project_config

__all__ = ["apply_campaign_overrides", "audit_water_permits", "enrich_with_sicar", "load_project_config", "main"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Cross-reference detected center pivots against CNARH/INEMA-BA water permits."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/project_config.yaml"),
        help="Path to configs/project_config.yaml",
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
    audit_water_permits(cfg)


if __name__ == "__main__":
    main()
