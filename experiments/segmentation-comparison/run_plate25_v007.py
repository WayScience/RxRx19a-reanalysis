"""
Plate 25 test: does cp-anywhere 0.0.8 bring back the dim-well over-segmentation?

HRCE-1 Plate 25 has two dim wells (AA08, E08). ReRx's own check found that
CellProfiler with Otsu found 3 to 7 times the Cellpose count there, and that
Robust Background fixed it. This script applies 0.0.8 to those sites in two
ways.

Transfer (``p25_transfer_*``)
    Settings that 0.0.8 chose on the 16 earlier sites (plates 2, 5, 19, 22),
    applied unchanged to the 24 Plate 25 sites. None of these sites was seen.
Evidence (``p25_all_*``)
    The search sees all 40 sites, Plate 25 included. Same options as before.

Labels go to ``<work-dir>/cpanywhere/<variant>/<site_id>.npz``.

Run with the 0.0.8 environment::

    <venv>/bin/python run_plate25_v007.py --source-root <images> --work-dir <work>
"""

import argparse
import json
import time
import traceback
from importlib.metadata import version
from pathlib import Path

import cp_anywhere as cp
import numpy as np
from common import HERE, identify_only, load_channels, read_sites
from cp_anywhere import autosegment, quality
from run_cpanywhere_v007 import (
    PIPELINES,
    PIXEL_SIZE_UM,
    SEED,
    describe,
    real_cp_labels,
    save_labels,
)

PLATE25 = HERE / "sites_plate25.csv"
SITES16 = HERE / "sites.csv"
POLICY_FLAGS = {"nuclei_exclude_border": True, "cells_discard_edge": True}


def main() -> None:  # noqa: C901, PLR0915
    """Run each variant, keep going after a failure, write the summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--trials", type=int, default=24)
    parser.add_argument("--only", nargs="*", default=None)
    args = parser.parse_args()

    work = args.work_dir
    out_root = work / "cpanywhere"
    earlier = json.loads((work / "cpanywhere_v007_summary.json").read_text())
    diameter_px = float(earlier["typical_diameter_px"])
    size_range = tuple(earlier["size_range_multiples"])
    sites16 = read_sites(SITES16)
    sites25 = read_sites(PLATE25)

    def floats_of(rows: list[dict[str, str]]) -> dict:
        return {
            r["site_id"]: {
                n: a.astype(np.float32) / 255.0
                for n, a in load_channels(args.source_root, r).items()
            }
            for r in rows
        }

    f16, f25 = floats_of(sites16), floats_of(sites25)
    f40 = {**f16, **f25}
    rows40 = sites16 + sites25
    plate_of = {r["site_id"]: f"{r['experiment']}_P{r['plate']}" for r in rows40}
    ref16 = {r["site_id"]: real_cp_labels(work, r) for r in sites16}
    ref40 = {**ref16, **{r["site_id"]: real_cp_labels(work, r) for r in sites25}}
    profile = quality.QcProfile.from_criteria(
        name="permissive",
        version="v1",
        criteria=[
            quality.QcCriterion(channel="DNA", metric="PercentMaximal", maximum=100.0)
        ],
    )
    channels = {"nuclei": "DNA", "cells": "Actin"}
    summary_path = work / "plate25_v007_summary.json"
    summary: dict = {"cp_anywhere_version": version("cp-anywhere"), "variants": {}}
    if summary_path.exists():
        summary["variants"] = json.loads(summary_path.read_text())["variants"]

    def wanted(name: str) -> bool:
        return args.only is None or name in args.only

    def record(name: str, payload: dict) -> None:
        summary["variants"][name] = payload
        summary_path.write_text(json.dumps(summary, indent=1) + "\n")

    def fail(name: str, exc: BaseException) -> None:
        text = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        print(f"FAILED {name}: {text}", flush=True)
        record(name, {"error": text})

    # Replays of the two repository files on the new sites.
    for label, path in PIPELINES.items():
        name = f"p25_replay_{label}"
        if not wanted(name):
            continue
        try:
            variant = work / "pipelines" / "variants" / f"v7_replay_{label}.cppipe"
            variant.parent.mkdir(parents=True, exist_ok=True)
            variant.write_text(identify_only(path.read_text()))
            pipeline = cp.load_pipeline(variant)
            for row in sites25:
                primary, secondary, _ = pipeline.run(f25[row["site_id"]])
                save_labels(
                    out_root / name,
                    row["site_id"],
                    primary["Nuclei"].labels,
                    secondary["Cells"].labels,
                    secondary["Cytoplasm"].labels,
                )
            record(name, {})
            print(name, "ok", flush=True)
        except Exception as exc:
            fail(name, exc)

    def run(
        name: str,
        fields: dict,
        *,
        transfer: bool,
        **extra,  # noqa: ANN003
    ) -> None:
        if not wanted(name):
            return
        t0 = time.time()
        try:
            result = autosegment.auto(
                fields,
                channels=channels,
                quality_profile=profile,
                trials=args.trials,
                seed=SEED,
                acquisition_groups=plate_of,
                pixel_size_um=PIXEL_SIZE_UM,
                **extra,
            )
            info = describe(result)
            info["seconds"] = round(time.time() - t0, 1)
            info["transfer"] = transfer
            segmented = result.segment(f25, pixel_size_um=PIXEL_SIZE_UM)
            for site, outcome in segmented.items():
                save_labels(
                    out_root / name,
                    site,
                    outcome.nuclei,
                    outcome.cells,
                    outcome.cytoplasm,
                )
            record(name, info)
            print(name, result.status, info["parameters"], flush=True)
        except Exception as exc:
            fail(name, exc)

    policy = {**POLICY_FLAGS, "nuclei_size_range_px": size_range}
    seed = {"seed_cppipe": PIPELINES["original"], "pipelines": ("classical",)}
    # Transfer: the same searches as before, evidence = the 16 earlier sites.
    run("p25_transfer_blind", f16, transfer=True)
    run("p25_transfer_blind_policy", f16, transfer=True, **policy)
    run("p25_transfer_fit", f16, transfer=True, reference=ref16, **policy)
    run("p25_transfer_seeded_blind", f16, transfer=True, **seed)
    run("p25_transfer_seeded_fit", f16, transfer=True, reference=ref16, **seed)
    # Evidence: Plate 25 sites are part of the search.
    run("p25_all_blind", f40, transfer=False)
    run("p25_all_seeded_blind", f40, transfer=False, **seed)
    run("p25_all_seeded_fit", f40, transfer=False, reference=ref40, **seed)
    summary["typical_diameter_px"] = diameter_px
    summary_path.write_text(json.dumps(summary, indent=1) + "\n")
    print("done", flush=True)


if __name__ == "__main__":
    main()
