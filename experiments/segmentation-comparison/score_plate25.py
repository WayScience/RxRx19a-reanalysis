"""
Score the Plate 25 test against the independent Cellpose counts.

ReRx's own segmentation check saved a Cellpose nuclei count for each of 24
Plate 25 sites (``plate25_cellpose_counts.csv``). The per-well sums match the
numbers in ``plan.md``. Two wells, AA08 and E08, are dim. Otsu over-segmented
them. The headline number is the mean absolute percent error of the nuclei
count against Cellpose, over all sites, over the dim wells, and over the
normal wells.

Run with the 0.0.8 environment::

    <venv>/bin/python score_plate25.py --source-root <images> --work-dir <work> \
        --methods cp_original cp_jenna p25_transfer_blind
"""

import argparse
import json
from pathlib import Path

import numpy as np
import tifffile
from common import HERE, count_objects, load_channels, read_cellpose_counts, read_sites
from cp_anywhere.segmentation_metrics import instance_f1
from score_v007 import dim_share, load_labels

DIM_WELLS = {"AA08", "E08"}
REFERENCE = "cp_jenna"
REAL = {
    "cp_original": "original",
    "cp_original_otsu": "original_otsu",
    "cp_jenna": "jenna",
    "cp_v7_seeded_fit": "v7_seeded_fit",
}
COUNTS_CSV = HERE / "plate25_cellpose_counts.csv"


def labels_of(work: Path, method: str, row: dict[str, str]) -> np.ndarray:
    """Nuclei labels of one site for one method."""
    if method in REAL:
        folder = (
            work
            / "runs"
            / REAL[method]
            / f"{row['experiment']}-Plate{row['plate']}-0000"
            / "output"
        )
        stem = f"{row['well']}_s{row['site']}_w1"
        return tifffile.imread(folder / f"{stem}_MaskNuclei.tiff").astype(np.int32)
    return load_labels(work, method, row)["nuclei"]


def score_methods(
    source_root: Path,
    work_dir: Path,
    methods: list[str],
    sites_csv: Path = HERE / "sites_plate25.csv",
    counts_csv: Path = COUNTS_CSV,
) -> dict[str, list[dict]]:
    """Per-site scores of each method on the Plate 25 sites."""
    rows = read_sites(sites_csv)
    cellpose = read_cellpose_counts(counts_csv)
    dna = {
        r["site_id"]: load_channels(source_root, r)["DNA"].astype(np.float32) / 255
        for r in rows
    }
    reference = {r["site_id"]: labels_of(work_dir, REFERENCE, r) for r in rows}
    out: dict[str, list[dict]] = {}
    for method in methods:
        per_site = []
        for r in rows:
            labels = labels_of(work_dir, method, r)
            n_ref = cellpose[(r["well"], int(r["site"]))]
            n = count_objects(labels)
            areas = np.unique(labels[labels > 0], return_counts=True)[1]
            per_site.append(
                {
                    "site_id": r["site_id"],
                    "well": r["well"],
                    "site": int(r["site"]),
                    "dim": r["well"] in DIM_WELLS,
                    "nuclei": n,
                    "cellpose": n_ref,
                    "signed_pct": (n - n_ref) / n_ref * 100,
                    "f1_vs_jenna": instance_f1(labels, reference[r["site_id"]]),
                    "dim_share": dim_share(labels, dna[r["site_id"]]),
                    "median_area": float(np.median(areas)) if areas.size else 0.0,
                }
            )
        out[method] = per_site
    return out


def summarize(per_site: list[dict]) -> dict[str, dict[str, float]]:
    """Error, count, agreement and fringe proxy for all, dim and normal sites."""
    summary = {}
    for name, keep in (
        ("all", lambda r: True),
        ("dim", lambda r: r["dim"]),
        ("normal", lambda r: not r["dim"]),
    ):
        rows = [r for r in per_site if keep(r)]
        summary[name] = {
            "n_sites": len(rows),
            "mae_pct": float(np.mean([abs(r["signed_pct"]) for r in rows])),
            "signed_pct": float(np.mean([r["signed_pct"] for r in rows])),
            "mean_nuclei": float(np.mean([r["nuclei"] for r in rows])),
            "mean_cellpose": float(np.mean([r["cellpose"] for r in rows])),
            "f1_vs_jenna": float(np.mean([r["f1_vs_jenna"] for r in rows])),
            "dim_share": float(np.mean([r["dim_share"] for r in rows])),
        }
    return summary


def main() -> None:
    """Write ``score_plate25.json`` and print one line per method."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--methods", nargs="+", required=True)
    args = parser.parse_args()
    scores = score_methods(args.source_root, args.work_dir, args.methods)
    for method, per_site in scores.items():
        s = summarize(per_site)
        print(
            f"{method:28s} all {s['all']['mae_pct']:6.1f}%  "
            f"dim {s['dim']['mae_pct']:6.1f}%  normal {s['normal']['mae_pct']:5.1f}%"
        )
    (args.work_dir / "score_plate25.json").write_text(
        json.dumps(scores, indent=1) + "\n"
    )


if __name__ == "__main__":
    main()
