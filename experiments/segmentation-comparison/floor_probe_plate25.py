"""
Why do the dim Plate 25 wells over-segment, and which setting fixes it?

Replays the original pipeline in cp-anywhere with one nuclei setting changed
at a time, then counts nuclei on the 24 Plate 25 sites and compares with the
Cellpose counts that ReRx saved (``plate25_cellpose_counts.csv``). A replay of
the Otsu control must match real CellProfiler first. The report asserts that.

Run with the 0.0.8 environment::

    <venv>/bin/python floor_probe_plate25.py --source-root <images> --work-dir <work>
"""

import argparse
import json
import re
from pathlib import Path

import cp_anywhere as cp
import numpy as np
from common import HERE, identify_only, load_channels, read_cellpose_counts, read_sites

ORIGINAL = HERE.parent.parent / "pipelines" / "rxrx19a.cppipe"
DIM_WELLS = {"AA08", "E08"}
METHOD = "Thresholding method:Robust Background"
BOUNDS = "Lower and upper bounds on threshold:0.0,1.0"
CORRECTION = "Threshold correction factor:1.0"
CLUMP = "Method to distinguish clumped objects:Intensity"
LINES = "Method to draw dividing lines between clumped objects:Intensity"


def edit_primary(text: str, edits: list[tuple[str, str]]) -> str:
    """Apply edits inside the IdentifyPrimaryObjects block only."""
    parts = re.split(r"(?m)^(?=[A-Za-z]+:\[module_num:)", text)
    hits = [i for i, p in enumerate(parts) if p.startswith("IdentifyPrimaryObjects:")]
    if len(hits) != 1:
        raise ValueError("expected one IdentifyPrimaryObjects block")
    block = parts[hits[0]]
    for old, new in edits:
        if block.count(old) != 1:
            raise ValueError(f"expected one {old!r}, found {block.count(old)}")
        block = block.replace(old, new)
    parts[hits[0]] = block
    return "".join(parts)


def steps() -> list[tuple[str, str, list[tuple[str, str]]]]:
    """Each step: group, label, edits to the original pipeline."""
    otsu = (METHOD, "Thresholding method:Otsu")
    mce = (METHOD, "Thresholding method:Minimum Cross-Entropy")
    floor = (BOUNDS, "Lower and upper bounds on threshold:0.038,1.0")
    corr = (CORRECTION, "Threshold correction factor:1.5")
    shape = [
        (CLUMP, CLUMP.replace("Intensity", "Shape")),
        (LINES, LINES.replace("Intensity", "Shape")),
    ]
    return [
        ("Robust Background (the original)", "as written", []),
        ("Robust Background (the original)", "+ floor 0.038", [floor]),
        ("Otsu", "as written", [otsu]),
        ("Otsu", "+ floor 0.038", [otsu, floor]),
        ("Otsu", "+ Shape declumping", [otsu, *shape]),
        ("Otsu", "+ correction 1.5", [otsu, corr]),
        ("Otsu", "+ floor 0.038 and correction 1.5", [otsu, floor, corr]),
        ("Minimum Cross-Entropy", "as written", [mce]),
        ("Minimum Cross-Entropy", "+ floor 0.038", [mce, floor]),
        (
            "Minimum Cross-Entropy",
            "+ floor 0.038 and Shape declumping",
            [mce, floor, *shape],
        ),
    ]


def main() -> None:
    """Replay every step and write ``plate25_floor_probe.json``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--sites", type=Path, default=HERE / "sites_plate25.csv")
    args = parser.parse_args()

    rows = read_sites(args.sites)
    cellpose = read_cellpose_counts(HERE / "plate25_cellpose_counts.csv")
    images = {
        r["site_id"]: {
            n: a.astype(np.float32) / 255.0
            for n, a in load_channels(args.source_root, r).items()
        }
        for r in rows
    }
    base = identify_only(ORIGINAL.read_text())
    folder = args.work_dir / "pipelines" / "variants"
    folder.mkdir(parents=True, exist_ok=True)
    results = []
    for group, label, edits in steps():
        path = folder / "floor_probe.cppipe"
        path.write_text(edit_primary(base, edits))
        pipeline = cp.load_pipeline(path)
        per_site = []
        for r in rows:
            primary, _, _ = pipeline.run(images[r["site_id"]])
            n = len(np.unique(primary["Nuclei"].labels)) - 1
            c = cellpose[(r["well"], int(r["site"]))]
            per_site.append({"dim": r["well"] in DIM_WELLS, "nuclei": n, "cellpose": c})

        def stats(select: bool | None, per_site: list[dict] = per_site) -> dict:
            chosen = [p for p in per_site if select is None or p["dim"] == select]
            return {
                "mae_pct": float(
                    np.mean(
                        [
                            abs(p["nuclei"] - p["cellpose"]) / p["cellpose"] * 100
                            for p in chosen
                        ]
                    )
                ),
                "mean_nuclei": float(np.mean([p["nuclei"] for p in chosen])),
            }

        results.append(
            {
                "group": group,
                "step": label,
                "all": stats(None),
                "dim": stats(True),
                "normal": stats(False),
            }
        )
        print(group, label, round(results[-1]["dim"]["mae_pct"], 1), flush=True)
    out = args.work_dir / "plate25_floor_probe.json"
    out.write_text(json.dumps({"steps": results}, indent=1) + "\n")


if __name__ == "__main__":
    main()
