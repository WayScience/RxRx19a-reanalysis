"""
Retry the comparison with the released cp-anywhere 0.0.8.

Labels go to ``<work-dir>/cpanywhere/<variant>/<site_id>.npz``. Variants:

``v7_replay_original``, ``v7_replay_jenna``
    The repository pipelines with only the Identify modules kept. Settings are
    not edited, so the low-resolution maxima option stays on.
``v7_blind``
    ``autosegment.auto`` with its defaults. It never sees Jenna's output.
``v7_blind_policy``
    Blind, but told the border and size rules of Jenna's file
    (policy, not tuning).
``v7_fit``
    ``reference=`` Jenna's real CellProfiler labels, same policy.
``v7_seeded_blind``
    ``seed_cppipe=`` the original pipeline, no reference.
``v7_seeded_fit``
    ``seed_cppipe=`` the original pipeline and ``reference=`` Jenna's labels.
    ``write_cppipe`` saves the result, and a later step runs that file in
    real CellProfiler.

Run it with the 0.0.8 environment (``uv pip install cp-anywhere==0.0.8``)::

    <venv>/bin/python run_cpanywhere_v007.py --source-root <images> --work-dir <work>
"""

import argparse
import json
import time
import traceback
from importlib.metadata import version
from pathlib import Path

import cp_anywhere as cp
import numpy as np
import tifffile
from common import HERE, REFERENCE_PIPELINE, identify_only, load_channels, read_sites
from cp_anywhere import autosegment, quality

SEED = 7
PIXEL_SIZE_UM = 0.65
PIPELINES = {
    "original": HERE.parent.parent / "pipelines" / "rxrx19a.cppipe",
    "jenna": REFERENCE_PIPELINE,
}
# Jenna's file: nuclei 12-60 px, discard border objects (nuclei and cells).
JENNA_SIZE_PX = (12.0, 60.0)
JENNA_THRESHOLDS = {
    "nuclei_threshold_correction_factor": 1.5,
    "nuclei_threshold_range_min": 0.038,
}


def save_labels(out: Path, site_id: str, nuclei, cells, cytoplasm) -> None:  # noqa: ANN001
    """Write one site's label images as a compressed npz."""
    out.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out / f"{site_id}.npz",
        nuclei=np.asarray(nuclei, dtype=np.int32),
        cells=np.asarray(cells, dtype=np.int32),
        cytoplasm=np.asarray(cytoplasm, dtype=np.int32),
    )


def real_cp_labels(work: Path, row: dict[str, str], run: str = "jenna") -> dict:
    """Real CellProfiler nuclei and cells labels for one site."""
    folder = (
        work / "runs" / run / f"{row['experiment']}-Plate{row['plate']}-0000" / "output"
    )
    stem = f"{row['well']}_s{row['site']}_w1"
    return {
        "nuclei": tifffile.imread(folder / f"{stem}_MaskNuclei.tiff").astype(np.int32),
        "cells": tifffile.imread(folder / f"{stem}_MaskCells.tiff").astype(np.int32),
    }


def describe(result) -> dict:  # noqa: ANN001
    """Small JSON summary of an ``AutoSegmentResult``."""
    size = getattr(result, "size", None)
    return {
        "status": result.status,
        "pipeline": result.selected_pipeline_name,
        "parameters": {
            k: (v if isinstance(v, (int, float, str, bool)) else str(v))
            for k, v in (result.selected_parameters or {}).items()
        },
        "tuning_ids": list(result.tuning_ids),
        "validation_ids": list(result.validation_ids),
        "reference_scores": dict(getattr(result, "reference_scores", {}) or {}),
        "size": size.to_dict() if hasattr(size, "to_dict") else str(size),
    }


def main() -> None:  # noqa: C901, PLR0915
    """Run each variant, keep going after a failure, write the summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--sites", type=Path, default=HERE / "sites.csv")
    parser.add_argument("--trials", type=int, default=24)
    parser.add_argument("--only", nargs="*", default=None)
    args = parser.parse_args()

    work = args.work_dir
    out_root = work / "cpanywhere"
    sites = read_sites(args.sites)
    images = {r["site_id"]: load_channels(args.source_root, r) for r in sites}
    floats = {
        s: {n: a.astype(np.float32) / 255.0 for n, a in ch.items()}
        for s, ch in images.items()
    }
    reference = {r["site_id"]: real_cp_labels(work, r) for r in sites}
    plate_of = {r["site_id"]: f"{r['experiment']}_P{r['plate']}" for r in sites}
    profile = quality.QcProfile.from_criteria(
        name="permissive",
        version="v1",
        criteria=[
            quality.QcCriterion(channel="DNA", metric="PercentMaximal", maximum=100.0)
        ],
    )
    channels = {"nuclei": "DNA", "cells": "Actin"}
    summary_path = work / "cpanywhere_v007_summary.json"
    summary: dict = {
        "cp_anywhere_version": version("cp-anywhere"),
        "seed": SEED,
        "trials": args.trials,
        "variants": {},
    }
    if summary_path.exists():  # keep earlier variants when rerunning a few
        previous = json.loads(summary_path.read_text())
        retained = {"variants", "typical_diameter_px", "size_range_multiples"}
        summary.update({key: previous[key] for key in retained & previous.keys()})

    def wanted(name: str) -> bool:
        return args.only is None or name in args.only

    def write_summary() -> None:
        summary_path.write_text(json.dumps(summary, indent=1) + "\n")

    def record(name: str, payload: dict) -> None:
        summary["variants"][name] = payload
        write_summary()

    def fail(name: str, exc: BaseException) -> None:
        text = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        print(f"FAILED {name}: {text}", flush=True)
        record(name, {"error": text})

    # 1. Replays of the unedited repository files.
    for label, path in PIPELINES.items():
        name = f"v7_replay_{label}"
        if not wanted(name):
            continue
        t0 = time.time()
        try:
            # Keep only the Identify modules, which are what the replays need.
            # The settings are not edited.
            variant = work / "pipelines" / "variants" / f"{name}.cppipe"
            variant.parent.mkdir(parents=True, exist_ok=True)
            variant.write_text(identify_only(path.read_text()))
            pipeline = cp.load_pipeline(variant)
            for row in sites:
                primary, secondary, _ = pipeline.run(floats[row["site_id"]])
                save_labels(
                    out_root / name,
                    row["site_id"],
                    primary["Nuclei"].labels,
                    secondary["Cells"].labels,
                    secondary["Cytoplasm"].labels,
                )
            record(name, {"seconds": round(time.time() - t0, 1)})
            print(name, "ok", flush=True)
        except Exception as exc:
            fail(name, exc)

    def run_auto(name: str, **extra) -> autosegment.AutoSegmentResult | None:  # noqa: ANN003
        if not wanted(name) and not (name == "v7_blind" and wanted("v7_ladder")):
            return None
        t0 = time.time()
        try:
            result = autosegment.auto(
                floats,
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
            for site, outcome in result.segment(
                floats, pixel_size_um=PIXEL_SIZE_UM
            ).items():
                save_labels(
                    out_root / name,
                    site,
                    outcome.nuclei,
                    outcome.cells,
                    outcome.cytoplasm,
                )
            record(name, info)
            print(name, result.status, info["parameters"], flush=True)
            return result
        except Exception as exc:
            fail(name, exc)
            return None

    # 2. Blind, then blind with the policy of Jenna's file.
    blind = run_auto("v7_blind")
    diameter_px = summary.get("typical_diameter_px", 24.9)
    size_range = summary.get("size_range_multiples")
    if blind is not None and getattr(blind.size, "typical_diameter_px", None):
        sized = blind.size.typical_diameter_px
        diameter_px = float(
            next(iter(sized.values())) if hasattr(sized, "values") else sized
        )
        size_range = None
    # nuclei_size_range_px takes multiples of the typical diameter.
    size_range = size_range or (
        JENNA_SIZE_PX[0] / diameter_px,
        JENNA_SIZE_PX[1] / diameter_px,
    )
    summary["typical_diameter_px"] = diameter_px
    summary["size_range_multiples"] = size_range
    policy = {
        "nuclei_exclude_border": True,
        "cells_discard_edge": True,
        "nuclei_size_range_px": size_range,
    }
    run_auto("v7_blind_policy", **policy)

    # 3. Fit to Jenna's real CellProfiler labels.
    run_auto("v7_fit", reference=reference, **policy)

    # 4. Seeded from the original pipeline, with and without the reference.
    run_auto(
        "v7_seeded_blind", seed_cppipe=PIPELINES["original"], pipelines=("classical",)
    )
    seeded = run_auto(
        "v7_seeded_fit",
        seed_cppipe=PIPELINES["original"],
        reference=reference,
        pipelines=("classical",),
    )
    if seeded is not None:
        try:
            out = work / "pipelines" / "v7_seeded_fit.cppipe"
            out.parent.mkdir(parents=True, exist_ok=True)
            seeded.write_cppipe(out)
            summary["variants"]["v7_seeded_fit"]["written_cppipe"] = str(out)
            write_summary()
            print("wrote", out, flush=True)
        except Exception as exc:
            fail("v7_seeded_fit_write", exc)
        seeded.report(
            work / f"cp-anywhere-{version('cp-anywhere')}-autosegment-seeded-fit.html"
        )

    # 5. Capability ladder on the blind selection (no policy yet), so the
    # border and size stages have something to change.
    if wanted("v7_ladder"):
        try:
            if blind is None:
                raise RuntimeError(
                    "The capability ladder requires a successful blind search"
                )
            ladder = blind.capability_ladder(
                floats,
                reference,
                nuclei_size_range_px=size_range,
                threshold_overrides=JENNA_THRESHOLDS,
                pixel_size_um=PIXEL_SIZE_UM,
            )
            record("v7_ladder", {"stages": ladder})
            print("ladder", ladder, flush=True)
        except Exception as exc:
            fail("v7_ladder", exc)
    write_summary()
    print("done", flush=True)


if __name__ == "__main__":
    main()
