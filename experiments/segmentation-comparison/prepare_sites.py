"""
Pick a small, reproducible set of RxRx19a HRCE sites and download them.

Sites come from 4 plates (2 per experiment). Each plate contributes 2 Mock
and 2 untreated Active SARS-CoV-2 sites, because infection changes cell
shape and density and the segmentation settings should be judged on both.

Usage::

    uv run python experiments/segmentation-comparison/prepare_sites.py \
        --source-root <dir for images> \
        --out experiments/segmentation-comparison/sites.csv
"""

import argparse
import csv
import random
import urllib.request
from pathlib import Path

from rerx.metadata import METADATA_URL, ImageSetID

SEED = 19
PLATES_PER_EXPERIMENT = 2
SITES_PER_CONDITION = 2
EXPERIMENTS = ("HRCE-1", "HRCE-2")
CHANNELS = (1, 2, 3, 4, 5)


def _read_metadata(cache: Path) -> list[dict[str, str]]:
    """Download (once) and read the public RxRx19a metadata CSV."""
    import io
    import zipfile

    csv_path = cache / "metadata.csv"
    if not csv_path.exists():
        cache.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(METADATA_URL, timeout=120) as response:
            archive = zipfile.ZipFile(io.BytesIO(response.read()))
        member = next(n for n in archive.namelist() if n.endswith("metadata.csv"))
        csv_path.write_bytes(archive.read(member))
    with csv_path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def select_sites(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Choose sites with a fixed seed so every run picks the same ones."""
    rng = random.Random(SEED)
    chosen: list[dict[str, str]] = []
    for experiment in EXPERIMENTS:
        pool = [r for r in rows if r["experiment"] == experiment]
        by_plate: dict[str, dict[str, list[dict[str, str]]]] = {}
        for r in pool:
            if r["disease_condition"] == "Mock":
                kind = "Mock"
            elif r["disease_condition"] == "Active SARS-CoV-2" and not r["treatment"]:
                kind = "Active"
            else:
                continue
            by_plate.setdefault(r["plate"], {}).setdefault(kind, []).append(r)
        eligible = sorted(
            (
                p
                for p, kinds in by_plate.items()
                if all(
                    len(kinds.get(k, [])) >= SITES_PER_CONDITION
                    for k in ("Mock", "Active")
                )
            ),
            key=int,
        )
        for plate in rng.sample(eligible, PLATES_PER_EXPERIMENT):
            for kind in ("Mock", "Active"):
                chosen.extend(rng.sample(by_plate[plate][kind], SITES_PER_CONDITION))
    return chosen


def main() -> None:
    """Select sites, write the CSV, and download all five channels."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    rows = _read_metadata(args.source_root.parent / "metadata-cache")
    sites = select_sites(rows)
    fields = ["experiment", "plate", "well", "site", "disease_condition"]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for r in sites:
            writer.writerow({k: r[k] for k in fields})

    for r in sites:
        image_set = ImageSetID(
            experiment=r["experiment"],
            plate=r["plate"],
            well=r["well"],
            site=int(r["site"]),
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
    print(
        f"{len(sites)} sites, {len(sites) * len(CHANNELS)} images in {args.source_root}"
    )


if __name__ == "__main__":
    main()
