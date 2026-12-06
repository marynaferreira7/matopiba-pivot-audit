"""Module 05 — Standalone entrypoint for water-permit conflict audit & Ottobacia ranking (``pixi run analyze``)."""

from __future__ import annotations

import argparse
from pathlib import Path

from src.pipeline_pivos import audit_water_permits, enrich_with_sicar, load_project_config

__all__ = ["audit_water_permits", "enrich_with_sicar", "load_project_config", "main"]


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
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = load_project_config(args.config)
    audit_water_permits(cfg)


if __name__ == "__main__":
    main()
