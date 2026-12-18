"""
Build the static HTML report that compares segmentation settings.

Everything on the page comes from the label images and summaries written by
``run_cellprofiler.py`` and ``run_cpanywhere.py``. Nothing is typed by hand
except the explanatory prose, and the prose is checked against the data with
assertions so the build fails if a sentence stops being true.

Run it with a cp-anywhere environment (it needs numpy, tifffile, matplotlib)::

    cd <cp-anywhere> && env -u CONDA_PREFIX uv run --no-sync python \
        <this file> --source-root <images> --work-dir <work dir> --out <report dir>
"""

import argparse
import difflib
import html
import json
import re
import shutil
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

import analysis
import cp_anywhere as cp
import figure_v007
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from common import (
    HERE,
    REFERENCE_PIPELINE,
    load_channels,
    read_cellpose_counts,
    read_sites,
)
from report_text import narrative
from report_v007 import sections
from score_plate25 import COUNTS_CSV, score_methods, summarize

REPO_URL = "https://github.com/WayScience/RxRx19a-reanalysis"
PR_URL = f"{REPO_URL}/pull/18"
PIXEL_UM = 0.65

LABELS = {
    "cp_jenna": "CellProfiler, Jenna's config (reference)",
    "cp_original": "CellProfiler, original config",
    "replay_jenna": "cp-anywhere replay of Jenna's config",
    "replay_original": "cp-anywhere replay of original config",
    "ablate_declump_shape": "Original + Shape declumping",
    "ablate_correction_1_5": "Original + threshold correction 1.5",
    "ablate_floor_0_038": "Original + threshold floor 0.038",
    "ablate_cells_watershed_gradient": "Original + cells by Watershed - Gradient (log)",
    "autoseg": "autosegment.auto, size-aware (default)",
    "autoseg_size_off": "autosegment.auto, object_size=off",
    "guided_shipped": "autoseg knobs tuned to Jenna's output",
    "ladder_n1_border": "+ drop border-touching nuclei",
    "ladder_n2_size": "+ 12-60 px size limits",
    "ladder_c0_shipped": "propagation, shipped ranges",
    "ladder_c1_wide": "propagation, wider ranges",
    "v7_replay_original": "0.0.8 replay of the original file",
    "v7_replay_jenna": "0.0.8 replay of Jenna's file",
    "v7_blind": "0.0.8 blind",
    "v7_blind_policy": "0.0.8 blind, with her border and size rules",
    "v7_fit": "0.0.8 fit to her labels, with her rules",
    "v7_seeded_blind": "0.0.8 seeded from the original file, no labels",
    "v7_seeded_fit": "0.0.8 seeded from the original file, fit to her labels",
    "cp_v7_seeded_fit": "Real CellProfiler running that exported file",
    "cp_original_otsu": "Real CellProfiler, original with Otsu (control)",
    "p25_transfer_blind": "0.0.8 blind",
    "p25_transfer_blind_policy": "0.0.8 blind, with her border and size rules",
    "p25_transfer_fit": "0.0.8 fit to her labels, with her rules",
    "p25_transfer_seeded_blind": "0.0.8 seeded, no labels",
    "p25_transfer_seeded_fit": "0.0.8 seeded, fit to her labels (same settings, in cp-anywhere)",
    "p25_all_blind": "0.0.8 blind",
    "p25_all_seeded_blind": "0.0.8 seeded, no labels",
    "p25_all_seeded_fit": "0.0.8 seeded, fit to her labels",
}
V7_METHODS = [
    "v7_replay_original",
    "v7_replay_jenna",
    "v7_blind",
    "v7_blind_policy",
    "v7_fit",
    "v7_seeded_blind",
    "v7_seeded_fit",
    "cp_v7_seeded_fit",
]
P25_METHODS = [
    "cp_original_otsu",
    "cp_original",
    "cp_jenna",
    "cp_v7_seeded_fit",
    "p25_transfer_blind",
    "p25_transfer_blind_policy",
    "p25_transfer_fit",
    "p25_transfer_seeded_blind",
    "p25_transfer_seeded_fit",
    "p25_all_blind",
    "p25_all_seeded_blind",
    "p25_all_seeded_fit",
]
GROUPS = [
    ("Real CellProfiler 4.2.8", ["cp_jenna", "cp_original"]),
    ("cp-anywhere replaying the cppipe files", ["replay_jenna", "replay_original"]),
    (
        "cp-anywhere replay of the original, one of Jenna's edits at a time",
        [
            "ablate_declump_shape",
            "ablate_correction_1_5",
            "ablate_floor_0_038",
            "ablate_cells_watershed_gradient",
        ],
    ),
    (
        "cp-anywhere autosegment, earlier version",
        ["autoseg_size_off", "autoseg", "guided_shipped"],
    ),
]
ALL_METHODS = (
    [m for _, ms in GROUPS for m in ms]
    + V7_METHODS
    + [
        "ladder_n1_border",
        "ladder_n2_size",
        "ladder_c0_shipped",
        "ladder_c1_wide",
    ]
)
COLORS = {
    "cp_jenna": "#e8e8e8",
    "cp_original": "#f2a65a",
    "autoseg": "#ff6b81",
    "autoseg_size_off": "#b57edc",
    "guided_shipped": "#4ecdc4",
    "replay_jenna": "#8ecae6",
    "v7_blind": "#ffd166",
    "v7_seeded_blind": "#06d6a0",
    "v7_seeded_fit": "#118ab2",
    "cp_original_otsu": "#ef476f",
    "p25_transfer_blind": "#ffd166",
    "p25_all_blind": "#06d6a0",
}
OUTLINE = {"nuclei": (0.2, 0.9, 1.0), "cells": (1.0, 0.85, 0.2)}
EXAMPLE_COLUMNS = [
    "cp_jenna",
    "cp_original",
    "replay_jenna",
    "autoseg",
    "guided_shipped",
]

CSS = """
:root { color-scheme: dark; }
body { background:#0f1115; color:#e3e5e8; font:17px/1.6 system-ui,sans-serif;
  margin:0; text-align:left; }
main { max-width:1080px; margin:0 auto; padding:48px 24px 96px; }
h1 { font-size:2rem; line-height:1.25; margin:0 0 1rem; }
h1 a, a { color:#8ecae6; }
h2 { font-size:1.4rem; margin:0 0 1rem; }
h3 { font-size:1.1rem; margin:1.5rem 0 .5rem; }
section { margin-top:56px; }
p, li { max-width:70ch; }
.box { border-left:3px solid #4ecdc4; padding:.2rem 1.2rem; background:#151922; }
table { border-collapse:collapse; width:100%; font-size:.92rem; margin:1rem 0; }
th, td { padding:.45rem .6rem; border-bottom:1px solid #2a2f3a; text-align:left; }
td.num, th.num { text-align:right; font-variant-numeric:tabular-nums; }
tr.group td { color:#9aa3b2; padding-top:1.2rem; font-size:.85rem; }
tr.ref td { color:#ffffff; font-weight:600; }
figure { margin:1.5rem 0; }
figure img { max-width:100%; height:auto; border:1px solid #2a2f3a; }
figcaption { color:#aab2c0; font-size:.9rem; max-width:80ch; margin-top:.5rem; }
code { background:#1a1f2b; padding:.05rem .3rem; border-radius:3px; overflow-wrap:anywhere; }
p, li, figcaption { overflow-wrap:anywhere; }
footer { margin-top:72px; color:#9aa3b2; font-size:.9rem; }
@media (max-width:640px) { table { display:block; overflow-x:auto; } }
"""


def esc(value: object) -> str:
    """HTML-escape any value."""
    return html.escape(str(value))


# ------------------------------------------------------------------ settings


def module_changes(original: str, updated: str) -> list[tuple[str, str, str, str]]:
    """Setting lines that differ between two cppipe files, per Identify module."""

    def blocks(text: str) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for block in re.split(r"(?m)^(?=[A-Za-z]+:\[module_num:)", text):
            match = re.match(r"([A-Za-z]+):\[module_num:", block)
            if match and match[1].startswith("Identify"):
                out[match[1]] = [
                    line.strip() for line in block.splitlines()[1:] if line.strip()
                ]
        return out

    a, b = blocks(original), blocks(updated)
    rows = []
    for module in a:
        matcher = difflib.SequenceMatcher(a=a[module], b=b[module], autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "replace" and (i2 - i1) == (j2 - j1):
                for old, new in zip(a[module][i1:i2], b[module][j1:j2], strict=True):
                    key, _, old_value = old.partition(":")
                    rows.append((module, key, old_value, new.partition(":")[2]))
            elif tag != "equal":
                raise ValueError(f"unexpected {tag} edit in {module}")
    return rows


# ------------------------------------------------------------------- figures


def contrast(image: np.ndarray) -> np.ndarray:
    """Stretch a grayscale image to 0-1 with a mild gamma for display."""
    lo, hi = np.percentile(image, [1, 99.7])
    return np.clip((image.astype(float) - lo) / max(hi - lo, 1e-6), 0, 1) ** 0.7


def outline(labels: np.ndarray) -> np.ndarray:
    """Inner object boundary as a boolean mask."""
    padded = np.pad(labels, 1, mode="edge")
    edge = (
        (labels != padded[1:-1, 2:])
        | (labels != padded[2:, 1:-1])
        | (labels != padded[1:-1, :-2])
        | (labels != padded[:-2, 1:-1])
    )
    return edge & (labels > 0)


def thicken(mask: np.ndarray) -> np.ndarray:
    """Grow a boolean mask by one pixel so thin outlines stay visible."""
    grown = mask.copy()
    grown[1:, :] |= mask[:-1, :]
    grown[:-1, :] |= mask[1:, :]
    grown[:, 1:] |= mask[:, :-1]
    grown[:, :-1] |= mask[:, 1:]
    return grown


CROP = 256


def dense_window(
    labels: np.ndarray, size: int = CROP, stride: int = 32
) -> tuple[int, int]:
    """Top-left corner of the window holding the most reference nuclei."""
    best, best_xy = -1, (0, 0)
    for y in range(0, labels.shape[0] - size + 1, stride):
        for x in range(0, labels.shape[1] - size + 1, stride):
            n = len(np.unique(labels[y : y + size, x : x + size])) - 1
            if n > best:
                best, best_xy = n, (y, x)
    return best_xy


def example_figure(work, sites, site_id, images, path) -> None:  # noqa: ANN001
    """Two rows (nuclei on DNA, cells on Actin) by five methods for one site."""
    row = next(r for r in sites if r["site_id"] == site_id)
    labels = {m: analysis.load_labels(work, m, row) for m in EXAMPLE_COLUMNS}
    y, x = dense_window(labels["cp_jenna"]["nuclei"])
    window = (slice(y, y + CROP), slice(x, x + CROP))
    fig, axes = plt.subplots(2, len(EXAMPLE_COLUMNS), figsize=(16, 7.6), dpi=130)
    fig.patch.set_facecolor("#0f1115")
    for col, method in enumerate(EXAMPLE_COLUMNS):
        for r, (key, channel) in enumerate((("nuclei", "DNA"), ("cells", "Actin"))):
            ax = axes[r, col]
            base = contrast(images[channel])[window]
            rgb = np.stack([base] * 3, axis=-1)
            edge = thicken(outline(labels[method][key]))[window]
            rgb[edge] = OUTLINE[key]
            ax.imshow(rgb, interpolation="nearest")
            ax.set_xticks([])
            ax.set_yticks([])
            n_site = analysis.count_objects(labels[method][key])
            ax.set_title(
                f"{key} n={n_site}" if r else f"{LABELS[method]}\n{key} n={n_site}",
                color="#e3e5e8",
                fontsize=8.5,
            )
            for spine in ax.spines.values():
                spine.set_color("#2a2f3a")
    fig.suptitle(
        f"{site_id} ({row['disease_condition']}): {CROP} px crop of the densest area; "
        "counts are for the whole 1024 px site",
        color="#aab2c0",
        fontsize=10,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.95), h_pad=2.2)
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)


def style_axes(fig, ax) -> None:  # noqa: ANN001
    """Dark theme shared by the static figures."""
    fig.patch.set_facecolor("#0f1115")
    ax.set_facecolor("#0f1115")
    ax.tick_params(colors="#aab2c0")
    for spine in ax.spines.values():
        spine.set_color("#2a2f3a")


def count_figure(scores, key, path) -> None:  # noqa: ANN001
    """Per-site object counts for the main methods (static figure)."""
    methods = [
        "cp_jenna",
        "cp_original",
        "autoseg",
        "v7_blind",
        "v7_seeded_blind",
        "v7_seeded_fit",
    ]
    sites = scores["sites"]
    x = np.arange(len(sites))
    width = 0.8 / len(methods)
    fig, ax = plt.subplots(figsize=(15, 4.6), dpi=100)
    style_axes(fig, ax)
    for i, method in enumerate(methods):
        values = [r[f"{key}_count"] for r in scores["methods"][method]]
        ax.bar(
            x + (i - (len(methods) - 1) / 2) * width,
            values,
            width,
            label=LABELS[method],
            color=COLORS[method],
        )
    ax.set_xticks(x)
    ax.set_xticklabels(
        [s["site_id"].replace("_", "\n", 1) for s in sites],
        rotation=0,
        fontsize=6.5,
        color="#aab2c0",
    )
    ax.set_ylabel(f"{key} per site", color="#aab2c0")
    ax.legend(
        facecolor="#151922",
        edgecolor="#2a2f3a",
        labelcolor="#e3e5e8",
        fontsize=8,
        ncols=2,
    )
    fig.tight_layout()
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)


def plate25_figure(p25, path) -> None:  # noqa: ANN001
    """Nuclei per Plate 25 site against the Cellpose count (static figure)."""
    methods = [
        ("cp_original_otsu", "#ef476f"),
        ("cp_original", "#f2a65a"),
        ("cp_jenna", "#e8e8e8"),
        ("cp_v7_seeded_fit", "#118ab2"),
        ("p25_transfer_blind", "#ffd166"),
        ("p25_all_blind", "#06d6a0"),
    ]
    rows = p25["cp_jenna"]
    x = np.arange(len(rows))
    fig, ax = plt.subplots(figsize=(15, 4.8), dpi=100)
    style_axes(fig, ax)
    for i, row in enumerate(rows):
        if row["dim"]:
            ax.axvspan(i - 0.5, i + 0.5, color="#1c2230", zorder=0)
    ax.plot(
        x,
        [r["cellpose"] for r in rows],
        color="#ffffff",
        marker="_",
        markersize=14,
        linestyle="none",
        label="Cellpose (reference count)",
    )
    for method, color in methods:
        ax.plot(
            x,
            [r["nuclei"] for r in p25[method]],
            color=color,
            marker="o",
            markersize=4,
            linestyle="none",
            label=LABELS[method]
            if method != "p25_all_blind"
            else "0.0.8 blind, Plate 25 in the search",
        )
    ax.set_xticks(x)
    ax.set_xticklabels(
        [f"{r['well']}\ns{r['site']}" for r in rows], fontsize=7, color="#aab2c0"
    )
    ax.set_ylabel("nuclei per site", color="#aab2c0")
    ax.set_title(
        "Plate 25. The shaded wells (AA08, E08) are the dim ones.",
        color="#e3e5e8",
        fontsize=10,
        loc="left",
    )
    ax.legend(
        facecolor="#151922",
        edgecolor="#2a2f3a",
        labelcolor="#e3e5e8",
        fontsize=8,
        ncols=2,
    )
    fig.tight_layout()
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)


# -------------------------------------------------------------------- tables


def fmt(value: float, digits: int = 0, sign: bool = False) -> str:
    """Format a number for a table cell."""
    return f"{value:+.{digits}f}" if sign else f"{value:.{digits}f}"


def results_table(scores, methods_by_group, split=None) -> str:  # noqa: ANN001
    """Main comparison table (all sites unless ``split`` is given)."""
    head = (
        "<tr><th>Method</th>"
        "<th class=num>Nuclei<br>mean</th><th class=num>vs ref</th>"
        "<th class=num>F1</th><th class=num>Dice</th>"
        "<th class=num>Cells<br>mean</th><th class=num>vs ref</th>"
        "<th class=num>F1</th><th class=num>Dice</th>"
        "<th class=num>Cell area<br>median px</th></tr>"
    )
    rows = [head]
    for group, methods in methods_by_group:
        rows.append(f"<tr class=group><td colspan=10>{esc(group)}</td></tr>")
        for method in methods:
            a = analysis.aggregate(scores, method, split)
            css = " class=ref" if method == analysis.REFERENCE else ""
            rows.append(
                f"<tr{css}><td>{esc(LABELS[method])}</td>"
                f"<td class=num>{fmt(a['nuclei_mean_count'], 1)}</td>"
                f"<td class=num>{fmt(a['nuclei_signed_pct'], 1, True)}%</td>"
                f"<td class=num>{fmt(a['nuclei_f1'], 2)}</td>"
                f"<td class=num>{fmt(a['nuclei_dice'], 2)}</td>"
                f"<td class=num>{fmt(a['cells_mean_count'], 1)}</td>"
                f"<td class=num>{fmt(a['cells_signed_pct'], 1, True)}%</td>"
                f"<td class=num>{fmt(a['cells_f1'], 2)}</td>"
                f"<td class=num>{fmt(a['cells_dice'], 2)}</td>"
                f"<td class=num>{fmt(a['cells_median_area'], 0)}</td></tr>"
            )
    return f"<table>{''.join(rows)}</table>"


def ladder_table(scores, steps, compartment) -> str:  # noqa: ANN001
    """One capability ladder: a row per rung for one compartment."""
    rows = [
        "<tr><th>Rung</th><th class=num>Mean count</th><th class=num>vs ref</th>"
        "<th class=num>F1</th><th class=num>Dice</th><th class=num>Median area px</th></tr>"
    ]
    for label, method in steps:
        a = analysis.aggregate(scores, method)
        rows.append(
            f"<tr><td>{esc(label)}</td>"
            f"<td class=num>{fmt(a[f'{compartment}_mean_count'], 1)}</td>"
            f"<td class=num>{fmt(a[f'{compartment}_signed_pct'], 1, True)}%</td>"
            f"<td class=num>{fmt(a[f'{compartment}_f1'], 2)}</td>"
            f"<td class=num>{fmt(a[f'{compartment}_dice'], 2)}</td>"
            f"<td class=num>{fmt(a[f'{compartment}_median_area'], 0)}</td></tr>"
        )
    return f"<table>{''.join(rows)}</table>"


def split_table(scores, methods) -> str:  # noqa: ANN001
    """Tuning versus held-out plates for methods that were tuned."""
    rows = [
        "<tr><th>Method</th><th>Sites</th><th class=num>Nuclei vs ref</th>"
        "<th class=num>Nuclei F1</th><th class=num>Cells vs ref</th>"
        "<th class=num>Cells F1</th></tr>"
    ]
    for method in methods:
        for split in ("tuning", "held-out"):
            a = analysis.aggregate(scores, method, split)
            rows.append(
                f"<tr><td>{esc(LABELS[method])}</td><td>{split} ({a['n_sites']})</td>"
                f"<td class=num>{fmt(a['nuclei_signed_pct'], 1, True)}%</td>"
                f"<td class=num>{fmt(a['nuclei_f1'], 2)}</td>"
                f"<td class=num>{fmt(a['cells_signed_pct'], 1, True)}%</td>"
                f"<td class=num>{fmt(a['cells_f1'], 2)}</td></tr>"
            )
    return f"<table>{''.join(rows)}</table>"


def changes_table(changes) -> str:  # noqa: ANN001
    """Jenna's setting changes as a table."""
    rows = ["<tr><th>Module</th><th>Setting</th><th>Original</th><th>Jenna</th></tr>"]
    for module, key, old, new in changes:
        if key.startswith("notes"):
            continue
        rows.append(
            f"<tr><td>{esc(module)}</td><td>{esc(key)}</td>"
            f"<td><code>{esc(old)}</code></td><td><code>{esc(new)}</code></td></tr>"
        )
    return f"<table>{''.join(rows)}</table>"


def locate(repo: Path, relative: str, needle: str, after: str | None = None) -> str:
    """``path:line`` of the first line containing ``needle`` (asserts it exists).

    With ``after``, the search starts at the first line that contains ``after``.
    """
    lines = (repo / relative).read_text().splitlines()
    start = 0
    if after is not None:
        start = next(i for i, line in enumerate(lines) if after in line)
    for number, line in enumerate(lines[start:], start + 1):
        if needle in line:
            return f"{relative}:{number}"
    raise AssertionError(f"{needle!r} not found in {relative}")


def package_sources() -> dict[str, str]:
    """Where the installed cp-anywhere handles each capability."""
    package = Path(cp.__file__).resolve().parent
    repo, auto = package.parent, "cp_anywhere/autosegment.py"
    return {
        "space": locate(repo, auto, '"cells_method": ('),
        "threshold": locate(repo, auto, '"nuclei_threshold": ("otsu"'),
        "correction": locate(
            repo, auto, '"nuclei_threshold_correction_factor": (0.7, 1.6)'
        ),
        "border": locate(repo, auto, "nuclei_exclude_border: bool", after="def auto("),
        "size": locate(repo, auto, "nuclei_size_range_px: tuple", after="def auto("),
        "reference": locate(
            repo, auto, "reference: ReferenceLabels", after="def auto("
        ),
        "seed": locate(repo, auto, "seed_cppipe: str", after="def auto("),
        "score": locate(repo, auto, "def _score_trial("),
        "quality": locate(
            repo,
            "cp_anywhere/cppipe.py",
            "One `Select a thresholding method` group of `MeasureImageQuality`",
        ),
    }


def read_json(path: Path) -> dict:
    """Load one saved result file."""
    return json.loads(path.read_text())


# ---------------------------------------------------------------------- main


def main() -> None:  # noqa: PLR0915
    """Score every variant, draw figures, and write the page."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sites", type=Path, default=HERE / "sites.csv")
    args = parser.parse_args()

    work, out = args.work_dir, args.out
    (out / "figures").mkdir(parents=True, exist_ok=True)
    sites = read_sites(args.sites)
    sites25 = read_sites(HERE / "sites_plate25.csv")
    summary = read_json(work / "cpanywhere_summary.json")
    summary7 = read_json(work / "cpanywhere_v007_summary.json")
    summary25 = read_json(work / "plate25_v007_summary.json")
    probe = read_json(work / "plate25_floor_probe.json")["steps"]
    stability = read_json(work / "stability_v007.json")
    trials = read_json(work / "stability_trials_v007.json")
    assert summary7["cp_anywhere_version"] == version("cp-anywhere")
    scores = analysis.score_all(work, args.sites, ALL_METHODS, args.source_root)
    p25 = score_methods(args.source_root, work, P25_METHODS)
    p25_stats = {m: summarize(rows) for m, rows in p25.items()}
    cellpose = read_cellpose_counts(COUNTS_CSV)
    well_sums: dict[str, int] = {}
    for (well, _), n in cellpose.items():
        well_sums[well] = well_sums.get(well, 0) + n
    public7 = json.loads(json.dumps(summary7))
    for item in public7["variants"].values():
        if "written_cppipe" in item:
            item["written_cppipe"] = Path(item["written_cppipe"]).name
    (out / "results.json").write_text(
        json.dumps(
            {
                "scores": scores,
                "summary": summary,
                "summary_v007": public7,
                "plate25": p25,
                "plate25_summary": {m: p25_stats[m] for m in p25_stats},
                "floor_probe": probe,
                "stability": stability,
                "stability_trials": trials,
            },
            indent=1,
        )
        + "\n"
    )

    orig_text = (HERE.parent.parent / "pipelines" / "rxrx19a.cppipe").read_text()
    jenna_text = REFERENCE_PIPELINE.read_text()
    v7_text = (work / "pipelines" / "v7_seeded_fit.cppipe").read_text()
    changes = module_changes(orig_text, jenna_text)
    changes_v7 = module_changes(orig_text, v7_text)

    count_figure(scores, "nuclei", out / "figures" / "counts_nuclei.png")
    count_figure(scores, "cells", out / "figures" / "counts_cells.png")
    plate25_figure(p25, out / "figures" / "plate25_counts.png")

    # Example sites: held-out Mock, held-out Active, and the densest held-out site.
    held = [s for s in scores["sites"] if s["split"] == "held-out"]
    ref_counts = {
        r["site_id"]: r["nuclei_ref_count"]
        for r in scores["methods"][analysis.REFERENCE]
    }
    mock = [s for s in held if s["condition"] == "Mock"]
    active = [s for s in held if s["condition"] != "Mock"]

    def median_pick(group: list[dict]) -> dict:
        ordered = sorted(group, key=lambda s: ref_counts[s["site_id"]])
        return ordered[len(group) // 2]

    chosen = [median_pick(mock)["site_id"], median_pick(active)["site_id"]]
    chosen.append(max(held, key=lambda s: ref_counts[s["site_id"]])["site_id"])
    chosen = list(dict.fromkeys(chosen))
    v7_columns = [
        ("cp_jenna", "Jenna (CellProfiler)"),
        ("cp_original", "Original (CellProfiler)"),
        ("v7_blind", "0.0.8 blind"),
        ("v7_seeded_blind", "0.0.8 seeded, no labels"),
        ("cp_v7_seeded_fit", "0.0.8 seeded + labels (CellProfiler)"),
    ]
    for site_id in chosen:
        row = next(r for r in sites if r["site_id"] == site_id)
        example_figure(
            work,
            sites,
            site_id,
            load_channels(args.source_root, row),
            out / "figures" / f"example_{site_id}.png",
        )
        figure_v007.site_figure(
            work,
            args.source_root,
            row,
            v7_columns,
            out / "figures" / f"v7_example_{site_id}.png",
        )

    # Plate 25 example: the dim-well site where blind autoseg is furthest off.
    # The rule is fixed here, before anyone looks at the picture.
    worst = max(
        (r for r in p25["p25_transfer_blind"] if r["dim"]),
        key=lambda r: abs(r["signed_pct"]),
    )
    row25 = next(r for r in sites25 if r["site_id"] == worst["site_id"])
    figure_v007.site_figure(
        work,
        args.source_root,
        row25,
        [
            ("cp_original_otsu", "Original + Otsu (CellProfiler)"),
            ("cp_original", "Original (CellProfiler)"),
            ("cp_jenna", "Jenna (CellProfiler)"),
            ("cp_v7_seeded_fit", "0.0.8 seeded + labels (CellProfiler)"),
            ("p25_transfer_blind", "0.0.8 blind, not tuned on Plate 25"),
        ],
        out / "figures" / "plate25_example.png",
    )

    for name in ("autoseg", "autoseg_size_off"):
        shutil.copy(work / f"{name}_report.html", out / f"{name}_report.html")
    native_report = f"cp-anywhere-{version('cp-anywhere')}-autosegment-seeded-fit.html"
    shutil.copy(work / native_report, out / native_report)
    shutil.copy(
        work / "pipelines" / "v7_seeded_fit.cppipe", out / "v7_seeded_fit.cppipe"
    )

    sources = package_sources()
    text = narrative(scores, summary, changes, LABELS, p25_stats)
    text7 = sections(
        scores=scores,
        summary=summary7,
        stability=stability,
        trials=trials,
        p25=p25,
        p25_stats=p25_stats,
        p25_summary=summary25,
        probe=probe,
        changes_jenna=changes,
        changes_v7=changes_v7,
        v7_cppipe=v7_text,
        sources=sources,
        labels=LABELS,
        cellpose_well_sums=well_sums,
    )

    figure_blocks = "".join(
        f'<figure><img src="figures/example_{esc(s)}.png" alt="Outlines for {esc(s)}">'
        f"<figcaption>{esc(s)}: top row nuclei outlines on the DNA channel, bottom row "
        "cell outlines on the Actin channel. Earlier cp-anywhere version. Static crops from the real images.</figcaption></figure>"
        for s in chosen
    )
    v7_figure_blocks = "".join(
        f'<figure><img src="figures/v7_example_{esc(s)}.png" alt="0.0.8 outlines for {esc(s)}">'
        f"<figcaption>{esc(s)}: the same crop for Jenna's file, the original file, and three 0.0.8 results. "
        "Static crops from the real images.</figcaption></figure>"
        for s in chosen
    )
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Segmentation: Jenna's settings and cp-anywhere autoseg</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>{CSS}</style></head><body><main>
<h1><a href="{REPO_URL}">RxRx19a reanalysis</a>: Jenna's segmentation settings, and how close cp-anywhere autoseg gets</h1>
{text["intro"]}
<section><h2>What Jenna changed</h2>{text["changes_intro"]}{changes_table(changes)}{text["changes_outro"]}</section>
<section><h2>Results on {len(sites)} sites</h2>{text["results_intro"]}
{results_table(scores, GROUPS)}{text["results_outro"]}
<figure><img src="figures/counts_nuclei.png" alt="Nuclei per site"><figcaption>Nuclei per site, for the earlier autoseg and for 0.0.8. Static figure; sites are grouped by plate.</figcaption></figure>
<figure><img src="figures/counts_cells.png" alt="Cells per site"><figcaption>Cells per site. Static figure.</figcaption></figure>
</section>
<section><h2>Which of Jenna's edits moves the counts</h2>{text["ablation"]}</section>
<section><h2>Example images, earlier autoseg</h2>{text["examples_intro"]}{figure_blocks}</section>
<section><h2>How close the earlier autoseg gets</h2>{text["ladders"]}
<h3>Tuned versus held-out plates</h3>{split_table(scores, ["autoseg", "autoseg_size_off", "guided_shipped", "replay_jenna"])}{text["split_note"]}</section>
<section><h2>What cp-anywhere 0.0.8 added</h2>{text7["gaps"]}</section>
<section><h2>cp-anywhere 0.0.8 on the same {len(sites)} sites</h2>{text7["retry"]}
<p><a href="{native_report}">Built-in cp-anywhere 0.0.8 AutoSegment report</a> for the seeded search that fit the reference masks. This is separate from the ReRx comparison.</p>
<h3>Example images</h3>
<p>These are the same three held-out sites as before. I looked at all three by eye.
In each, the seeded and fit column looks like Jenna's column in both rows.
Blind cell outlines break into many small pieces in each.
At this scale the nuclei outlines look alike across columns, so the median area and the fringe in the table carry the size difference.</p>
{v7_figure_blocks}</section>
<section><h2>Plate 25: do the dim wells still break?</h2>{text7["plate25"]}
<figure><img src="figures/plate25_counts.png" alt="Nuclei per Plate 25 site"><figcaption>Nuclei per site against the Cellpose count. Static figure.</figcaption></figure>
<figure><img src="figures/plate25_example.png" alt="Dim-well example"><figcaption>{esc(worst["site_id"])}: a dim-well site, chosen as the one where blind autoseg is furthest from the Cellpose count. Static crops from the real images.</figcaption></figure>
</section>
<section><h2>What to do next</h2>{text7["next"]}</section>
<section><h2>Method and caveats</h2>{text["method"]}{text7["method7"]}<p>The exported pipeline file is <a href="v7_seeded_fit.cppipe">v7_seeded_fit.cppipe</a>.</p></section>
<footer>{text["footer"]}</footer>
</main></body></html>"""
    (out / "index.html").write_text(page + "\n")
    print("wrote", out / "index.html", datetime.now(UTC).isoformat(timespec="seconds"))


if __name__ == "__main__":
    main()
