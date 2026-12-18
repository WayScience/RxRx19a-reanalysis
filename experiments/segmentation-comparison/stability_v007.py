"""
How much does 0.0.8 change its answer when only the seed or the trial count changes?

Runs three searches on the 16 earlier sites for each seed and each trial
count. For each run it saves the chosen settings and the agreement with real
CellProfiler running Jenna's file. The main run uses seed 7 and 24 trials.

Run with the 0.0.8 environment::

    <venv>/bin/python stability_v007.py --source-root <images> --work-dir <work>
"""

import argparse
import json
import time
from pathlib import Path

import numpy as np
from common import HERE, load_channels, read_sites
from cp_anywhere import autosegment, quality
from cp_anywhere.segmentation_metrics import foreground_dice, instance_f1
from run_cpanywhere_v007 import PIPELINES, PIXEL_SIZE_UM, real_cp_labels


def main() -> None:
    """Run every seed and write ``stability_v007.json``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--seeds", type=int, nargs="+", default=[7, 11, 12, 13])
    parser.add_argument("--trials", type=int, nargs="+", default=[24])
    parser.add_argument("--out-name", default="stability_v007.json")
    args = parser.parse_args()

    sites = read_sites(HERE / "sites.csv")
    floats = {
        r["site_id"]: {
            n: a.astype(np.float32) / 255.0
            for n, a in load_channels(args.source_root, r).items()
        }
        for r in sites
    }
    reference = {r["site_id"]: real_cp_labels(args.work_dir, r) for r in sites}
    plate_of = {r["site_id"]: f"{r['experiment']}_P{r['plate']}" for r in sites}
    profile = quality.QcProfile.from_criteria(
        name="permissive",
        version="v1",
        criteria=[
            quality.QcCriterion(channel="DNA", metric="PercentMaximal", maximum=100.0)
        ],
    )
    variants = {
        "blind": {},
        "seeded_blind": {"seed_cppipe": PIPELINES["original"]},
        "seeded_fit": {"seed_cppipe": PIPELINES["original"], "reference": reference},
    }
    out_path = args.work_dir / args.out_name
    runs: list[dict] = []
    for seed, trials in [(s, t) for t in args.trials for s in args.seeds]:
        for name, extra in variants.items():
            t0 = time.time()
            result = autosegment.auto(
                floats,
                channels={"nuclei": "DNA", "cells": "Actin"},
                quality_profile=profile,
                trials=trials,
                seed=seed,
                acquisition_groups=plate_of,
                pixel_size_um=PIXEL_SIZE_UM,
                **extra,
            )
            segmented = result.segment(floats, pixel_size_um=PIXEL_SIZE_UM)
            nuclei_f1 = np.mean(
                [
                    instance_f1(segmented[s].nuclei, reference[s]["nuclei"])
                    for s in segmented
                ]
            )
            cells_dice = np.mean(
                [
                    foreground_dice(segmented[s].cells, reference[s]["cells"])
                    for s in segmented
                ]
            )
            runs.append(
                {
                    "seed": seed,
                    "trials": trials,
                    "variant": name,
                    "parameters": {
                        k: (v if isinstance(v, (int, float, str, bool)) else str(v))
                        for k, v in (result.selected_parameters or {}).items()
                    },
                    "nuclei_f1": float(nuclei_f1),
                    "cells_dice": float(cells_dice),
                    "seconds": round(time.time() - t0, 1),
                }
            )
            out_path.write_text(json.dumps({"runs": runs}, indent=1) + "\n")
            print(
                seed,
                name,
                round(float(nuclei_f1), 3),
                round(float(cells_dice), 3),
                flush=True,
            )
    print("done", flush=True)


if __name__ == "__main__":
    main()
