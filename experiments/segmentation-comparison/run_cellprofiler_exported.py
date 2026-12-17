"""
Run one exported cppipe in real CellProfiler, segmentation only.

Use it on a file that ``AutoSegmentResult.write_cppipe`` wrote, to check
that the settings behave the same in CellProfiler as in cp-anywhere::

    uv run python experiments/segmentation-comparison/run_cellprofiler_exported.py \
        --pipeline <file.cppipe> --run-id <name> \
        --source-root <images> --work-dir <non-hidden dir>

Masks land in ``<work-dir>/runs/<run-id>/``, like ``run_cellprofiler.py``.
"""

import argparse
from pathlib import Path

from common import read_sites, segmentation_only

from rerx.cellprofiler import run_cellprofiler_shard, shard_image_sets
from rerx.metadata import ImageSetID

HERE = Path(__file__).resolve().parent
DEFAULT_IMAGE = "cellprofiler/cellprofiler:4.2.8"


def main() -> None:
    """Run the pipeline over all shards and fail on any missing mask."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pipeline", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--sites", type=Path, default=HERE / "sites.csv")
    parser.add_argument("--container-image", default=DEFAULT_IMAGE)
    args = parser.parse_args()

    rows = read_sites(args.sites)
    shards = shard_image_sets(
        [
            ImageSetID(r["experiment"], r["plate"], r["well"], int(r["site"]))
            for r in rows
        ]
    )
    trimmed = args.work_dir / "pipelines" / f"{args.run_id}_segmentation_only.cppipe"
    trimmed.parent.mkdir(parents=True, exist_ok=True)
    trimmed.write_text(segmentation_only(args.pipeline.read_text()))
    for shard in shards:
        result = run_cellprofiler_shard(
            shard,
            source_root=args.source_root,
            scratch_root=args.work_dir / "runs",
            run_id=args.run_id,
            pipeline_path=trimmed,
            container_image=args.container_image,
            runtime="docker",
            timeout=1800,
        )
        print(
            f"{args.run_id} {shard.shard_id}: rc={result.returncode} "
            f"masks={len(result.mask_paths)}",
            flush=True,
        )
        if result.returncode != 0 or not result.mask_paths:
            raise SystemExit(result.log_path.read_text()[-3000:])


if __name__ == "__main__":
    main()
