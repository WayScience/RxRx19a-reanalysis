"""
Segment the selected sites with cp-anywhere and save label images.

Variants written to ``<work-dir>/cpanywhere/<variant>/<site_id>.npz``:

Replays of the two cppipe files (lower-resolution maxima off, see common.py)
    ``replay_original``, ``replay_jenna``
One edit at a time, applied to the original pipeline
    ``ablate_declump_shape``, ``ablate_correction_1_5``,
    ``ablate_floor_0_038``, ``ablate_cells_watershed_gradient``
``autosegment.auto`` as shipped (it never sees Jenna's output)
    ``autoseg`` (size-aware, the default) and ``autoseg_size_off``
A search over the same ClassicalPipeline knobs, scored against real
CellProfiler output of Jenna's pipeline on tuning plates (it asks how close
classical autoseg can get when it knows the answer)
    ``guided_shipped``: nuclei knobs (scored by nuclei F1), then cells knobs
    (scored by foreground Dice), both in the size-aware shipped ranges
A ladder that adds one missing capability at a time
    nuclei, on top of autoseg's own selected settings:
    ``ladder_n1_border`` (+ drop border objects), ``ladder_n2_size``
    (+ 12-60 px size limits); Jenna's replay is the next rung
    cells (on Jenna's nuclei): ``ladder_c0_shipped`` (propagation, shipped
    ranges), ``ladder_c1_wide`` (propagation, wider ranges); Jenna's replay,
    Watershed - Gradient with log transform, is the next rung

Run it with a cp-anywhere environment::

    cd <cp-anywhere> && env -u CONDA_PREFIX uv run --no-sync python \
        <this file> --source-root <images> --work-dir <work dir>
"""

import argparse
import dataclasses
import json
import random
import re
import subprocess
import time
from pathlib import Path

import cp_anywhere as cp
import numpy as np
import tifffile
from common import (
    HERE,
    REFERENCE_PIPELINE,
    foreground_dice,
    identify_only,
    load_channels,
    low_resolution_maxima_off,
    match_f1,
    read_sites,
)
from cp_anywhere import autosegment, quality

SEED = 7
PIXEL_SIZE_UM = 0.65
PIPELINE_FILES = {
    "original": HERE.parent.parent / "pipelines" / "rxrx19a.cppipe",
    "jenna": REFERENCE_PIPELINE,
}
# One edit at a time, applied to the original pipeline (module, old, new).
ABLATIONS = {
    "ablate_declump_shape": [
        (
            "IdentifyPrimaryObjects",
            "Method to distinguish clumped objects:Intensity",
            "Method to distinguish clumped objects:Shape",
        ),
        (
            "IdentifyPrimaryObjects",
            "Method to draw dividing lines between clumped objects:Intensity",
            "Method to draw dividing lines between clumped objects:Shape",
        ),
    ],
    "ablate_correction_1_5": [
        (
            "IdentifyPrimaryObjects",
            "Threshold correction factor:1.0",
            "Threshold correction factor:1.5",
        ),
    ],
    "ablate_floor_0_038": [
        (
            "IdentifyPrimaryObjects",
            "Lower and upper bounds on threshold:0.0,1.0",
            "Lower and upper bounds on threshold:0.038,1.0",
        ),
    ],
    "ablate_cells_watershed_gradient": [
        (
            "IdentifySecondaryObjects",
            "Select the method to identify the secondary objects:Propagation",
            "Select the method to identify the secondary objects:Watershed - Gradient",
        ),
        (
            "IdentifySecondaryObjects",
            "Log transform before thresholding?:No",
            "Log transform before thresholding?:Yes",
        ),
    ],
}
NUCLEI_KNOBS = (
    "nuclei_threshold_correction_factor",
    "nuclei_threshold_range_min",
    "nuclei_diameter_scale",
)
CELLS_KNOBS = (
    "cells_threshold_correction_factor",
    "cells_regularization_factor",
    "cells_distance_to_dilate",
)
WIDE_CELLS_SPACE = {
    "cells_threshold_correction_factor": (0.7, 2.0),
    "cells_regularization_factor": (0.01, 0.2),
    "cells_distance_to_dilate": (5.0, 60.0),
}


def edit_module(text: str, module: str, old: str, new: str) -> str:
    """Replace one exact line inside one module block; fail loudly otherwise."""
    blocks = re.split(r"(?m)^(?=[A-Za-z]+:\[module_num:)", text)
    hits = 0
    for i, block in enumerate(blocks):
        if block.startswith(module + ":["):
            if block.count(old) != 1:
                raise ValueError(
                    f"{module}: expected one {old!r}, found {block.count(old)}"
                )
            blocks[i] = block.replace(old, new)
            hits += 1
    if hits != 1:
        raise ValueError(f"expected one {module} module, found {hits}")
    return "".join(blocks)


def save_labels(out: Path, site_id: str, nuclei, cells, cytoplasm) -> None:  # noqa: ANN001
    """Write one site's label images as a compressed npz."""
    out.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out / f"{site_id}.npz",
        nuclei=np.asarray(nuclei, dtype=np.int32),
        cells=np.asarray(cells, dtype=np.int32),
        cytoplasm=np.asarray(cytoplasm, dtype=np.int32),
    )


def load_pipeline_text(text: str, work: Path, name: str):  # noqa: ANN201
    """Write a cppipe variant to disk and import it with cp-anywhere."""
    path = work / "pipelines" / "variants" / f"{name}.cppipe"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return cp.load_pipeline(path)


def reference_labels(work: Path, row: dict[str, str]):  # noqa: ANN201
    """Real CellProfiler nuclei and cells labels of Jenna's pipeline."""
    folder = (
        work
        / "runs"
        / "jenna"
        / f"{row['experiment']}-Plate{row['plate']}-0000"
        / "output"
    )
    stem = f"{row['well']}_s{row['site']}_w1"
    return (
        tifffile.imread(folder / f"{stem}_MaskNuclei.tiff"),
        tifffile.imread(folder / f"{stem}_MaskCells.tiff"),
    )


def primary_call(image, params, typical_px, **extra):  # noqa: ANN001, ANN003, ANN201
    """The nuclei call ClassicalPipeline makes on its size-aware path."""
    size = cp.SizeConfig(
        typical_diameter_px=typical_px * params["nuclei_diameter_scale"]
    )
    extra.setdefault("min_diameter", 0.0)
    return cp.identify_primary_objects(
        image,
        threshold_correction_factor=params["nuclei_threshold_correction_factor"],
        threshold_range=(params["nuclei_threshold_range_min"], 1.0),
        unclump_method="shape",
        watershed_method="shape",
        size=size,
        **extra,
    )


def secondary_call(image, primary, params):  # noqa: ANN001, ANN201
    """The cells call ClassicalPipeline makes (propagation)."""
    return cp.identify_secondary_objects(
        image,
        primary.labels,
        primary_labels_in=primary.unedited_labels,
        method="propagation",
        threshold_correction_factor=params["cells_threshold_correction_factor"],
        regularization_factor=params["cells_regularization_factor"],
        distance_to_dilate=params["cells_distance_to_dilate"],
    )


def random_search(space, trials, seed, evaluate):  # noqa: ANN001, ANN201
    """Seeded uniform random search; trial 0 is the default (empty) setting."""
    rng = random.Random(seed)
    best_value, best_params = -1.0, {}
    history = []
    for trial in range(trials):
        params = (
            {}
            if trial == 0
            else {k: rng.uniform(lo, hi) for k, (lo, hi) in space.items()}
        )
        value = evaluate(params)
        history.append({"trial": trial, "params": params, "tuning_f1": value})
        if value > best_value:
            best_value, best_params = value, params
    return best_value, best_params, history


def main() -> None:  # noqa: C901, PLR0912, PLR0915
    """Run every variant and write ``cpanywhere_summary.json``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--sites", type=Path, default=HERE / "sites.csv")
    parser.add_argument("--autoseg-trials", type=int, default=24)
    parser.add_argument("--search-trials", type=int, default=80)
    args = parser.parse_args()

    work = args.work_dir
    out_root = work / "cpanywhere"
    sites = read_sites(args.sites)
    images = {r["site_id"]: load_channels(args.source_root, r) for r in sites}
    floats = {
        site: {name: arr.astype(np.float32) / 255.0 for name, arr in chans.items()}
        for site, chans in images.items()
    }
    repo = Path(cp.__file__).resolve().parents[2]
    commit = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    summary: dict = {"seed": SEED, "cp_anywhere_commit": commit}

    # 1. Replays and one-edit ablations.
    texts = {
        label: low_resolution_maxima_off(identify_only(path.read_text()))
        for label, path in PIPELINE_FILES.items()
    }
    pipelines = {}
    t0 = time.time()
    for label, text in texts.items():
        pipelines[f"replay_{label}"] = load_pipeline_text(text, work, f"replay_{label}")
    for name, edits in ABLATIONS.items():
        text = texts["original"]
        for module, old, new in edits:
            text = edit_module(text, module, old, new)
        pipelines[name] = load_pipeline_text(text, work, name)
    jenna_primary: dict[str, object] = {}
    for name, pipeline in pipelines.items():
        for row in sites:
            primary, secondary, _ = pipeline.run(images[row["site_id"]])
            save_labels(
                out_root / name,
                row["site_id"],
                primary["Nuclei"].labels,
                secondary["Cells"].labels,
                secondary["Cytoplasm"].labels,
            )
            if name == "replay_jenna":
                jenna_primary[row["site_id"]] = primary["Nuclei"]
    summary["replay_seconds"] = round(time.time() - t0, 1)
    print("replays done", summary["replay_seconds"], "s", flush=True)

    # 2. autosegment.auto as shipped, with and without object size.
    profile = quality.QcProfile.from_criteria(
        name="permissive",
        version="v1",
        criteria=[
            quality.QcCriterion(channel="DNA", metric="PercentMaximal", maximum=100.0)
        ],
    )
    plate_of = {r["site_id"]: f"{r['experiment']}_P{r['plate']}" for r in sites}
    tuning_ids: set[str] = set()
    for name, extra in (
        ("autoseg", {"object_size": "auto", "pixel_size_um": PIXEL_SIZE_UM}),
        ("autoseg_size_off", {"object_size": "off"}),
    ):
        t0 = time.time()
        result = autosegment.auto(
            floats,
            channels={"nuclei": "DNA", "cells": "Actin"},
            quality_profile=profile,
            trials=args.autoseg_trials,
            seed=SEED,
            acquisition_groups=plate_of,
            **extra,
        )
        size = getattr(result, "size", None)
        summary[name] = {
            "status": result.status,
            "pipeline": result.selected_pipeline_name,
            "parameters": dict(result.selected_parameters or {}),
            "tuning_ids": list(result.tuning_ids),
            "validation_ids": list(result.validation_ids),
            "trials": args.autoseg_trials,
            "size": dataclasses.asdict(size)
            if dataclasses.is_dataclass(size)
            else str(size),
            "seconds": round(time.time() - t0, 1),
        }
        tuning_ids = set(result.tuning_ids)
        if name == "autoseg":
            sized = size.typical_diameter_px
            typical_px = float(
                next(iter(sized.values())) if hasattr(sized, "values") else sized
            )
            autoseg_params = dict(result.selected_parameters or {})
        result.report(work / f"{name}_report.html")
        for site, outcome in result.segment(floats).items():
            save_labels(
                out_root / name, site, outcome.nuclei, outcome.cells, outcome.cytoplasm
            )
        print(name, result.status, summary[name]["parameters"], flush=True)

    tuning = [r for r in sites if r["site_id"] in tuning_ids]
    refs = {r["site_id"]: reference_labels(work, r) for r in sites}
    defaults = autosegment.ClassicalPipeline().defaults()

    # 3. Guided search: nuclei knobs first (nuclei F1), then cells knobs.
    space = autosegment.CLASSICAL_SIZED_PARAMETER_SPACE
    summary["typical_diameter_px"] = typical_px
    t0 = time.time()

    def nuclei_f1(params: dict[str, float]) -> float:
        merged = {**defaults, **params}
        return float(
            np.mean(
                [
                    match_f1(
                        refs[r["site_id"]][0],
                        primary_call(
                            floats[r["site_id"]]["DNA"], merged, typical_px
                        ).labels,
                    )["f1"]
                    for r in tuning
                ]
            )
        )

    n_score, n_best, n_hist = random_search(
        {k: space[k] for k in NUCLEI_KNOBS}, args.search_trials, SEED, nuclei_f1
    )
    nuclei_params = {**defaults, **n_best}
    primaries = {
        r["site_id"]: primary_call(
            floats[r["site_id"]]["DNA"], nuclei_params, typical_px
        )
        for r in sites
    }

    def cells_f1_factory(primary_by_site, rows):  # noqa: ANN001, ANN202
        def evaluate(params: dict[str, float]) -> float:
            merged = {**defaults, **params}
            return float(
                np.mean(
                    [
                        foreground_dice(
                            refs[r["site_id"]][1],
                            secondary_call(
                                floats[r["site_id"]]["Actin"],
                                primary_by_site[r["site_id"]],
                                merged,
                            ).labels,
                        )
                        for r in rows
                    ]
                )
            )

        return evaluate

    c_score, c_best, c_hist = random_search(
        {k: space[k] for k in CELLS_KNOBS},
        args.search_trials,
        SEED + 1,
        cells_f1_factory(primaries, tuning),
    )
    guided_params = {**nuclei_params, **c_best}
    for row in sites:
        site = row["site_id"]
        sec = secondary_call(floats[site]["Actin"], primaries[site], guided_params)
        ter = cp.identify_tertiary_objects(
            primaries[site].labels, sec.labels, shrink_primary=False
        )
        save_labels(
            out_root / "guided_shipped",
            site,
            primaries[site].labels,
            sec.labels,
            ter.labels,
        )
    summary["guided_shipped"] = {
        "trials_per_stage": args.search_trials,
        "nuclei_tuning_f1": n_score,
        "cells_tuning_dice": c_score,
        "parameters": guided_params,
        "seconds": round(time.time() - t0, 1),
    }
    print(
        "guided_shipped",
        round(n_score, 3),
        round(c_score, 3),
        guided_params,
        flush=True,
    )

    # 4a. Nuclei ladder: add border exclusion, then size limits.
    ladder_steps = {
        "ladder_n1_border": {"exclude_border_objects": True},
        "ladder_n2_size": {
            "exclude_border_objects": True,
            "exclude_size": True,
            "min_diameter": 12.0,
            "max_diameter": 60.0,
        },
    }
    for name, extra in ladder_steps.items():
        params = {**defaults, **autoseg_params}
        for row in sites:
            site = row["site_id"]
            prim = primary_call(floats[site]["DNA"], params, typical_px, **extra)
            sec = secondary_call(floats[site]["Actin"], prim, params)
            ter = cp.identify_tertiary_objects(
                prim.labels, sec.labels, shrink_primary=False
            )
            save_labels(out_root / name, site, prim.labels, sec.labels, ter.labels)

    # 4b. Cells ladder on Jenna's own nuclei: shipped ranges, then wider ranges.
    t0 = time.time()
    cells_shipped_score, cells_shipped, _ = random_search(
        {k: space[k] for k in CELLS_KNOBS},
        args.search_trials,
        SEED + 2,
        cells_f1_factory(jenna_primary, tuning),
    )
    cells_wide_score, cells_wide, _ = random_search(
        WIDE_CELLS_SPACE,
        args.search_trials,
        SEED + 3,
        cells_f1_factory(jenna_primary, tuning),
    )
    for name, best in (
        ("ladder_c0_shipped", cells_shipped),
        ("ladder_c1_wide", cells_wide),
    ):
        params = {**defaults, **best}
        for row in sites:
            site = row["site_id"]
            prim = jenna_primary[site]
            sec = secondary_call(floats[site]["Actin"], prim, params)
            ter = cp.identify_tertiary_objects(
                prim.labels, sec.labels, shrink_primary=False
            )
            save_labels(out_root / name, site, prim.labels, sec.labels, ter.labels)
    summary["cells_ladder"] = {
        "shipped": {"tuning_dice": cells_shipped_score, "parameters": cells_shipped},
        "wide": {"tuning_dice": cells_wide_score, "parameters": cells_wide},
        "seconds": round(time.time() - t0, 1),
    }
    print(
        "cells ladder",
        round(cells_shipped_score, 3),
        round(cells_wide_score, 3),
        flush=True,
    )
    summary["search_history"] = {"nuclei": n_hist, "cells": c_hist}

    (work / "cpanywhere_summary.json").write_text(json.dumps(summary, indent=2))
    print("wrote", work / "cpanywhere_summary.json")


if __name__ == "__main__":
    main()
