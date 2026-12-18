"""
Draw example crops for the cp-anywhere 0.0.8 retry.

Cyan outlines are nuclei on the DNA channel. Yellow outlines are cells on the
Actin channel. Every column shows the same 256 px crop of one held-out site.

Run with the 0.0.8 environment::

    <venv>/bin/python figure_v007.py --source-root <images> --work-dir <work> \
        --out <folder>
"""

import argparse
from pathlib import Path

import matplotlib as mpl
import numpy as np
from common import load_channels, read_sites
from score_v007 import load_labels

mpl.use("Agg")
import matplotlib.pyplot as plt

CROP = 256
DEFAULT_COLUMNS = [
    ("cp_original", "Original (CellProfiler)"),
    ("cp_jenna", "Jenna (CellProfiler)"),
    ("v7_blind", "0.0.8 blind"),
    ("v7_seeded_blind", "0.0.8 seeded, no reference"),
    ("v7_seeded_fit", "0.0.8 seeded + Jenna labels"),
]


def outline(labels: np.ndarray) -> np.ndarray:
    """Boundary pixels of every object, one pixel thicker for visibility."""
    edge = np.zeros(labels.shape, dtype=bool)
    edge[:-1, :] |= labels[:-1, :] != labels[1:, :]
    edge[:, :-1] |= labels[:, :-1] != labels[:, 1:]
    edge &= labels > 0
    grown = edge.copy()
    grown[1:, :] |= edge[:-1, :]
    grown[:, 1:] |= edge[:, :-1]
    return grown


def densest(labels: np.ndarray, stride: int = 32) -> tuple[int, int]:
    """Top-left corner of the crop that holds the most nuclei."""
    best, where = -1, (0, 0)
    for y in range(0, labels.shape[0] - CROP + 1, stride):
        for x in range(0, labels.shape[1] - CROP + 1, stride):
            count = len(np.unique(labels[y : y + CROP, x : x + CROP])) - 1
            if count > best:
                best, where = count, (y, x)
    return where


def paint(base: np.ndarray, edge: np.ndarray, color: tuple[float, float, float]):  # noqa: ANN201
    """Gray image with colored outline pixels."""
    gray = np.clip(base / max(float(np.percentile(base, 99.5)), 1e-6), 0, 1)
    rgb = np.stack([gray] * 3, axis=-1)
    rgb[edge] = color
    return rgb


def site_figure(  # noqa: PLR0913
    work: Path,
    source_root: Path,
    row: dict[str, str],
    columns: list[tuple[str, str]],
    path: Path,
    *,
    reference: str = "cp_jenna",
) -> None:
    """Draw one site: nuclei outlines on DNA over cell outlines on Actin."""
    images = load_channels(source_root, row)
    dna = images["DNA"].astype(np.float32) / 255.0
    actin = images["Actin"].astype(np.float32) / 255.0
    labels = {m: load_labels(work, m, row) for m, _ in columns}
    y, x = densest(labels[reference]["nuclei"])
    window = (slice(y, y + CROP), slice(x, x + CROP))
    fig, axes = plt.subplots(2, len(columns), figsize=(16, 7.6), dpi=100)
    fig.patch.set_facecolor("#0f1115")
    for col, (method, title) in enumerate(columns):
        nuclei = labels[method]["nuclei"]
        cells = labels[method]["cells"]
        n_nuclei = len(np.unique(nuclei)) - 1
        n_cells = len(np.unique(cells)) - 1
        axes[0, col].imshow(paint(dna, outline(nuclei), (0.0, 1.0, 1.0))[window])
        axes[1, col].imshow(paint(actin, outline(cells), (1.0, 0.9, 0.0))[window])
        axes[0, col].set_title(
            f"{title}\nnuclei {n_nuclei}", fontsize=9, color="#e3e5e8"
        )
        axes[1, col].set_title(f"cells {n_cells}", fontsize=9, color="#e3e5e8")
    for ax in axes.ravel():
        ax.axis("off")
    condition = row["disease_condition"]
    fig.suptitle(
        f"{row['site_id']} ({condition}), {CROP} px crop of the densest area",
        color="#e3e5e8",
    )
    fig.tight_layout(rect=(0, 0, 1, 0.95), h_pad=2.2)
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)


def main() -> None:
    """Write one figure per chosen site."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--sites", type=Path, default=Path(__file__).parent / "sites.csv"
    )
    parser.add_argument("--site-ids", nargs="*", default=None)
    parser.add_argument(
        "--columns",
        nargs="*",
        default=None,
        help="method=Title pairs; default is the five-column set above",
    )
    args = parser.parse_args()
    columns = (
        [tuple(c.split("=", 1)) for c in args.columns]
        if args.columns
        else DEFAULT_COLUMNS
    )
    args.out.mkdir(parents=True, exist_ok=True)
    sites = {r["site_id"]: r for r in read_sites(args.sites)}
    for site_id in args.site_ids or []:
        path = args.out / f"v007_{site_id}.png"
        site_figure(args.work_dir, args.source_root, sites[site_id], columns, path)
        print(path)


if __name__ == "__main__":
    main()
