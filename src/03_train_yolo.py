"""Module 03 — Standalone entrypoint for YOLOv11l-seg training (``pixi run train``)."""

from __future__ import annotations

import argparse
from pathlib import Path

from src.pipeline_pivos import load_project_config, train_model


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Train YOLOv11l-seg on dry-season Sentinel-2 False-Color NIR pivot chips."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/project_config.yaml"),
        help="Path to configs/project_config.yaml",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Ignore any interrupted last.pt checkpoint and start training from scratch.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = load_project_config(args.config)
    train_model(cfg, fresh=args.fresh)


if __name__ == "__main__":
    main()
