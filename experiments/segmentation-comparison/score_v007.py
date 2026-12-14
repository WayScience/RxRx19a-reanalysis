"""
Score the cp-anywhere 0.0.8 retry, and check it against what Jenna cared about.

Jenna's notes in PR 18 give two goals:

* Nuclei should not include the perinuclear channel bleedthrough in the DNA
  channel. Proxy: the share of each nucleus that is dim compared with the
  nucleus's own bright core ("dim share"). Lower is better.
* Cells should cover the F-actin of each cell, "especially for more isolated
  cells". Proxy: for cells that touch no other cell, the share of the nearby
  F-actin signal (within 8 px) that lies inside the cell ("actin coverage").
  Higher is better.

Both are proxies, not ground truth. They need no labels.

Run with the 0.0.8 environment::

    <venv>/bin/python score_v007.py --source-root <images> --work-dir <work>
"""

import argparse
import json
from pathlib import Path

import numpy as np
import tifffile
from common import (
    count_objects,
    foreground_dice,
    load_channels,
    median_area,
    read_sites,
)
from cp_anywhere.segmentation_metrics import instance_f1
from scipy import ndimage as ndi

CP_REAL = {
    "cp_original": ("runs", "original"),
    "cp_jenna": ("runs", "jenna"),
    "cp_v7_seeded_fit": ("runs", "v7_seeded_fit"),
    "cp_original_otsu": ("runs", "original_otsu"),
}
REFERENCE = "cp_jenna"
NEAR_PX = 8
CORE_PERCENTILE = 90
DIM_FRACTION = 0.5


def load_labels(work: Path, method: str, row: dict[str, str]) -> dict[str, np.ndarray]:
    """Nuclei and cells labels of one site for one method."""
    if method in CP_REAL:
        _, run = CP_REAL[method]
        folder = (
            work
            / "runs"
            / run
            / f"{row['experiment']}-Plate{row['plate']}-0000"
            / "output"
        )
        stem = f"{row['well']}_s{row['site']}_w1"
        return {
            key: tifffile.imread(folder / f"{stem}_Mask{name}.tiff").astype(np.int32)
            for key, name in (("nuclei", "Nuclei"), ("cells", "Cells"))
        }
    with np.load(work / "cpanywhere" / method / f"{row['site_id']}.npz") as data:
        return {key: data[key].astype(np.int32) for key in ("nuclei", "cells")}


def otsu(values: np.ndarray, bins: int = 256) -> float:
    """Otsu threshold of values in [0, 1]."""
    hist, edges = np.histogram(values, bins=bins, range=(0.0, 1.0))
    centers = (edges[:-1] + edges[1:]) / 2
    weight = hist.cumsum()
    total = weight[-1]
    mean = (hist * centers).cumsum()
    w0, w1 = weight, total - weight
    with np.errstate(divide="ignore", invalid="ignore"):
        m0 = mean / w0
        m1 = (mean[-1] - mean) / w1
        between = w0 * w1 * (m0 - m1) ** 2
    return float(centers[np.nanargmax(between)])


def _dim(values: np.ndarray) -> float:
    core = np.percentile(values, CORE_PERCENTILE)
    return float((values < DIM_FRACTION * core).mean())


def dim_share(nuclei: np.ndarray, dna: np.ndarray) -> float:
    """Mean share of each nucleus below half of its own bright core."""
    ids = np.unique(nuclei[nuclei > 0])
    if ids.size == 0:
        return float("nan")
    shares = ndi.labeled_comprehension(dna, nuclei, ids, _dim, float, np.nan)
    return float(np.mean(shares))


def actin_coverage(cells: np.ndarray, actin: np.ndarray) -> tuple[float, int]:
    """Coverage of nearby F-actin inside isolated cells, and how many cells."""
    foreground = actin > otsu(actin.ravel())
    ids = np.unique(cells[cells > 0])
    touching = set()
    for axis in (0, 1):
        a = np.moveaxis(cells, axis, 0)
        left, right = a[:-1].ravel(), a[1:].ravel()
        pair = (left > 0) & (right > 0) & (left != right)
        touching.update(left[pair].tolist())
        touching.update(right[pair].tolist())
    ratios = []
    for cell_id in ids:
        if cell_id in touching:
            continue
        mask = cells == cell_id
        near = ndi.binary_dilation(mask, iterations=NEAR_PX) & ((cells == 0) | mask)
        nearby = (foreground & near).sum()
        if nearby:
            ratios.append((foreground & mask).sum() / nearby)
    return (float(np.mean(ratios)) if ratios else float("nan")), len(ratios)


def main() -> None:
    """Score every method against the real CellProfiler run of Jenna's file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument(
        "--sites", type=Path, default=Path(__file__).parent / "sites.csv"
    )
    parser.add_argument("--methods", nargs="*", required=True)
    args = parser.parse_args()

    sites = read_sites(args.sites)
    summary = json.loads((args.work_dir / "cpanywhere_summary.json").read_text())
    tuning = set(summary["autoseg"]["tuning_ids"])
    images = {r["site_id"]: load_channels(args.source_root, r) for r in sites}
    refs = {r["site_id"]: load_labels(args.work_dir, REFERENCE, r) for r in sites}
    result: dict = {"methods": {}}
    for method in args.methods:
        rows = []
        for row in sites:
            site = row["site_id"]
            labels = load_labels(args.work_dir, method, row)
            ref = refs[site]
            dna = images[site]["DNA"].astype(np.float32) / 255.0
            actin = images[site]["Actin"].astype(np.float32) / 255.0
            coverage, n_isolated = actin_coverage(labels["cells"], actin)
            rows.append(
                {
                    "site_id": site,
                    "split": "tuning" if site in tuning else "held-out",
                    "condition": row["disease_condition"],
                    "nuclei": count_objects(labels["nuclei"]),
                    "nuclei_ref": count_objects(ref["nuclei"]),
                    "cells": count_objects(labels["cells"]),
                    "cells_ref": count_objects(ref["cells"]),
                    "nuclei_f1": instance_f1(labels["nuclei"], ref["nuclei"]),
                    "cells_f1": instance_f1(labels["cells"], ref["cells"]),
                    "nuclei_dice": foreground_dice(ref["nuclei"], labels["nuclei"]),
                    "cells_dice": foreground_dice(ref["cells"], labels["cells"]),
                    "nuclei_median_area": median_area(labels["nuclei"]),
                    "cells_median_area": median_area(labels["cells"]),
                    "dim_share": dim_share(labels["nuclei"], dna),
                    "actin_coverage": coverage,
                    "isolated_cells": n_isolated,
                }
            )
        result["methods"][method] = rows
        print(method, "scored", flush=True)
    (args.work_dir / "score_v007.json").write_text(json.dumps(result, indent=1) + "\n")


if __name__ == "__main__":
    main()
