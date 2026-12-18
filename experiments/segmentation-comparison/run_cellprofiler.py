"""
Run two CellProfiler pipelines on the selected sites, segmentation only.

The pipelines are the repo's current ``pipelines/rxrx19a.cppipe`` and
Jenna Tomkinson's updated one (PR #18). Measurement and export modules are
switched off, because only the Nuclei/Cells/Cytoplasm label masks matter
for this comparison; the Identify* settings are left exactly as written.

Usage::

    uv run python experiments/segmentation-comparison/run_cellprofiler.py \
        --source-root <images> --work-dir <non-hidden dir> --sites sites.csv
"""

import argparse
from pathlib import Path

from common import (
    REFERENCE_PIPELINE,
    identify_only,
    low_resolution_maxima_off,
    read_sites,
    segmentation_only,
)

from rerx.cellprofiler import run_cellprofiler_shard, shard_image_sets
from rerx.metadata import ImageSetID

HERE = Path(__file__).resolve().parent
PIPELINES = {
    "original": HERE.parent.parent / "pipelines" / "rxrx19a.cppipe",
    "jenna": REFERENCE_PIPELINE,
}
DEFAULT_IMAGE = "cellprofiler/cellprofiler:4.2.8"


def main() -> None:
    """Run both pipelines over all shards and print mask counts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--sites", type=Path, default=HERE / "sites.csv")
    parser.add_argument("--container-image", default=DEFAULT_IMAGE)
    parser.add_argument("--only", choices=sorted(PIPELINES), default=None)
    args = parser.parse_args()

    rows = read_sites(args.sites)
    shards = shard_image_sets(
        [
            ImageSetID(r["experiment"], r["plate"], r["well"], int(r["site"]))
            for r in rows
        ]
    )
    for label, pipeline in PIPELINES.items():
        if args.only and label != args.only:
            continue
        trimmed = args.work_dir / "pipelines" / f"{label}.cppipe"
        trimmed.parent.mkdir(parents=True, exist_ok=True)
        trimmed.write_text(segmentation_only(pipeline.read_text()))
        (trimmed.parent / f"{label}_identify_only.cppipe").write_text(
            low_resolution_maxima_off(identify_only(pipeline.read_text()))
        )
        for shard in shards:
            result = run_cellprofiler_shard(
                shard,
                source_root=args.source_root,
                scratch_root=args.work_dir / "runs",
                run_id=label,
                pipeline_path=trimmed,
                container_image=args.container_image,
                runtime="docker",
                timeout=1800,
            )
            print(
                f"{label} {shard.shard_id}: rc={result.returncode} "
                f"masks={len(result.mask_paths)} log={result.log_path}",
                flush=True,
            )
            if result.returncode != 0:
                raise SystemExit(result.log_path.read_text()[-3000:])


if __name__ == "__main__":
    main()
