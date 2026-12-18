"""
Prepare the Plate 25 test: download the images and build the Otsu control.

Downloads all five channels of the 24 sites in ``sites_plate25.csv`` from the
public RxRx19a bucket. Then writes ``<work-dir>/pipelines/original_otsu.cppipe``,
the original pipeline with one setting changed (``Thresholding method:Otsu``).

Usage::

    uv run python experiments/segmentation-comparison/prepare_plate25.py \
        --source-root <images> --work-dir <non-hidden dir>
"""

import argparse
import urllib.request
from pathlib import Path

from common import HERE, read_sites

from rerx.metadata import ImageSetID
from rerx.segmentation_check import build_threshold_variant

CHANNELS = (1, 2, 3, 4, 5)
ORIGINAL = HERE.parent.parent / "pipelines" / "rxrx19a.cppipe"


def main() -> None:
    """Download missing images and write the control pipeline."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()

    downloaded = 0
    for row in read_sites(HERE / "sites_plate25.csv"):
        image_set = ImageSetID(
            experiment=row["experiment"],
            plate=row["plate"],
            well=row["well"],
            site=int(row["site"]),
        )
        for channel in CHANNELS:
            target = args.source_root / image_set.image_path(channel)
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with urllib.request.urlopen(
                image_set.image_url(channel), timeout=120
            ) as response:
                target.write_bytes(response.read())
            downloaded += 1
    print(f"downloaded {downloaded} files")

    original = ORIGINAL.read_text()
    control = build_threshold_variant(original, "Thresholding method", "Otsu")
    changed = [
        (a, b)
        for a, b in zip(original.splitlines(), control.splitlines(), strict=True)
        if a != b
    ]
    if len(changed) != 1:
        raise SystemExit(f"expected one changed line, found {len(changed)}")
    out = args.work_dir / "pipelines" / "original_otsu.cppipe"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(control)
    print(
        f"wrote {out}; changed line: {changed[0][0].strip()} -> {changed[0][1].strip()}"
    )


if __name__ == "__main__":
    main()
