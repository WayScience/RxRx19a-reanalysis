"""Shared helpers for the segmentation comparison scripts."""

import csv
import re
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REFERENCE_PIPELINE = HERE.parent.parent / "pipelines" / "rxrx19a_updated.cppipe"
CHANNEL_NAMES = {1: "DNA", 2: "ConA", 3: "Actin", 4: "RNA", 5: "Golgi"}
_MODULE_HEADER = re.compile(r"^(?P<name>[A-Za-z]+):\[module_num:\d+\|.*enabled:True")
_INPUT_MODULES = ("Images", "Metadata", "NamesAndTypes", "Groups")


def _disable_except(text: str, keep) -> str:  # noqa: ANN001
    out = []
    for line in text.splitlines(keepends=True):
        match = _MODULE_HEADER.match(line)
        if match and not keep(match["name"]):
            out.append(line.replace("enabled:True", "enabled:False"))
        else:
            out.append(line)
    return "".join(out)


def segmentation_only(text: str) -> str:
    """Keep input handling, Identify*, mask conversion and mask saving."""
    return _disable_except(
        text,
        lambda n: (
            n.startswith(_INPUT_MODULES)
            or n.startswith("Identify")
            or n in {"ConvertObjectsToImage", "SaveImages"}
        ),
    )


def identify_only(text: str) -> str:
    """Keep only input handling and Identify* (what cp-anywhere replays)."""
    return _disable_except(
        text, lambda n: n.startswith(_INPUT_MODULES) or n.startswith("Identify")
    )


def low_resolution_maxima_off(text: str) -> str:
    """Set "lower-resolution image to find local maxima" to No.

    cp-anywhere does not implement that option yet and refuses to import it
    as Yes, so its replay copies of the pipelines need it off. The real
    CellProfiler runs keep the original Yes.
    """
    return text.replace(
        "Speed up by using lower-resolution image to find local maxima?:Yes",
        "Speed up by using lower-resolution image to find local maxima?:No",
    )


def read_sites(path: Path) -> list[dict[str, str]]:
    """Read ``sites.csv`` rows and add a stable ``site_id``."""
    with path.open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    for r in rows:
        r["site_id"] = f"{r['experiment']}_P{r['plate']}_{r['well']}_s{r['site']}"
    return rows


def load_channels(source_root: Path, row: dict[str, str]) -> dict[str, np.ndarray]:
    """Load the five uint8 channel PNGs of one site, keyed by channel name."""
    from PIL import Image

    folder = source_root / row["experiment"] / f"Plate{row['plate']}"
    return {
        name: np.asarray(
            Image.open(folder / f"{row['well']}_s{row['site']}_w{channel}.png")
        )
        for channel, name in CHANNEL_NAMES.items()
    }


def read_cellpose_counts(path: Path) -> dict[tuple[str, int], int]:
    """Cellpose nuclei counts by ``(well, site)`` from the counts CSV file."""
    with path.open(newline="") as handle:
        return {
            (r["well"], int(r["site"])): int(r["n_cellpose"])
            for r in csv.DictReader(handle)
        }


def count_objects(labels: np.ndarray) -> int:
    """Number of distinct non-zero labels."""
    return len(np.unique(labels[labels > 0]))


def foreground_dice(reference: np.ndarray, candidate: np.ndarray) -> float:
    """Dice overlap of the two foreground masks (ignores how objects split)."""
    a, b = reference > 0, candidate > 0
    total = a.sum() + b.sum()
    return float(2 * (a & b).sum() / total) if total else 1.0


def median_area(labels: np.ndarray) -> float:
    """Median object area in pixels (0.0 when there are no objects)."""
    areas = np.unique(labels[labels > 0], return_counts=True)[1]
    return float(np.median(areas)) if areas.size else 0.0


def match_f1(reference: np.ndarray, candidate: np.ndarray, iou: float = 0.5) -> dict:
    """One-to-one object matching at an IoU threshold (numpy only)."""
    ref = reference.astype(np.int64).ravel()
    cand = candidate.astype(np.int64).ravel()
    both = (ref > 0) & (cand > 0)
    n_ref = count_objects(reference)
    n_cand = count_objects(candidate)
    if not both.any():
        return {
            "tp": 0,
            "fp": n_cand,
            "fn": n_ref,
            "f1": 0.0,
            "n_ref": n_ref,
            "n_cand": n_cand,
        }
    pairs, inter = np.unique(
        np.stack([ref[both], cand[both]]), axis=1, return_counts=True
    )
    ref_ids, ref_area = np.unique(ref[ref > 0], return_counts=True)
    cand_ids, cand_area = np.unique(cand[cand > 0], return_counts=True)
    ref_lookup = dict(zip(ref_ids.tolist(), ref_area.tolist(), strict=True))
    cand_lookup = dict(zip(cand_ids.tolist(), cand_area.tolist(), strict=True))
    used_ref: set[int] = set()
    used_cand: set[int] = set()
    tp = 0
    ious = [
        (i / (ref_lookup[r] + cand_lookup[c] - i), r, c)
        for (r, c), i in zip(pairs.T.tolist(), inter.tolist(), strict=True)
    ]
    for value, r, c in sorted(ious, reverse=True):
        if value < iou:
            break
        if r in used_ref or c in used_cand:
            continue
        used_ref.add(r)
        used_cand.add(c)
        tp += 1
    fp, fn = n_cand - tp, n_ref - tp
    f1 = 2 * tp / (2 * tp + fp + fn) if (tp + fp + fn) else 1.0
    return {"tp": tp, "fp": fp, "fn": fn, "f1": f1, "n_ref": n_ref, "n_cand": n_cand}
