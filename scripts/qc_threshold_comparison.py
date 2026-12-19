#!/usr/bin/env python
"""
Build a jupytext "py:light" notebook checking
:data:`rerx.qc_pycytominer.RXRX19A_QC_THRESHOLDS` (this project's adoption of
coSMicQC's current default QC conditions -- see that constant's docstring
in src/rerx/qc_pycytominer.py for provenance) against real raw CytoTable
profiles, with actual flagged-cell crops rendered via CytoDataFrame so a
human can visually confirm the conditions are catching genuinely bad
segmentations and not debris or false positives.

One-off diagnostic tool (same spirit as scripts/segmentation_cytodataframe_
compare.py), not part of the production pipeline. For each plate given:

- a plain-language description of each condition (features, z-score
  thresholds, what it's meant to catch) printed before its section
- a per-condition distribution plot in the condition's own feature units
  (not just one generic axis for all three), with the raw-scale threshold
  drawn in and flagged cells highlighted
- for each condition: real DNA-channel crops for a sample of flagged
  cells, next to a sample of cells none of the three conditions flagged,
  each with two outlines baked in so the segmentation itself is visible,
  not just raw pixels:
    - cyan: the real exported "Cells" (whole-cell) segmentation footprint
      -- the crop's own zero/non-zero boundary, confirmed (see git
      history / prior session notes) to be the literal CellProfiler mask,
      not an approximation
    - yellow: a make-shift nucleus boundary (Otsu-threshold the real DNA
      signal within that footprint, morphological opening to strip
      scan-line-defect/noise artifacts, keep the largest blob) -- there
      is no exported per-nucleus mask in this run, so this is the closest
      real-data-derived proxy, not an exact mask

Usage (from repo root). The intermediate .py is a scratch file (not
committed -- same pattern as scripts/segmentation_cytodataframe_compare.py,
whose intermediate .py also never lands in notebooks/); only the executed
.ipynb, with its outputs embedded, is:

    uv run python scripts/qc_threshold_comparison.py \\
        --run-dir /path/to/a/rerx/run/directory \\
        --out /tmp/qc_threshold_comparison.py
    uvx ruff check --fix /tmp/qc_threshold_comparison.py
    uvx ruff format /tmp/qc_threshold_comparison.py
    uv run --group notebooks jupytext --to notebook --set-kernel python3 \\
        --execute /tmp/qc_threshold_comparison.py \\
        -o notebooks/qc_threshold_comparison.ipynb

The ruff steps matter: this notebook is committed (per notebooks/README.md,
same as segmentation_compare.ipynb), so its embedded code must pass the
repo's pre-commit ruff checks too -- the template is written to pass on
its own, but repr()'d dynamic content (e.g. the plates dict) can still come
out single-quoted, so always run ruff on the generated .py before pairing
it into a notebook.
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

_TEMPLATE = """# %% [markdown]
# # coSMicQC QC threshold check -- RXRX19A_QC_THRESHOLDS on real plates
#
# Checks `rerx.qc_pycytominer.RXRX19A_QC_THRESHOLDS` (this project's adoption
# of coSMicQC's current default QC conditions, cytomining/coSMicQC#382 --
# not yet in a tagged PyPI release as of coSMicQC 1.1.2) against real raw
# CytoTable profiles: what each condition means, a per-condition feature
# distribution with the real threshold drawn in, and -- the actual point
# of this notebook -- real DNA-channel crops of flagged cells with
# outlines baked in, rendered via `CytoDataFrame`, so a human can visually
# confirm these are genuinely bad segmentations and not debris or false
# positives. See `RXRX19A_QC_THRESHOLDS`'s docstring in
# `src/rerx/qc_pycytominer.py` for the full provenance.
#
# **Outline colors** (baked into every crop below): cyan is the real
# exported "Cells" segmentation footprint (the crop's own zero/non-zero
# boundary -- the literal CellProfiler mask, not an approximation).
# Yellow is a make-shift nucleus boundary (Otsu-threshold the real DNA
# signal within that footprint, cleaned with morphological opening) --
# there is no exported per-nucleus mask in this run, so this is the
# closest real-data-derived proxy available, not an exact mask.
#
# Run directory:
#
# `{run_dir}`
#
# Plates compared: {plate_labels}
#
# ## How to change a threshold based on what you see below
#
# 1. Edit the z-score value(s) in `RXRX19A_QC_THRESHOLDS` in
#    `src/rerx/qc_pycytominer.py` (that constant's docstring explains
#    what each condition/value means and the reasoning behind the
#    current ones -- update it too, so the next person knows why).
# 2. Regenerate and re-execute this notebook:
#    ```
#    uv run python scripts/qc_threshold_comparison.py \\
#        --run-dir /path/to/run --out /tmp/qc_threshold_comparison.py
#    uvx ruff check --fix /tmp/qc_threshold_comparison.py
#    uvx ruff format /tmp/qc_threshold_comparison.py
#    uv run --group notebooks jupytext --to notebook --set-kernel python3 \\
#        --execute /tmp/qc_threshold_comparison.py \\
#        -o notebooks/qc_threshold_comparison.ipynb
#    ```
# 3. Look at the new "coSMicQC's own outlier report" and crop sections
#    below, compare against before, and commit if it looks better (this
#    notebook is committed with its outputs, so it must also pass the
#    repo's pre-commit ruff checks -- the two ruff commands above handle
#    that).
#
# There's no faster/interactive way to do this yet (no slider, no
# re-run-this-cell-only option) -- each change is a full edit-regenerate-
# review cycle. That is an accepted limitation for now: this dataset is
# expected to need a full segmentation re-run anyway (see
# `pipelines/rxrx19a_updated.cppipe`), at which point someone will need
# to re-check these thresholds from scratch regardless of how convenient
# this notebook is to iterate on today.

# %%
import glob
import io
import tempfile
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from cytodataframe import CytoDataFrame
from IPython.display import HTML, Markdown
from IPython.display import display as ipy_display
from PIL import Image
from scipy import ndimage
from skimage.filters import threshold_otsu
from skimage.measure import find_contours
from skimage.morphology import disk
from skimage.morphology import opening as binary_opening

import cosmicqc
from rerx.qc_pycytominer import RXRX19A_QC_THRESHOLDS

run_dir = Path(
    r"{run_dir}"
)  # noqa: E501 -- length depends on the real run path
plates = {plates!r}
n_samples_per_group = {n_samples_per_group}
seed = {seed}
IMAGE_DISPLAY_PX = 240

qc_columns = [
    "Metadata_cell_id",
    "Image_Metadata_Well",
    "Image_Metadata_Site",
    "Nuclei_Intensity_MassDisplacement_DNA",
    "Nuclei_Intensity_IntegratedIntensity_DNA",
    "Nuclei_AreaShape_Solidity",
    "Cells_Intensity_IntegratedIntensity_DNA",
]

# What each condition means in plain language, keyed by the outlier
# column name label_outliers produces. Kept in sync with
# RXRX19A_QC_THRESHOLDS by reading the actual z-scores out of it below
# rather than hard-coding them here.
CONDITION_INFO = {{
    "clustered_nuclei": {{
        "features": [
            "Nuclei_Intensity_MassDisplacement_DNA",
            "Nuclei_Intensity_IntegratedIntensity_DNA",
        ],
        "description": (
            "DNA mass displacement is how far the DNA signal's intensity "
            "centroid sits from the nucleus's geometric centroid -- high "
            "when two or more nuclei overlap inside one segmented object. "
            "The intensity condition on top of it avoids flagging dim/"
            "background objects."
        ),
    }},
    "low_solidity_nuclei": {{
        "features": ["Nuclei_AreaShape_Solidity"],
        "description": (
            "Solidity is the nucleus's area divided by its convex-hull "
            "area (1.0 = perfectly convex). A very low value means a "
            "concave/irregular boundary -- likely a bad segmentation."
        ),
    }},
    "cells_multiple_nuclei": {{
        "features": ["Cells_Intensity_IntegratedIntensity_DNA"],
        "description": (
            "A whole-*Cell* (nucleus+cytoplasm) feature, not a nucleus "
            "one: far more total DNA signal than a single nucleus "
            "accounts for means the secondary/whole-cell segmentation "
            "step itself absorbed more than one nucleus."
        ),
    }},
}}


def zscore_threshold_value(series: pd.Series, z: float) -> float:
    \"\"\"Convert a coSMicQC z-score threshold to this series' raw scale.\"\"\"
    return series.mean() + z * series.std(ddof=0)


# %% [markdown]
# ## What each condition means

# %%
for condition_name, info in CONDITION_INFO.items():
    thresholds = RXRX19A_QC_THRESHOLDS[condition_name]
    threshold_text = " AND ".join(
        f"`{{feature}}` z-score {{'>' if z > 0 else '<'}} {{z}}"
        for feature, z in thresholds.items()
    )
    text = f"**{{condition_name}}**: {{threshold_text}}\\n\\n{{info['description']}}"
    ipy_display(Markdown(text))

# %% [markdown]
# ## Load each plate's raw profiles (QC-relevant columns only) and flag

# %%
frames = {{}}
flagged_frames = {{}}
for label, (experiment, plate) in plates.items():
    path = (
        run_dir
        / "profiles"
        / "cellprofiler"
        / "raw"
        / f"experiment={{experiment}}"
        / f"plate={{plate}}"
        / "profiles.parquet"
    )
    df = pq.read_table(path, columns=qc_columns).to_pandas()
    frames[label] = df
    flagged_frames[label] = pd.DataFrame(
        cosmicqc.label_outliers(df, feature_thresholds=RXRX19A_QC_THRESHOLDS)
    )
    print(f"{{label}}: {{len(df):,}} cells loaded from {{path}}")

# %% [markdown]
# ## Summary: % of cells flagged per condition

# %%
summary_rows = []
for label, flagged in flagged_frames.items():
    outlier_cols = [c for c in flagged.columns if c.endswith("_is_outlier")]
    any_flagged = flagged[outlier_cols].any(axis=1)
    row = {{
        "plate": label,
        "n_cells": len(flagged),
        "pct_flagged_any": round(100 * any_flagged.mean(), 3),
    }}
    for col in outlier_cols:
        row[col] = round(100 * flagged[col].mean(), 3)
    summary_rows.append(row)

summary = pd.DataFrame(summary_rows)
summary

# %% [markdown]
# ## coSMicQC's own outlier report (min/max per condition)
#
# `cosmicqc.find_outliers` is the native coSMicQC call for a single
# condition: it prints the outlier count/percent and, for every feature
# in that condition, the min/max value *among the flagged cells* -- the
# plainest way to see exactly what range of raw values each threshold is
# actually catching, not just the z-score definition.

# %%
metadata_cols = ["Metadata_cell_id", "Image_Metadata_Well", "Image_Metadata_Site"]
for label, df in frames.items():
    for condition_name, thresholds in RXRX19A_QC_THRESHOLDS.items():
        print(f"--- {{label}} / {{condition_name}} ---")
        cosmicqc.find_outliers(
            df=df,
            metadata_columns=metadata_cols,
            feature_thresholds=thresholds,
        )
        print()

# %% [markdown]
# ## Per-condition feature distributions
#
# Each panel uses the feature(s) *that condition itself reads* (not one
# generic axis for all three), with the z-score threshold converted back
# to that feature's raw scale (dashed line) and flagged cells highlighted.

# %%
def clipped_limits(
    series: pd.Series,
    threshold: float | None = None,
    low: float = 0.5,
    high: float = 99.5,
    pad_frac: float = 0.08,
) -> tuple[float, float]:
    \"\"\"View window that shows the bulk distribution (percentile-clipped --
    a handful of extreme outliers otherwise squash everything else into a
    sliver) while always keeping the threshold line in view.\"\"\"
    lo, hi = np.percentile(series, [low, high])
    if threshold is not None:
        lo, hi = min(lo, threshold), max(hi, threshold)
    pad = (hi - lo) * pad_frac
    return lo - pad, hi + pad


for label, df in frames.items():
    flagged = flagged_frames[label]
    fig, axes = plt.subplots(1, 3, figsize=(17, 4.5))

    # clustered_nuclei: 2D scatter, both features matter jointly.
    ax = axes[0]
    thresholds = RXRX19A_QC_THRESHOLDS["clustered_nuclei"]
    col_x, col_y = thresholds.keys()
    is_flagged = flagged["Metadata_cqc_clustered_nuclei_is_outlier"]
    ax.scatter(
        df.loc[~is_flagged, col_x],
        df.loc[~is_flagged, col_y],
        s=4,
        color="#cccccc",
        label="not flagged",
    )
    ax.scatter(
        df.loc[is_flagged, col_x],
        df.loc[is_flagged, col_y],
        s=4,
        color="#d62728",
        label="flagged",
    )
    thr_x = zscore_threshold_value(df[col_x], thresholds[col_x])
    thr_y = zscore_threshold_value(df[col_y], thresholds[col_y])
    ax.axvline(thr_x, color="k", ls="--")
    ax.axhline(thr_y, color="k", ls="--")
    ax.set_xlim(*clipped_limits(df[col_x], threshold=thr_x))
    ax.set_ylim(*clipped_limits(df[col_y], threshold=thr_y))
    ax.set_xlabel(col_x, fontsize=8)
    ax.set_ylabel(col_y, fontsize=8)
    ax.set_title("clustered_nuclei")
    ax.legend(fontsize=7)

    # low_solidity_nuclei and cells_multiple_nuclei: single-feature histograms.
    single_feature_conditions = ["low_solidity_nuclei", "cells_multiple_nuclei"]
    for ax, condition_name in zip(axes[1:], single_feature_conditions):
        thresholds = RXRX19A_QC_THRESHOLDS[condition_name]
        ((col, z),) = thresholds.items()
        is_flagged = flagged[f"Metadata_cqc_{{condition_name}}_is_outlier"]
        thr = zscore_threshold_value(df[col], z)
        view = clipped_limits(df[col], threshold=thr)
        # also cap the bin range to the view window -- otherwise 80 bins
        # spread across the full (outlier-stretched) range leaves almost
        # none to resolve the visible bulk distribution.
        ax.hist(df[col], bins=80, range=view, color="#cccccc", label="all cells")
        ax.hist(
            df.loc[is_flagged, col],
            bins=80,
            range=view,
            color="#d62728",
            alpha=0.7,
            label="flagged",
        )
        ax.axvline(thr, color="k", ls="--")
        ax.set_xlim(*view)
        ax.set_xlabel(col, fontsize=8)
        ax.set_title(condition_name)
        ax.legend(fontsize=7)

    fig.suptitle(f"{{label}}: dashed line = threshold (converted from z-score)")
    fig.tight_layout()
    plt.show()

# %% [markdown]
# ## Visual confirmation: real DNA-channel crops, with outlines
#
# For each plate and each condition: a seeded-random sample of cells that
# condition flagged, and -- for contrast -- a sample of cells none of the
# three conditions flagged. See the color key above the first section.

# %%
OPENING_RADIUS = 3  # px; bigger than sensor/scan-line defects, smaller than a nucleus
MIN_PIXELS_FOR_OTSU = 10  # below this, threshold_otsu is unreliable/undefined


def clean_mask(mask: np.ndarray) -> np.ndarray:
    \"\"\"Morphological opening: erases thin defect/noise structure while
    preserving genuine (even elongated) blobs.\"\"\"
    return binary_opening(mask, footprint=disk(OPENING_RADIUS))


def largest_component(mask: np.ndarray) -> np.ndarray:
    labeled, n_components = ndimage.label(mask)
    if n_components <= 1:
        return mask
    sizes = ndimage.sum(mask, labeled, range(1, n_components + 1))
    return labeled == (np.argmax(sizes) + 1)


def render_outlined_tiff(dna_array: np.ndarray, out_path: Path) -> None:
    \"\"\"Save dna_array as a TIFF with the cell/nucleus outlines baked in
    at IMAGE_DISPLAY_PX so CytoDataFrame renders it at native resolution
    (a smaller source image stretched via CSS renders blurry).\"\"\"
    cell_mask = largest_component(clean_mask(dna_array > 0))
    nonzero_vals = dna_array[cell_mask] if cell_mask.any() else dna_array[dna_array > 0]
    has_contrast = nonzero_vals.max() > nonzero_vals.min()
    if nonzero_vals.size > MIN_PIXELS_FOR_OTSU and has_contrast:
        otsu_mask = dna_array > threshold_otsu(nonzero_vals)
        nucleus_mask = largest_component(clean_mask(otsu_mask))
    else:
        nucleus_mask = cell_mask

    fig = plt.figure(figsize=(IMAGE_DISPLAY_PX / 100, IMAGE_DISPLAY_PX / 100), dpi=100)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.imshow(dna_array, cmap="gray", vmin=0, vmax=max(dna_array.max(), 1))
    for contour in find_contours(cell_mask.astype(float), 0.5):
        ax.plot(contour[:, 1], contour[:, 0], color="#00E5FF", linewidth=2)
    for contour in find_contours(nucleus_mask.astype(float), 0.5):
        ax.plot(contour[:, 1], contour[:, 0], color="#FFEB3B", linewidth=2.2)
    ax.set_xlim(0, dna_array.shape[1])
    ax.set_ylim(dna_array.shape[0], 0)
    ax.axis("off")
    fig.savefig(out_path, format="tiff", dpi=100)
    plt.close(fig)


def force_readable_table_colors(html: str) -> str:
    \"\"\"CytoDataFrame's static table HTML sets explicit light cell
    backgrounds (#EBEBEB/#FFFFFF/#F5F5F5) but no text color, so it
    inherits whatever color the surrounding notebook theme uses -- in a
    dark Jupyter/VS Code theme that's light grey text, which on top of
    the forced-light background renders as washed-out/illegible. Force
    dark text so the table is readable regardless of the viewer's theme.
    \"\"\"
    override = (
        "<style>table.dataframe, table.dataframe td, table.dataframe th "
        "{{ color: #111111 !important; }}</style>"
    )
    return override + html


def load_samples(
    run_dir: Path, experiment: str, plate: str, cell_ids: list[str]
) -> dict[str, np.ndarray]:
    \"\"\"Scan this plate's crop shards for the requested cell ids and
    return {{cell_id: dna_channel_array}}.\"\"\"
    cell_ids = set(cell_ids)
    found = {{}}
    shard_glob = str(
        run_dir / "crops" / "cells" / f"{{experiment}}-Plate{{plate}}-*.parquet"
    )
    for shard_path in sorted(glob.glob(shard_glob)):
        if len(found) == len(cell_ids):
            break
        shard = pq.read_table(
            shard_path, columns=["Metadata_cell_id", "crop_w1_jpeg"]
        ).to_pandas()
        matches = shard[shard["Metadata_cell_id"].isin(cell_ids - found.keys())]
        for _, row in matches.iterrows():
            found[row["Metadata_cell_id"]] = np.array(
                Image.open(io.BytesIO(row["crop_w1_jpeg"]))
            )
    return found


def render_condition(  # noqa: PLR0913, PLR0917
    plate_ref: tuple[Path, str, str],
    label: str,
    condition_col: str,
    flagged: pd.DataFrame,
    condition_cols: list[str],
    image_dir: Path,
) -> None:
    \"\"\"Render a sample of flagged vs. not-flagged crops for one condition.

    ``flagged`` already carries every original profile column (it's
    label_outliers' output), so it alone has everything needed: cell id,
    well/site metadata, and the outlier columns. ``plate_ref`` is
    (run_dir, experiment, plate).
    \"\"\"
    run_dir, experiment, plate = plate_ref
    flagged_ids = flagged.loc[flagged[condition_col], "Metadata_cell_id"]
    clean_ids = flagged.loc[~flagged[condition_cols].any(axis=1), "Metadata_cell_id"]
    if len(flagged_ids) == 0:
        print(f"{{label}} / {{condition_col}}: nothing flagged, skipping")
        return
    n = n_samples_per_group
    sample_flagged = flagged_ids.sample(n=min(n, len(flagged_ids)), random_state=seed)
    sample_clean = clean_ids.sample(n=min(n, len(clean_ids)), random_state=seed)

    crops = load_samples(
        run_dir, experiment, plate, list(sample_flagged) + list(sample_clean)
    )

    meta_rows = []
    groups = (("flagged", sample_flagged), ("not flagged (any)", sample_clean))
    for group_name, ids in groups:
        for cell_id in ids:
            if cell_id not in crops:
                continue
            tiff_name = f"{{cell_id}}_w1.tiff"
            render_outlined_tiff(crops[cell_id], image_dir / tiff_name)
            row = flagged.loc[flagged["Metadata_cell_id"] == cell_id].iloc[0]
            meta_rows.append(
                {{
                    "Metadata_cell_id": cell_id,
                    "group": group_name,
                    "Metadata_well": row["Image_Metadata_Well"],
                    "Metadata_site": row["Image_Metadata_Site"],
                    "Image_FileName_DNA": tiff_name,
                    "Image_PathName_DNA": str(image_dir),
                }}
            )
    meta = pd.DataFrame(meta_rows)
    ipy_display(Markdown(f"### {{label}} -- `{{condition_col}}`"))
    cdf = CytoDataFrame(
        meta,
        display_options={{
            "render_whole_image": True,
            "width": IMAGE_DISPLAY_PX,
            "height": IMAGE_DISPLAY_PX,
        }},
    )
    # debug=True forces CytoDataFrame's static, base64-embedded table HTML
    # (_generate_jupyter_dataframe_html) instead of its default ipywidgets-
    # based interactive view, which only renders live in a connected
    # kernel and shows up blank in a saved/reopened notebook -- same fix
    # scripts/segmentation_cytodataframe_compare.py already uses.
    ipy_display(HTML(force_readable_table_colors(cdf._repr_html_(debug=True))))


# CytoDataFrame base64-embeds each image directly into its HTML repr at
# render time, so the temp dir (gone once this cell finishes) never needs
# to survive past the `display()` calls below -- the notebook's saved
# output cells are already self-contained.
with tempfile.TemporaryDirectory(prefix="rerx_qc_crop_check_") as tmp_dir:
    image_dir = Path(tmp_dir)
    for label, (experiment, plate) in plates.items():
        flagged = flagged_frames[label]
        condition_cols = [c for c in flagged.columns if c.endswith("_is_outlier")]
        for condition_col in condition_cols:
            render_condition(
                (run_dir, experiment, plate),
                label,
                condition_col,
                flagged,
                condition_cols,
                image_dir,
            )
"""


def notebook_source(
    run_dir: Path,
    plates: dict[str, tuple[str, str]],
    n_samples_per_group: int = 6,
    seed: int = 0,
) -> str:
    """
    Render the jupytext "py:light" QC threshold check notebook source.

    Parameters
    ----------
    run_dir : Path
        Run directory containing ``profiles/cellprofiler/raw/experiment=*
        /plate=*/profiles.parquet`` and ``crops/cells/*.parquet`` (see
        :func:`rerx.cytotable.write_partitioned_profiles` and
        :mod:`rerx.crops`). Embedded as an absolute path so the generated
        notebook works regardless of where it's opened from.
    plates : dict[str, tuple[str, str]]
        Mapping of display label -> (experiment, plate) to load and
        check. Defaults to one HRCE and one VERO plate when called from
        the CLI.
    n_samples_per_group : int
        How many flagged / not-flagged cells to sample (and render) per
        condition per plate.
    seed : int
        Random seed for the samples, so re-running without changing
        inputs reproduces the same crops.

    Returns
    -------
    str
        jupytext "py:light" source text (``# %%`` cell markers).
    """
    plate_labels = ", ".join(plates)
    return _TEMPLATE.format(
        run_dir=Path(run_dir).resolve(),
        plates=plates,
        plate_labels=plate_labels,
        n_samples_per_group=n_samples_per_group,
        seed=seed,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run-dir",
        required=True,
        type=Path,
        help=(
            "Run directory with profiles/cellprofiler/raw/"
            "experiment=*/plate=*/profiles.parquet and crops/cells/*.parquet"
        ),
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(tempfile.gettempdir()) / "qc_threshold_comparison.py",
        help=(
            "Where to write the jupytext py:light notebook script (a "
            "scratch file -- pair/execute it into notebooks/*.ipynb "
            "yourself; see this script's module docstring)."
        ),
    )
    parser.add_argument(
        "--plate",
        action="append",
        default=[],
        metavar="LABEL=EXPERIMENT:PLATE",
        help=(
            "Add a plate to check, e.g. 'HRCE-1 Plate6=HRCE-1:6'. "
            "Repeatable. Defaults to one HRCE-1 and one VERO-1 plate."
        ),
    )
    parser.add_argument(
        "--n-samples-per-group",
        type=int,
        default=6,
        help="How many flagged / not-flagged cells to render per condition per plate.",
    )
    parser.add_argument("--seed", type=int, default=0, help="Random seed for sampling.")
    args = parser.parse_args()

    if args.plate:
        plates: dict[str, tuple[str, str]] = {}
        for spec in args.plate:
            label, _, rest = spec.partition("=")
            experiment, _, plate = rest.partition(":")
            if not (label and experiment and plate):
                raise SystemExit(f"invalid --plate spec: {spec!r}")
            plates[label] = (experiment, plate)
    else:
        plates = {
            "HRCE-1 Plate6": ("HRCE-1", "6"),
            "VERO-1 Plate1": ("VERO-1", "1"),
        }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        notebook_source(
            run_dir=args.run_dir,
            plates=plates,
            n_samples_per_group=args.n_samples_per_group,
            seed=args.seed,
        )
    )
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
