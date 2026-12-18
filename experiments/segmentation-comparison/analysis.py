"""Load every segmentation variant and score it against the reference.

The reference is real CellProfiler 4.2.8 running Jenna's pipeline.
"""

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
from score_v007 import dim_share

REFERENCE = "cp_jenna"
CP_REAL = {
    "cp_original": "original",
    "cp_jenna": "jenna",
    "cp_v7_seeded_fit": "v7_seeded_fit",
}


def load_labels(work: Path, method: str, row: dict[str, str]) -> dict[str, np.ndarray]:
    """Nuclei, cells and cytoplasm labels of one site for one method."""
    if method in CP_REAL:
        folder = (
            work
            / "runs"
            / CP_REAL[method]
            / f"{row['experiment']}-Plate{row['plate']}-0000"
            / "output"
        )
        stem = f"{row['well']}_s{row['site']}_w1"
        return {
            key: tifffile.imread(folder / f"{stem}_Mask{name}.tiff")
            for key, name in (
                ("nuclei", "Nuclei"),
                ("cells", "Cells"),
                ("cytoplasm", "Cytoplasm"),
            )
        }
    with np.load(work / "cpanywhere" / method / f"{row['site_id']}.npz") as data:
        return {key: data[key] for key in ("nuclei", "cells", "cytoplasm")}


def score_all(
    work: Path, sites_csv: Path, methods: list[str], source_root: Path | None = None
) -> dict:
    """Per-site counts and F1 for every method; ``split`` marks tuning plates."""
    sites = read_sites(sites_csv)
    summary = json.loads((work / "cpanywhere_summary.json").read_text())
    tuning = set(summary["autoseg"]["tuning_ids"])
    out: dict = {"sites": [], "methods": {}}
    refs = {r["site_id"]: load_labels(work, REFERENCE, r) for r in sites}
    dna = (
        {
            r["site_id"]: load_channels(source_root, r)["DNA"].astype(np.float32) / 255
            for r in sites
        }
        if source_root
        else {}
    )
    for row in sites:
        out["sites"].append(
            {
                "site_id": row["site_id"],
                "plate": f"{row['experiment']}_P{row['plate']}",
                "condition": row["disease_condition"],
                "split": "tuning" if row["site_id"] in tuning else "held-out",
            }
        )
    for method in methods:
        rows = []
        for row in sites:
            labels = load_labels(work, method, row)
            ref = refs[row["site_id"]]
            entry = {"site_id": row["site_id"]}
            for key in ("nuclei", "cells"):
                entry[f"{key}_count"] = count_objects(labels[key])
                entry[f"{key}_ref_count"] = count_objects(ref[key])
                entry[f"{key}_f1"] = instance_f1(labels[key], ref[key])
                entry[f"{key}_dice"] = foreground_dice(ref[key], labels[key])
                entry[f"{key}_median_area"] = median_area(labels[key])
                entry[f"{key}_ref_median_area"] = median_area(ref[key])
            if dna:
                entry["nuclei_dim_share"] = dim_share(
                    labels["nuclei"], dna[row["site_id"]]
                )
            rows.append(entry)
        out["methods"][method] = rows
    return out


def aggregate(
    scores: dict,
    method: str,
    split: str | None = None,
    ids: set[str] | None = None,
) -> dict:
    """Mean counts, signed and absolute count error, and mean F1."""
    split_of = {s["site_id"]: s["split"] for s in scores["sites"]}
    rows = [
        r
        for r in scores["methods"][method]
        if (split is None or split_of[r["site_id"]] == split)
        and (ids is None or r["site_id"] in ids)
    ]
    result: dict = {"n_sites": len(rows)}
    for key in ("nuclei", "cells"):
        counts = np.array([r[f"{key}_count"] for r in rows], dtype=float)
        refs = np.array([r[f"{key}_ref_count"] for r in rows], dtype=float)
        result[f"{key}_mean_count"] = float(counts.mean())
        result[f"{key}_mean_ref"] = float(refs.mean())
        result[f"{key}_signed_pct"] = float(np.mean((counts - refs) / refs) * 100)
        result[f"{key}_abs_pct"] = float(np.mean(np.abs(counts - refs) / refs) * 100)
        result[f"{key}_f1"] = float(np.mean([r[f"{key}_f1"] for r in rows]))
        result[f"{key}_dice"] = float(np.mean([r[f"{key}_dice"] for r in rows]))
        result[f"{key}_median_area"] = float(
            np.median([r[f"{key}_median_area"] for r in rows])
        )
        result[f"{key}_ref_median_area"] = float(
            np.median([r[f"{key}_ref_median_area"] for r in rows])
        )
    if "nuclei_dim_share" in rows[0]:
        result["nuclei_dim_share"] = float(
            np.mean([r["nuclei_dim_share"] for r in rows])
        )
    return result
