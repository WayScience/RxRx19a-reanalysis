#!/usr/bin/env python
"""Alpine pilot and full-dataset task driver.

One command per pipeline stage wraps the tested rerx library functions.
The full workflow downloads image shards and finalizes plates in parallel.
The pilot retains its single-finalize path and Recursion comparisons.

Environment (set by scripts/alpine_launch.sh / nextflow.config):
    RERX_REPO       repo checkout (src/ + pipelines/ inside)
    RERX_RUN_DIR    durable run directory on Active PetaLibrary
    RERX_SCRATCH    scratch root
    RERX_SOURCE     staged source images root
    RERX_SIF        apptainer image for CellProfiler
    RERX_RUN_ID     run id
    RERX_SCOPE      pilot or full

Subcommands:
    prepare             download metadata, select sites, plan shards and plates
    download [sid]      fetch five PNGs per site (one shard for full runs)
    cellprofiler <sid>  stage + run CellProfiler for one shard
    cytotable <sid>     SQLite -> joined single-cell Parquet for one shard
    crops <sid>         per-cell JPEG crops for one shard
    morphem <sid>       MorphEm-embed one crop shard (inside morphem.sif)
    finalize            pilot finalize, fuse, and validate
    finalize-plate <id> full-run per-plate finalize, fuse, and validate
    complete-full       aggregate full-run plates and publish
    recursion-buscar    buscar-score Recursion's published site embeddings
    projection          Recursion-style on/off-perturbation scores per plate
    publish             publish the pilot after baseline and projection
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    import pandas as pd

    from rerx.catalog import CatalogBuildResult
    from rerx.run_summary import PlateSummary

RUN_DIR = Path(os.environ["RERX_RUN_DIR"])
SCRATCH = Path(os.environ["RERX_SCRATCH"])
SOURCE = Path(os.environ["RERX_SOURCE"])
SIF = Path(os.environ["RERX_SIF"])
MORPHEM_SIF = Path(os.environ.get("RERX_MORPHEM_SIF", str(SIF.parent / "morphem.sif")))
RUN_ID = os.environ["RERX_RUN_ID"]
REPO = Path(os.environ["RERX_REPO"])
SHARD_SIZE = int(os.environ.get("RERX_SHARD_SIZE", "24"))
# Per-site image quality metrics, one file per shard in its plate partition.
QUALITY_DIR = Path("quality_control") / "image_quality"

sys.path.insert(0, str(REPO / "src"))


def _log(msg: str) -> None:
    print(f"[rerx {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _load_selection() -> list[dict]:
    with (RUN_DIR / "selection.json").open() as fh:
        return json.load(fh)


def _shards_path() -> Path:
    return RUN_DIR / "shards.json"


def _load_shards() -> list[dict]:
    with _shards_path().open() as fh:
        return json.load(fh)


def _load_shard_rows(shard_id: str) -> list[dict]:
    """Read only the sites needed by one worker, not the whole selection."""
    path = RUN_DIR / "shard-plans" / f"{shard_id}.json"
    if path.is_file():
        with path.open() as fh:
            return json.load(fh)
    if os.environ.get("RERX_SCOPE", "pilot") == "full":
        raise FileNotFoundError(f"missing full-run shard plan: {path}")
    # Older pilot runs predate the per-shard plans.
    shard = {s["shard_id"]: s for s in _load_shards()}[shard_id]
    by_site = {row["site_id"]: row for row in _load_selection()}
    return [by_site[site_id] for site_id in shard["site_ids"]]


def _task_dir(shard_id: str) -> Path:
    return SCRATCH / RUN_ID / shard_id


def _pipeline_path() -> Path:
    from rerx.cellprofiler import CELLPROFILER_PIPELINE

    return REPO / CELLPROFILER_PIPELINE


def cmd_prepare() -> None:
    """Download metadata and plan pilot or full image-set shards."""
    from rerx.cellprofiler import shard_image_sets
    from rerx.metadata import (
        ImageSetID,
        download_metadata,
        parse_metadata,
        select_full_sites,
        select_pilot_wells,
    )

    scope = os.environ.get("RERX_SCOPE", "pilot")
    if scope not in {"pilot", "full"}:
        raise ValueError(f"RERX_SCOPE must be pilot or full, got {scope!r}")
    if scope == "full" and not RUN_ID.startswith("rxrx19a-full-"):
        raise ValueError("full run ID must start with rxrx19a-full-")

    inputs = RUN_DIR / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)

    _log("downloading RxRx19a metadata")
    csv_path = download_metadata(inputs)

    _log("parsing metadata")
    metadata = parse_metadata(csv_path)
    (RUN_DIR / "metadata").mkdir(parents=True, exist_ok=True)
    metadata.to_parquet(RUN_DIR / "metadata" / "rxrx19a.parquet", index=False)

    if scope == "full":
        selected = select_full_sites(metadata)
        _log(f"full selection: {len(selected)} site rows")
    else:
        # RERX_PILOT_SCALE multiplies every pilot arm size (1 = base pilot).
        arm_scale = int(os.environ.get("RERX_PILOT_SCALE", "1"))
        selected = select_pilot_wells(
            metadata, cell_type="HRCE", max_wells=42 * arm_scale, arm_scale=arm_scale
        )
        _log(f"pilot selection: {len(selected)} site rows (arm_scale={arm_scale})")
    selected.to_json(RUN_DIR / "selection.json", orient="records")
    # pandas' JSON serialization maps pd.NA (empty treatments in real
    # metadata) to null; to_dict("records") would leave pd.NA in the
    # rows and crash json.dumps below.
    site_rows = {
        row["site_id"]: row
        for row in json.loads(str(selected.to_json(orient="records")))
    }

    image_sets = [
        ImageSetID(
            experiment=str(r["experiment"]),
            plate=str(r["plate"]),
            well=str(r["well"]),
            site=int(r["site"]),
        )
        for r in site_rows.values()
    ]
    shards = shard_image_sets(image_sets, shard_size=SHARD_SIZE)
    plan = [
        {"shard_id": s.shard_id, "site_ids": [ids.site_id for ids in s.image_sets]}
        for s in shards
    ]
    shard_dir = RUN_DIR / "shard-plans"
    shard_dir.mkdir(parents=True, exist_ok=True)
    plate_shards: dict[tuple[str, str], list[str]] = {}
    for shard in plan:
        rows = [site_rows[site_id] for site_id in shard["site_ids"]]
        (shard_dir / f"{shard['shard_id']}.json").write_text(json.dumps(rows))
        key = (str(rows[0]["experiment"]), str(rows[0]["plate"]))
        plate_shards.setdefault(key, []).append(shard["shard_id"])
    plate_dir = RUN_DIR / "plate-plans"
    plate_dir.mkdir(parents=True, exist_ok=True)
    for _, group in selected.groupby(["experiment", "plate"]):
        experiment = str(group["experiment"].iloc[0])
        plate = str(group["plate"].iloc[0])
        plate_id = f"{experiment}-Plate{plate}"
        payload = {
            "experiment": str(experiment),
            "plate": str(plate),
            "shard_ids": plate_shards[(str(experiment), str(plate))],
            "sites": json.loads(str(group.to_json(orient="records"))),
        }
        (plate_dir / f"{plate_id}.json").write_text(json.dumps(payload))
    (RUN_DIR / "shard_plate_counts.tsv").write_text(
        "".join(
            f"{shard_id}\t{experiment}-Plate{plate}\t{len(shard_ids)}\n"
            for (experiment, plate), shard_ids in plate_shards.items()
            for shard_id in shard_ids
        )
    )
    _shards_path().write_text(json.dumps(plan, indent=2))
    _log(f"wrote {len(plan)} shards to {_shards_path()}")


def cmd_download(shard_id: str | None = None) -> None:
    """Stage one shard's PNGs, or all pilot PNGs for older workflows."""
    from rerx.metadata import ImageSetID

    if shard_id is None and os.environ.get("RERX_SCOPE", "pilot") == "full":
        raise ValueError("full runs must download one shard at a time")
    rows = _load_shard_rows(shard_id) if shard_id else _load_selection()
    jobs: list[tuple[str, Path]] = []
    for r in rows:
        ids = ImageSetID(
            experiment=str(r["experiment"]),
            plate=str(r["plate"]),
            well=str(r["well"]),
            site=int(r["site"]),
        )
        for channel in (1, 2, 3, 4, 5):
            url = ids.image_url(channel)
            dest = SOURCE / ids.image_path(channel)
            jobs.append((url, dest))

    def fetch(job: tuple[str, Path]) -> None:
        url, dest = job
        if dest.is_file() and dest.stat().st_size > 0:
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        rc = subprocess.run(
            ["curl", "-fsSL", "--retry", "3", "-o", str(tmp), url],
            timeout=300,
            check=False,
        ).returncode
        if rc != 0:
            raise SystemExit(f"download failed rc={rc}: {url}")
        tmp.rename(dest)

    _log(f"downloading ~{len(jobs)} PNGs")
    with ThreadPoolExecutor(max_workers=8) as pool:
        for _ in pool.map(fetch, jobs):
            pass
    missing = [d for _, d in jobs if not d.is_file()]
    if missing:
        raise SystemError(f"{len(missing)} downloads missing, e.g. {missing[0]}")
    _log(f"all PNGs staged under {SOURCE}")


def cmd_cellprofiler(shard_id: str) -> None:
    """Stage and run CellProfiler for one shard inside the sif."""
    from rerx.cellprofiler import ImageSetShard, run_cellprofiler_shard
    from rerx.metadata import ImageSetID

    rows = _load_shard_rows(shard_id)
    image_sets = [
        ImageSetID(
            experiment=str(r["experiment"]),
            plate=str(r["plate"]),
            well=str(r["well"]),
            site=int(r["site"]),
        )
        for r in rows
    ]
    shard = ImageSetShard(shard_id=shard_id, image_sets=image_sets)
    result = run_cellprofiler_shard(
        shard=shard,
        source_root=SOURCE,
        scratch_root=SCRATCH,
        run_id=RUN_ID,
        pipeline_path=_pipeline_path(),
        container_image=str(SIF),
        runtime="apptainer",
        timeout=7200,
    )
    if result.returncode != 0:
        raise SystemExit(
            f"cellprofiler {shard_id} failed rc={result.returncode}; "
            f"log: {result.log_path}"
        )
    if result.sqlite_path is None:
        raise SystemExit(f"cellprofiler {shard_id} produced no SQLite db")
    _log(f"{shard_id}: sqlite={result.sqlite_path} masks={len(result.mask_paths)}")


def _shard_sqlite(shard_id: str) -> Path:
    dbs = sorted(_task_dir(shard_id).glob("output/*.sqlite"))
    if not dbs:
        raise SystemExit(
            f"no SQLite db for shard {shard_id} under {_task_dir(shard_id)}"
        )
    return dbs[0]


def _shard_profiles_path(shard_id: str) -> Path:
    return SCRATCH / RUN_ID / "cytotable" / f"{shard_id}.parquet"


def cmd_cytotable(shard_id: str) -> None:
    """Convert one shard's SQLite into a joined single-cell Parquet."""
    import pandas as pd

    from rerx.cytotable import (
        add_cell_ids,
        atomic_parquet_output,
        convert_sqlite_to_parquet,
        validate_unique_cell_ids,
    )
    from rerx.validate import check_sqlite_integrity

    sqlite_path = _shard_sqlite(shard_id)
    integrity = check_sqlite_integrity(sqlite_path)
    if not integrity.passed:
        raise SystemExit(f"sqlite integrity failed for {shard_id}: {integrity}")

    dest = _shard_profiles_path(shard_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with atomic_parquet_output(dest) as staged:
        parquet_path = convert_sqlite_to_parquet(sqlite_path, staged)
        profiles = pd.read_parquet(parquet_path)
        profiles = add_cell_ids(profiles)
        validate_unique_cell_ids(profiles)
        profiles.to_parquet(staged, index=False)
    _log(f"{shard_id}: {len(profiles)} single cells -> {dest}")


def cmd_crops(shard_id: str) -> None:
    """Per-cell JPEG crops for one shard (durable output on the run dir)."""
    import pandas as pd

    from rerx.crops import (
        crop_site_cells,
        load_site_crop_inputs,
        validate_crops_join_one_to_one,
        write_crops_parquet,
    )
    from rerx.metadata import ImageSetID

    task_dir = _task_dir(shard_id)
    images_dir = task_dir / "images"
    profiles = pd.read_parquet(_shard_profiles_path(shard_id))

    mask_by_site: dict[tuple[str, int], Path] = {}
    for p in sorted(task_dir.glob("output/*_MaskCells*.tiff")):
        stem = p.stem  # e.g. A01_s1_w1_MaskCells
        well = stem.split("_")[0]
        site = int(stem.split("_")[1][1:])
        mask_by_site[(well, site)] = p

    frames = []
    for r in _load_shard_rows(shard_id):
        ids = ImageSetID(
            experiment=str(r["experiment"]),
            plate=str(r["plate"]),
            well=str(r["well"]),
            site=int(r["site"]),
        )
        mask_path = mask_by_site[(ids.well, ids.site)]
        inputs = load_site_crop_inputs(ids, images_dir, mask_path)
        cell_rows = profiles.loc[
            (profiles["Image_Metadata_Well"] == ids.well)
            & (profiles["Image_Metadata_Site"].astype(str) == str(ids.site))
        ]
        frames.append(crop_site_cells(inputs, cell_rows))
    crops = pd.concat(frames, ignore_index=True)
    validate_crops_join_one_to_one(crops, profiles)
    dest = RUN_DIR / "crops" / "cells" / f"{shard_id}.parquet"
    write_crops_parquet(crops, dest)
    _log(f"{shard_id}: {len(crops)} crops -> {dest}")


def cmd_quality(shard_id: str) -> None:
    """Capture image quality metrics and DoG features for one shard.

    Reads the staged source PNGs directly (no CellProfiler output needed)
    and writes one Parquet file in the shard's plate partition. It only
    captures numbers: nothing is flagged or dropped.
    """
    from rerx.image_quality import measure_shard_quality
    from rerx.metadata import ImageSetID

    image_sets = [
        ImageSetID(
            experiment=str(r["experiment"]),
            plate=str(r["plate"]),
            well=str(r["well"]),
            site=int(r["site"]),
        )
        for r in _load_shard_rows(shard_id)
    ]
    frame = measure_shard_quality(image_sets, SOURCE)
    _write_partitioned_shard(frame, RUN_DIR / QUALITY_DIR, shard_id)
    _log(f"{shard_id}: image quality for {len(frame)} sites -> {RUN_DIR / QUALITY_DIR}")


def cmd_morphem(shard_id: str) -> None:
    """Embed one crop shard with MorphEm (runs INSIDE morphem.sif).

    The heavy lifting (torch/transformers) lives in the morphem
    container; this wrapper only points it at the run tree. The
    Nextflow MORPHEM process bind-mounts the same paths.
    """
    cmd = [
        "apptainer",
        "exec",
        "--bind",
        f"{REPO}:/rerx:ro",
        "--bind",
        f"{RUN_DIR}:/rerx_run",
        str(MORPHEM_SIF),
        "python",
        "/rerx/scripts/morphem_embed.py",
        shard_id,
        "--crops-dir",
        "/rerx_run/crops/cells",
        "--dest-root",
        "/rerx_run",
    ]
    rc = subprocess.run(cmd, check=False).returncode
    if rc != 0:
        raise SystemExit(f"morphem {shard_id} failed rc={rc}")


def _finalize_profiles(
    profiles: "pd.DataFrame | Iterable[tuple[tuple[str, str], pd.DataFrame]]",
    profiler: str,
    buscar: bool,
    selection: "pd.DataFrame | None" = None,
) -> list["PlateSummary"]:
    """Annotate/normalize/select (and buscar) per plate for one profiler.

    ``profiles`` may be a single in-memory frame (pilot scale) or a
    sequence of per-plate frames already partitioned by the caller
    (streaming path at full scale). Only one plate's rows are in
    memory at a time either way.

    Returns one :class:`rerx.run_summary.PlateSummary` per plate
    finalized, for the operational run summary (see ``cmd_finalize``).
    """
    import pandas as pd

    from rerx.cytotable import plate_partitions
    from rerx.finalize import finalize_plate
    from rerx.run_summary import PlateSummary

    site_metadata: pd.DataFrame = (
        selection if selection is not None else pd.DataFrame(_load_selection())
    )
    normalized_rows = 0
    selected_cols = None
    plates = 0
    plate_summaries: list[PlateSummary] = []
    # Streaming: when the caller passes an iterable of pre-partitioned
    # (key, frame) pairs (iter_shard_partitions / iter_partition_frames
    # output), consume it directly; only a plain DataFrame needs
    # plate_partitions grouping.
    pairs: Iterable[tuple[tuple[str, str], pd.DataFrame]] = (
        profiles  # type: ignore[assignment]
        if hasattr(profiles, "__iter__") and not isinstance(profiles, pd.DataFrame)
        else plate_partitions(profiles)  # type: ignore[arg-type]
    )
    for (experiment, plate), plate_profiles in pairs:
        plate_metadata = site_metadata[
            (site_metadata["experiment"].astype(str) == experiment)
            & (site_metadata["plate"].astype(str) == plate)
        ]
        n_cells_input = len(plate_profiles)
        result = finalize_plate(
            raw_profiles=plate_profiles,
            site_metadata=plate_metadata,
            run_dir=RUN_DIR,
            experiment=experiment,
            plate=plate,
            profiler=profiler,
            run_buscar=buscar,
            keep_frames=False,
        )
        # finalize_plate already wrote the normalized and
        # feature-selected parquets for this plate; keep only counts
        # (not the frames) so memory stays per-plate.
        normalized_rows += result.n_cells_normalized
        selected_cols = result.n_feature_selected_cols
        plates += 1
        cs = result.control_separation
        plate_summaries.append(
            PlateSummary(
                experiment=experiment,
                plate=plate,
                profiler=profiler,
                n_cells_input=n_cells_input,
                n_cells_flagged_outlier=result.n_cells_flagged_outlier,
                n_cells_normalized=result.n_cells_normalized,
                n_feature_selected_cols=result.n_feature_selected_cols,
                control_separation_passed=cs.passed if cs else None,
                control_separation_skipped=cs.skipped if cs else None,
                control_separation_median_effect_size=(
                    cs.median_abs_effect_size if cs else None
                ),
                buscar_status="skipped" if result.buscar_skipped_reason else "scored",
                buscar_skipped_reason=result.buscar_skipped_reason,
            )
        )
        if result.buscar_skipped_reason:
            _log(
                f"{profiler} {experiment}/{plate}: buscar skipped -- "
                f"{result.buscar_skipped_reason}"
            )
        else:
            _log(f"{profiler} {experiment}/{plate}: buscar scored")
        if result.n_cells_flagged_outlier:
            _log(
                f"{profiler} {experiment}/{plate}: coSMicQC flagged "
                f"{result.n_cells_flagged_outlier} outlier cell(s) "
                "(dropped before normalization)"
            )
    _log(
        f"{profiler}: annotated/normalized {normalized_rows} cells "
        f"across {plates} plate(s); feature_selected -> {selected_cols} cols"
    )
    return plate_summaries


def _fuse_finalized_profiles() -> None:
    """Fuse finalized CP and MorphEm profiles on Metadata_cell_id.

    Pairs each plate's CP table with its own MorphEm table by
    experiment/plate partition (not sorted-file order), and fuses
    every shared pair; unmatched partitions are skipped (inner-join
    behavior, same as fuse_features itself).

    Streams: one plate pair is loaded, fused, and written at a time;
    no whole-dataset fused frame is held.
    """
    import pandas as pd

    from rerx.fuse import (
        FUSED_LAYOUT,
        FUSION_KIND,
        fuse_features,
        pair_fused_partitions,
        write_fused_profiles,
        write_fusion_sidecar,
    )

    cp_selected = sorted(
        (RUN_DIR / "profiles" / "cellprofiler" / "feature_selected").glob(
            "*/*/*.parquet"
        )
    )
    morphem_selected = sorted(
        (RUN_DIR / "profiles" / "morphem" / "feature_selected").glob("*/*/*.parquet")
    )
    if not (cp_selected and morphem_selected):
        _log("fused output skipped: missing finalized CP or MorphEm")
        return
    pairs = pair_fused_partitions(cp_selected, morphem_selected)
    if not pairs:
        _log(
            "fused output skipped: no shared experiment/plate "
            "partitions between CP and MorphEm profiles"
        )
        return
    fused_rows = 0
    fused_cols = 0
    cp_rows_total = 0
    morphem_rows_total = 0
    dropped_rows_total = 0
    cp_feature_cols = 0
    morphem_feature_cols = 0
    partitions_written: list[Path] = []
    for cp_path, me_path in pairs:
        cp_df = pd.read_parquet(cp_path)
        me_df = pd.read_parquet(me_path)
        fused = fuse_features(cp_df, me_df)
        written = write_fused_profiles(
            fused,
            RUN_DIR,
            cp_rows=len(cp_df),
            morphem_rows=len(me_df),
            write_sidecar=False,
        )
        dropped_cp = len(cp_df) - len(fused)
        dropped_me = len(me_df) - len(fused)
        dropped = dropped_cp + dropped_me
        if dropped:
            _log(
                f"fused {cp_path.parent.parent.name}/{cp_path.parent.name}: "
                f"dropped {dropped_cp} CP + {dropped_me} MorphEm "
                f"non-overlapping cell(s) "
                f"(CP {len(cp_df)}, MorphEm {len(me_df)} -> {len(fused)} fused)"
            )
        partitions_written.extend(written)
        fused_rows += len(fused)
        fused_cols = fused.shape[1]
        cp_feature_cols = len(
            [
                c
                for c in fused.columns
                if c.startswith(("Cells_", "Cytoplasm_", "Nuclei_"))
            ]
        )
        morphem_feature_cols = len(
            [c for c in fused.columns if c.startswith("Morphem_")]
        )
        cp_rows_total += len(cp_df)
        morphem_rows_total += len(me_df)
        dropped_rows_total += dropped
        del fused, cp_df, me_df
    # Accumulated totals across every plate pair, not any single pair's
    # counts -- write_fused_profiles(write_sidecar=False) above skipped
    # the per-pair sidecar write so this is the only fusion.json write.
    write_fusion_sidecar(
        RUN_DIR,
        {
            "kind": FUSION_KIND,
            "layout": FUSED_LAYOUT,
            "join_key": "Metadata_cell_id",
            "sources": {
                "cellprofiler": "profiles/cellprofiler/feature_selected",
                "morphem": "profiles/morphem/feature_selected",
            },
            "rows": fused_rows,
            "cellprofiler_feature_cols": cp_feature_cols,
            "morphem_feature_cols": morphem_feature_cols,
            "cellprofiler_input_rows": cp_rows_total,
            "morphem_input_rows": morphem_rows_total,
            "cellprofiler_rows_dropped": cp_rows_total - fused_rows,
            "morphem_rows_dropped": morphem_rows_total - fused_rows,
        },
    )
    _log(
        f"fused: {fused_rows} cells x {fused_cols} cols from "
        f"{len(pairs)} plate(s) -> {len(partitions_written)} partition(s) "
        f"({dropped_rows_total} non-overlapping cell(s) dropped across "
        f"{cp_rows_total} CP / {morphem_rows_total} MorphEm input cells)"
    )


def cmd_recursion_buscar() -> None:
    """buscar-score Recursion's published site embeddings per plate."""
    import pandas as pd

    from rerx.buscar import run_buscar_for_plate
    from rerx.cytotable import plate_partitions
    from rerx.embeddings import build_recursion_buscar_profiles

    emb_dir = RUN_DIR / "baseline" / "recursion_site_embeddings"
    emb_path = emb_dir / "recursion_site_embeddings.parquet"
    if not emb_path.is_file():
        # Fetch and convert the published embeddings on first use
        # (idempotent: download_embeddings skips an existing ZIP).
        from rerx.embeddings import (
            convert_embeddings,
            download_embeddings,
        )

        cache_root = (
            Path(os.environ.get("RERX_EMBEDDINGS_CACHE", str(RUN_DIR / "source-cache")))
            / "rxrx19a"
        )
        _log("recursion: downloading published site embeddings")
        zip_path, _digest = download_embeddings(cache_root)
        convert_embeddings(zip_path, emb_dir)
    embeddings = pd.read_parquet(emb_path)
    selection = pd.DataFrame(_load_selection())
    profiles = build_recursion_buscar_profiles(embeddings, selection)
    _log(f"recursion: annotated {len(profiles)} site embeddings")

    # Site embeddings are one row per (well, site); average to one row
    # per well (the replicate unit buscar scores) so the KS test has
    # the same per-treatment sample sizes as the other profilers.
    feature_cols = [c for c in profiles.columns if c.startswith("Recursion_")]
    group_cols = [
        "experiment",
        "plate",
        "well",
        "Metadata_rxrx_control_type",
        "Metadata_perturbation",
        "Metadata_buscar_state",
    ]
    well_profiles = (
        profiles.groupby(group_cols, as_index=False)[feature_cols]
        .median()
        .reset_index(drop=True)
    )
    # plate_partitions groups on (Image_Metadata_Experiment,
    # Image_Metadata_Plate); supply those names for the embeddings.
    well_profiles = well_profiles.rename(  # type: ignore[dict-item]
        columns={
            "experiment": "Image_Metadata_Experiment",
            "plate": "Image_Metadata_Plate",
            "well": "Image_Metadata_Well",
        }
    )
    for (experiment, plate), plate_profiles in plate_partitions(well_profiles):
        run_buscar_for_plate(
            plate_profiles=plate_profiles,
            dest_dir=RUN_DIR / "buscar" / "recursion",
            experiment=experiment,
            plate=plate,
            profiler="recursion",
        )
        _log(f"recursion {experiment}/{plate}: buscar scored")


def cmd_projection() -> None:
    """Recursion-style on/off-perturbation scores for each profiler."""
    import pandas as pd

    from rerx.projection import projection_scores
    from rerx.streaming import iter_partition_frames

    for profiler in ("cellprofiler", "morphem"):
        norm_dir = RUN_DIR / "profiles" / profiler / "normalized"
        norm_paths = sorted(norm_dir.glob("*/*/*.parquet"))
        if not norm_paths:
            _log(f"projection skipped: no normalized {profiler} profiles")
            continue
        # Feature columns are identical across a profiler's plates;
        # read them from the first partition's schema only.
        import pyarrow.parquet as pq

        first_cols = pq.read_schema(norm_paths[0]).names
        feat_cols = [
            c
            for c in first_cols
            if c.startswith(("Cells_", "Cytoplasm_", "Nuclei_", "Morphem_"))
        ]
        dest_dir = RUN_DIR / "projection" / profiler
        dest_dir.mkdir(parents=True, exist_ok=True)
        for (experiment, plate), normed in iter_partition_frames(norm_dir):
            # Score the well-level aggregate (one row per well, the
            # replicate unit), matching how the pilot reports score.
            agg = pd.DataFrame(
                normed.groupby(
                    [
                        "Metadata_Experiment",
                        "Metadata_Plate",
                        "Metadata_Well",
                        "Metadata_perturbation",
                    ],
                    as_index=False,
                )[feat_cols].median()
            )
            scores = None
            try:
                scores = projection_scores(
                    agg,
                    feature_cols=feat_cols,
                )
            except ValueError as exc:
                _log(f"projection {profiler} {experiment}/{plate}: skipped -- {exc}")
                continue
            out = (
                dest_dir
                / f"experiment={experiment}"
                / f"plate={plate}"
                / "scores.parquet"
            )
            out.parent.mkdir(parents=True, exist_ok=True)
            scores.to_parquet(out, index=False)
            _log(
                f"projection {profiler} {experiment}/{plate}: "
                f"{len(scores)} perturbations scored -> {out}"
            )
            del normed, agg, scores


def _write_partitioned_shard(
    frame: "pd.DataFrame", dest_root: Path, shard_id: str
) -> None:
    """Write immutable per-shard files in the plate's partition.

    The plate reader combines these once. Never reread and rewrite a
    growing plate file after each shard.
    """
    from rerx.cytotable import plate_partitions

    for (experiment, plate), part in plate_partitions(frame):  # type: ignore[arg-type]
        part_dir = dest_root / f"experiment={experiment}" / f"plate={plate}"
        part_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = part_dir / f"{shard_id}.parquet.tmp"
        final_path = part_dir / f"{shard_id}.parquet"
        part.to_parquet(tmp_path, index=False, compression="zstd")
        tmp_path.replace(final_path)


def _verify_planned_shards(  # noqa: PLR0913 - one list per artifact kind
    expected: set[str],
    cytotable_paths: list[Path],
    crop_paths: list[Path],
    morphem_paths: list[Path],
    sqlite_paths: list[Path],
    *,
    quality: list[Path] | None = None,
) -> None:
    """Refuse completion if any planned shard lacks a nonempty artifact.

    ``quality`` is only passed once every shard should have finished the
    image quality step (run completion), not when one plate is finalized.
    """
    groups = {
        "cytotable": {path.stem: path for path in cytotable_paths},
        "crops": {path.stem: path for path in crop_paths},
        "morphem": {path.stem: path for path in morphem_paths},
        "sqlite": {path.parent.parent.name: path for path in sqlite_paths},
    }
    if quality is not None:
        groups["image_quality"] = {path.stem: path for path in quality}
    if not expected:
        raise ValueError("no planned shards")
    for name, paths in groups.items():
        missing = expected - paths.keys()
        extra = paths.keys() - expected
        if missing or extra:
            raise ValueError(
                f"{name}: missing {len(missing)} planned shards {sorted(missing)[:3]}; "
                f"unexpected {len(extra)} shards {sorted(extra)[:3]}"
            )
        empty = [
            path
            for path in paths.values()
            if not path.is_file() or not path.stat().st_size
        ]
        if empty:
            raise ValueError(f"{name}: empty or absent artifacts: {empty[:3]}")


def cmd_finalize_plate(plate_id: str) -> None:  # noqa: PLR0915
    """Validate, finalize, and fuse one plate, with diagnostic stage boundaries."""
    import pandas as pd

    from rerx.diagnostics import log_stage
    from rerx.fuse import fuse_features, fusion_metadata, write_fused_profiles

    def progress(
        stage: str, frame: pd.DataFrame | None = None, **details: object
    ) -> None:
        if frame is not None:
            details.update(rows=len(frame), columns=frame.shape[1])
        log_stage(f"plate={plate_id} stage={stage}", **details)

    progress("start", slurm_job_id=os.environ.get("SLURM_JOB_ID", "local"))
    plan_path = RUN_DIR / "plate-plans" / f"{plate_id}.json"
    with plan_path.open() as fh:
        plan = json.load(fh)
    experiment, plate = plan["experiment"], plan["plate"]
    shard_ids = plan["shard_ids"]
    cytotable = [SCRATCH / RUN_ID / "cytotable" / f"{sid}.parquet" for sid in shard_ids]
    crops = [RUN_DIR / "crops" / "cells" / f"{sid}.parquet" for sid in shard_ids]
    morphem = [
        RUN_DIR / "profiles" / "morphem" / "raw" / f"{sid}.parquet" for sid in shard_ids
    ]
    sqlite = [_shard_sqlite(sid) for sid in shard_ids]
    progress("validate_start", shards=len(shard_ids))
    _verify_planned_shards(set(shard_ids), cytotable, crops, morphem, sqlite)
    validation = _validate_run_streaming(
        cytotable, sqlite, RUN_DIR / "crops" / "cells", crop_paths=crops
    )
    progress("validate_done", shards=len(shard_ids))
    metadata = pd.DataFrame(plan["sites"])
    key = (experiment, plate)
    part = f"experiment={experiment}/plate={plate}"

    progress("cellprofiler_load_start", shards=len(cytotable))
    cp_frame = pd.concat(
        [pd.read_parquet(path) for path in cytotable], ignore_index=True
    )
    progress("cellprofiler_load_done", cp_frame)
    cp_raw = RUN_DIR / "profiles" / "cellprofiler" / "raw" / part / "profiles.parquet"
    cp_raw.parent.mkdir(parents=True, exist_ok=True)
    progress("cellprofiler_write_raw_start", cp_frame)
    cp_frame.to_parquet(cp_raw, index=False, compression="zstd")
    progress("cellprofiler_write_raw_done", cp_frame)
    progress("cellprofiler_finalize_start", cp_frame)
    summaries = _finalize_profiles(
        iter([(key, cp_frame)]), "cellprofiler", buscar=True, selection=metadata
    )
    del cp_frame
    progress("cellprofiler_finalize_done")

    progress("morphem_load_start", shards=len(morphem))
    me_frame = pd.concat([pd.read_parquet(path) for path in morphem], ignore_index=True)
    me_frame = me_frame.rename(
        columns={
            "Metadata_experiment": "Image_Metadata_Experiment",
            "Metadata_plate": "Image_Metadata_Plate",
            "Metadata_well": "Image_Metadata_Well",
            "Metadata_site": "Image_Metadata_Site",
        }
    )
    progress("morphem_load_done", me_frame)
    progress("morphem_finalize_start", me_frame)
    summaries += _finalize_profiles(
        iter([(key, me_frame)]), "morphem", buscar=True, selection=metadata
    )
    del me_frame
    progress("morphem_finalize_done")

    cp_path = (
        RUN_DIR
        / "profiles"
        / "cellprofiler"
        / "feature_selected"
        / part
        / "profiles.parquet"
    )
    me_path = (
        RUN_DIR
        / "profiles"
        / "morphem"
        / "feature_selected"
        / part
        / "profiles.parquet"
    )
    progress("fusion_load_start")
    cp_selected, me_selected = pd.read_parquet(cp_path), pd.read_parquet(me_path)
    progress(
        "fusion_load_done", cp_rows=len(cp_selected), morphem_rows=len(me_selected)
    )
    progress("fusion_start")
    fused = fuse_features(cp_selected, me_selected)
    progress("fusion_done", fused)
    progress("fusion_write_start", fused)
    written = write_fused_profiles(fused, RUN_DIR, write_sidecar=False)
    progress("fusion_write_done", fused)
    if len(written) != 1:
        raise ValueError(f"expected one fused partition for {plate_id}: {written}")
    fusion = fusion_metadata(
        fused, cp_rows=len(cp_selected), morphem_rows=len(me_selected)
    )
    summary_path = RUN_DIR / "qc" / "plates" / f"{plate_id}.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    progress("summary_write_start")
    summary_path.write_text(
        json.dumps(
            {
                "plate_id": plate_id,
                "shard_ids": shard_ids,
                "validation": validation,
                "plates": [summary.to_dict() for summary in summaries],
                "fusion": fusion,
            },
            indent=2,
        )
        + "\n"
    )
    progress("done")
    _log(f"finalized {plate_id} -> {summary_path}")


def _validate_run_streaming(
    shard_parquets: list[Path],
    sqlite_paths: list[Path],
    crop_dir: Path,
    crop_paths: list[Path] | None = None,
) -> dict:
    """Run the run's validation checks one shard at a time.

    Returns a plain-dict validation summary (sqlite/schema/crop-decode
    counts), suitable for the operational run summary. Raises
    SystemExit on the first failure.
    """
    import pandas as pd

    from rerx.cytotable import check_schema_consistency
    from rerx.streaming import shard_parquet_pairs
    from rerx.validate import (
        check_crops_decode,
        check_sqlite_integrity,
        validate_crops_join_one_to_one,
    )

    for sqlite_path in sqlite_paths:
        result = check_sqlite_integrity(sqlite_path)
        if not result.passed:
            raise SystemExit(
                f"sqlite integrity failed for {sqlite_path.name}: "
                f"{result.integrity_messages} orphans={result.orphan_counts}"
            )
    schema_check = check_schema_consistency(shard_parquets)
    if not schema_check.consistent:
        raise SystemExit(f"shard schema mismatch: {schema_check.mismatches}")

    crop_paths = (
        crop_paths if crop_paths is not None else sorted(crop_dir.glob("*.parquet"))
    )
    pairs, unmatched = shard_parquet_pairs(crop_paths, shard_parquets)
    if unmatched:
        raise SystemExit(
            f"crop shards without profile shards: {len(unmatched)} "
            f"(e.g. {unmatched[0].name})"
        )
    decoded_total = 0
    for crop_path, profile_path in pairs:
        crops = pd.read_parquet(crop_path)
        profiles = pd.read_parquet(profile_path)
        decode = check_crops_decode(crops)
        if not decode.passed:
            raise SystemExit(
                f"crop JPEG decode failures in {crop_path.name}: "
                f"{decode.decode_failures[:5]}"
            )
        try:
            validate_crops_join_one_to_one(crops, profiles)
        except ValueError as exc:
            raise SystemExit(f"crop/profile join failed for {crop_path.name}: {exc}")
        decoded_total += decode.checked
        del crops, profiles
    _log(
        f"validation: {len(sqlite_paths)} sqlite shard(s) integrity OK; "
        f"{len(shard_parquets)} shard schemas consistent; "
        f"{len(pairs)} crop shard(s) join + decode checks passed "
        f"({decoded_total} cells)"
    )
    return {
        "passed": True,
        "sqlite_shards_checked": len(sqlite_paths),
        "sqlite_shards_failed": 0,
        "schema_consistent": True,
        "crop_shard_pairs_checked": len(pairs),
        "crop_decode_checked": decoded_total,
    }


def _verify_completed_plate(
    plate_id: str, plan: dict, result: dict
) -> list["PlateSummary"]:
    """Check one completed plate's artifacts; return its plate summaries."""
    from rerx.run_summary import PlateSummary

    if set(result["shard_ids"]) != set(plan["shard_ids"]):
        raise ValueError(f"incomplete shard set for {plate_id}")
    profilers = {item["profiler"] for item in result["plates"]}
    if not result["validation"]["passed"] or profilers != {"cellprofiler", "morphem"}:
        raise ValueError(f"failed plate validation for {plate_id}")
    part = f"experiment={plan['experiment']}/plate={plan['plate']}"
    for profiler in ("cellprofiler", "morphem"):
        for stage in ("normalized", "feature_selected"):
            profile_path = (
                RUN_DIR / "profiles" / profiler / stage / part / "profiles.parquet"
            )
            if not profile_path.is_file() or not profile_path.stat().st_size:
                raise ValueError(f"missing {profiler} {stage} profile for {plate_id}")
    cp_raw = RUN_DIR / "profiles" / "cellprofiler" / "raw" / part / "profiles.parquet"
    if not cp_raw.is_file() or not cp_raw.stat().st_size:
        raise ValueError(f"missing cellprofiler raw profile for {plate_id}")
    fused_path = (
        RUN_DIR / "profiles" / "fused" / "feature_selected" / part / "profiles.parquet"
    )
    if not fused_path.is_file() or not fused_path.stat().st_size:
        raise ValueError(f"missing fused profile for {plate_id}")
    return [PlateSummary(**item) for item in result["plates"]]


def _accumulate_fusion(fusion: dict | None, plate_fusion: dict) -> dict:
    """Fold one plate's fusion metadata into the running full-run totals."""
    if fusion is None:
        return plate_fusion.copy()
    for field in (
        "rows",
        "cellprofiler_input_rows",
        "morphem_input_rows",
        "cellprofiler_rows_dropped",
        "morphem_rows_dropped",
    ):
        fusion[field] += plate_fusion[field]
    return fusion


def _tool_versions_and_hashes() -> dict:
    """Plan-required tool versions and hashes for run.json (plan.md section 25).

    CellProfiler's own version comes from the pinned container at run
    time (``cellprofiler --version``); the CellProfiler wheel is not
    installed in this environment, so fall back to the pinned container
    tag recorded in src/rerx/cellprofiler.py.
    """
    import importlib.metadata

    from rerx.cellprofiler import (
        CELLPROFILER_CONTAINER_IMAGE,
        container_hash,
    )
    from rerx.morphem import MORPHEM_MODEL_REVISION

    def dist_version(name: str) -> str | None:
        try:
            return importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            return None

    def hash_if_exists(path: Path) -> str | None:
        try:
            return container_hash(path)
        except FileNotFoundError:
            return None

    return {
        "cellprofiler_version": None,  # filled from the container at run time
        "cellprofiler_pipeline_hash": hash_if_exists(_pipeline_path()),
        "cellprofiler_container_hash": hash_if_exists(SIF),
        "morphem_model_revision": MORPHEM_MODEL_REVISION,
        "morphem_container_hash": hash_if_exists(MORPHEM_SIF),
        "pycytominer_version": dist_version("pycytominer"),
        "buscar_version": dist_version("buscar"),
        "cellprofiler_container_image": CELLPROFILER_CONTAINER_IMAGE,
    }


def _verify_quality_registered(catalog_result: "CatalogBuildResult") -> None:
    """Refuse success unless the catalog registered every planned quality shard.

    Run completion checks the quality files first, but the catalog finds
    files again when it is built. Check what it actually registered, so
    ``_SUCCESS`` is never written beside a catalog that lacks a shard.
    """
    planned = {shard["shard_id"] for shard in _load_shards()}
    table = next((t for t in catalog_result.tables if t.table == "image_quality"), None)
    if table is None:
        raise ValueError("image_quality: the catalog has no table for planned shards")
    missing = planned - {path.stem for path in table.files}
    if missing:
        raise ValueError(
            f"image_quality: the catalog is missing {len(missing)} planned shards "
            f"{sorted(missing)[:3]}"
        )


def _write_run_json(catalog_result: "CatalogBuildResult") -> dict:
    """Write run.json with the catalog's final row counts (plan.md section 25).

    Stage 12 (plan.md section 21) requires run.json to carry the final row
    counts before ``_SUCCESS`` is written. This runs BEFORE the marker, so
    the status is recorded as ``incomplete``; ``_finalize_run_json`` flips
    it to ``success`` only after the marker exists. A crash in between can
    leave a false *incomplete*, never a false *success*.
    """
    from rerx.runs import Run, git_commit, utc_now

    row_counts = {table.table: table.row_count for table in catalog_result.tables}
    payload = {
        "scope": os.environ.get("RERX_SCOPE", "pilot"),
        "created_at_utc": utc_now().isoformat(),
        "git_commit": git_commit(REPO),
        "status": "incomplete",
        # Plan.md section 25 counts, taken from the verified catalog tables.
        # cell_count is the fused cell-profile total (the run's headline
        # row count); crop_count is the single-cell crop rows.
        "cell_count": row_counts.get("fused_feature_selected"),
        "crop_count": row_counts.get("crops"),
        "morphem_profile_count": row_counts.get("morphem_raw"),
        "catalog_row_counts": row_counts,
        "catalog_skipped_tables": catalog_result.skipped_tables,
        **_tool_versions_and_hashes(),
    }
    Run(run_id=RUN_ID, root=RUN_DIR).write_run_json(payload)
    return payload


def _finalize_run_json() -> None:
    """Rewrite run.json with ``status: success`` after ``_SUCCESS`` exists.

    Marker-independent: called immediately after the marker write, so the
    marker is present, but no guard depends on re-reading it (a crashed
    retry between marker clear and rewrite already reset the status).
    """
    from rerx.runs import Run

    run = Run(run_id=RUN_ID, root=RUN_DIR)
    data = run.read_run_json()
    data["status"] = "success"
    run.write_run_json(data)


def cmd_complete_full() -> None:
    """Aggregate every plate and mark a full run successful only when complete."""
    from rerx.catalog import build_run_catalog
    from rerx.diagnostics import log_stage
    from rerx.fuse import write_fusion_sidecar
    from rerx.run_summary import RunSummary, write_run_summary

    log_stage("complete_full stage=start", run_id=RUN_ID)
    plans = sorted((RUN_DIR / "plate-plans").glob("*.json"))
    expected = {path.stem for path in plans}
    observed = {path.stem for path in (RUN_DIR / "qc" / "plates").glob("*.json")}
    if not expected or expected != observed:
        raise ValueError(
            f"full run has {len(expected)} planned plates but {len(observed)} "
            f"completed plates; missing {sorted(expected - observed)[:3]}"
        )
    planned_shards = {
        shard_id
        for path in plans
        for shard_id in json.loads(path.read_text())["shard_ids"]
    }
    expected_shards = {shard["shard_id"] for shard in _load_shards()}
    if planned_shards != expected_shards:
        raise ValueError(
            f"plate plans omit {len(expected_shards - planned_shards)} shards "
            f"from shards.json; unexpected {len(planned_shards - expected_shards)}"
        )
    log_stage("complete_full stage=validate_shards_start", shards=len(expected_shards))
    _verify_planned_shards(
        expected_shards,
        sorted((SCRATCH / RUN_ID / "cytotable").glob("*.parquet")),
        sorted((RUN_DIR / "crops" / "cells").glob("*.parquet")),
        sorted((RUN_DIR / "profiles" / "morphem" / "raw").glob("*.parquet")),
        sorted(SCRATCH.glob(f"{RUN_ID}/*/output/*.sqlite")),
        quality=sorted((RUN_DIR / QUALITY_DIR).glob("**/*.parquet")),
    )
    log_stage("complete_full stage=validate_shards_done", shards=len(expected_shards))
    summaries = []
    fusion: dict | None = None
    log_stage("complete_full stage=validate_plates_start", plates=len(expected))
    for plate_id in sorted(expected):
        result = json.loads(
            (RUN_DIR / "qc" / "plates" / f"{plate_id}.json").read_text()
        )
        plan = json.loads((RUN_DIR / "plate-plans" / f"{plate_id}.json").read_text())
        summaries.extend(_verify_completed_plate(plate_id, plan, result))
        fusion = _accumulate_fusion(fusion, result["fusion"])
    assert fusion is not None
    log_stage("complete_full stage=validate_plates_done", plates=len(expected))
    log_stage("complete_full stage=write_summaries_start")
    write_fusion_sidecar(RUN_DIR, fusion)
    write_run_summary(
        RunSummary(
            run_id=RUN_ID,
            plates=summaries,
            validation={"passed": True, "plates_checked": len(expected)},
        ),
        RUN_DIR / "run_summary.json",
    )
    log_stage("complete_full stage=write_summaries_done")
    # Clear the success marker BEFORE rebuilding: build_run_catalog removes
    # the existing catalog first, so a failed rebuild retry must not leave
    # a stale _SUCCESS beside a deleted/partial catalog.
    if (RUN_DIR / "_SUCCESS").exists():
        (RUN_DIR / "_SUCCESS").unlink()
        log_stage("complete_full stage=stale_marker_cleared")
    log_stage("complete_full stage=catalog_start")
    catalog_result = build_run_catalog(
        run_root=RUN_DIR,
        catalog_path=RUN_DIR / "catalog" / "run.ducklake",
        data_path=RUN_DIR / "catalog" / "ducklake_data",
    )
    _verify_quality_registered(catalog_result)
    log_stage("complete_full stage=catalog_done")
    _write_run_json(catalog_result)
    log_stage("complete_full stage=run_json_written")
    (RUN_DIR / "_SUCCESS").write_text(RUN_ID + "\n")
    _finalize_run_json()
    log_stage("complete_full stage=success_marker_written")
    _log(f"full run complete: {len(expected)} plates -> {RUN_DIR}")


def cmd_publish() -> None:
    """Publish a pilot only after its baseline and projection finish."""
    from rerx.catalog import build_run_catalog

    if not (RUN_DIR / "run_summary.json").is_file():
        raise FileNotFoundError("finalize must write run_summary.json before publish")
    if not (
        RUN_DIR
        / "baseline"
        / "recursion_site_embeddings"
        / "recursion_site_embeddings.parquet"
    ).is_file():
        raise FileNotFoundError("Recursion baseline must complete before publish")
    for profiler in ("cellprofiler", "morphem"):
        if not list((RUN_DIR / "projection" / profiler).glob("**/scores.parquet")):
            raise FileNotFoundError(f"missing {profiler} projection scores")
    # Clear the success marker BEFORE rebuilding: build_run_catalog removes
    # the existing catalog first, so a failed rebuild retry must not leave
    # a stale _SUCCESS beside a deleted/partial catalog.
    if (RUN_DIR / "_SUCCESS").exists():
        (RUN_DIR / "_SUCCESS").unlink()
    catalog_result = build_run_catalog(
        run_root=RUN_DIR,
        catalog_path=RUN_DIR / "catalog" / "run.ducklake",
        data_path=RUN_DIR / "catalog" / "ducklake_data",
    )
    _verify_quality_registered(catalog_result)
    _write_run_json(catalog_result)
    (RUN_DIR / "_SUCCESS").write_text(RUN_ID + "\n")
    _finalize_run_json()
    _log(f"run complete: {RUN_DIR}")


def cmd_finalize() -> None:
    """Finalize (annotate/normalize/select/buscar), fuse, validate, catalog.

    Streaming at every stage (no whole-dataset frames in memory):

    - CP profiles stream per plate straight from the shard parquets.
    - The MorphEm raw shards are partitioned once, plate by plate
      (each plate's rows are the only ones in memory), then finalized
      per plate from that partitioned layout.
    - Fusion pairs CP and MorphEm tables per plate and writes each
      fused partition immediately.
    - Validation runs one shard at a time (crop join + JPEG decode
      against that shard's own profile shard).
    - The catalog build globs paths only (DuckDB reads files
      lazily).
    """
    import pandas as pd

    from rerx.qc_notebook import build_crop_review_notebook
    from rerx.run_summary import RunSummary, write_run_summary
    from rerx.streaming import iter_partition_frames, iter_shard_partitions

    shard_parquets = sorted((SCRATCH / RUN_ID / "cytotable").glob("*.parquet"))
    morphem_parquets = sorted(
        (RUN_DIR / "profiles" / "morphem" / "raw").glob("*.parquet")
    )
    sqlite_paths = sorted(SCRATCH.glob(f"{RUN_ID}/*/output/*.sqlite"))
    _verify_planned_shards(
        {s["shard_id"] for s in _load_shards()},
        shard_parquets,
        sorted((RUN_DIR / "crops" / "cells").glob("*.parquet")),
        morphem_parquets,
        sqlite_paths,
        quality=sorted((RUN_DIR / QUALITY_DIR).glob("**/*.parquet")),
    )

    plate_summaries: list[PlateSummary] = []

    # 1. Finalize CellProfiler profiles per plate, streamed from the
    #    shard parquets (each plate is its own biological batch).
    #    The durable partitioned raw layout is a required catalog and
    #    buscar input, so write it as the same per-plate pass.
    plate_summaries += _finalize_profiles(
        iter_shard_partitions(shard_parquets), profiler="cellprofiler", buscar=True
    )

    # 1b. Durable raw partitions (catalog + buscar input): written
    #     plate by plate from the same shard parquets, streaming.
    raw_dir = RUN_DIR / "profiles" / "cellprofiler" / "raw"
    for (experiment, plate), frame in iter_shard_partitions(shard_parquets):
        part_dir = raw_dir / f"experiment={experiment}" / f"plate={plate}"
        part_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = part_dir / "profiles.parquet.tmp"
        final_path = part_dir / "profiles.parquet"
        frame.to_parquet(tmp_path, index=False, compression="zstd")
        tmp_path.replace(final_path)

    # 2. MorphEm pass: partition the raw shards plate by plate (only
    #    when every expected morphem shard is present; a partial set
    #    would silently produce incomplete scores).
    morphem_parquets = sorted(
        (RUN_DIR / "profiles" / "morphem" / "raw").glob("*.parquet")
    )
    morphem_shards = {p.stem for p in morphem_parquets}
    expected = {s["shard_id"] for s in _load_shards()}
    if morphem_shards == expected:
        # Crop-carried metadata uses plain lowercase names
        # (Metadata_experiment, Metadata_plate, ...); the shared
        # finalize layer expects the cytotable-style Image_Metadata_*
        # names (annotate_profiles then maps them to
        # Metadata_Experiment/Plate/Well/Site for the site join), so
        # rename at this seam, one shard at a time.
        morphem_partitions = RUN_DIR / "profiles" / "morphem" / "raw_partitioned"
        if morphem_partitions.is_dir():
            # A retried finalize must not retain stale per-shard files.
            shutil.rmtree(morphem_partitions)
        for path in morphem_parquets:
            frame = pd.read_parquet(path).rename(
                columns={
                    "Metadata_experiment": "Image_Metadata_Experiment",
                    "Metadata_plate": "Image_Metadata_Plate",
                    "Metadata_well": "Image_Metadata_Well",
                    "Metadata_site": "Image_Metadata_Site",
                }
            )
            _write_partitioned_shard(frame, morphem_partitions, path.stem)
        _log(f"morphem: partitioned {len(morphem_parquets)} raw shard(s)")
        plate_summaries += _finalize_profiles(
            iter_partition_frames(morphem_partitions),
            profiler="morphem",
            buscar=True,
        )

        # Fused output: early feature-concatenation fusion of the two
        # finalized spaces on Metadata_cell_id (see rerx.fuse).
        # Labeled in profiles/fused/fusion.json ("what kind of fused").
        _fuse_finalized_profiles()
    elif morphem_shards:
        missing = sorted(expected - morphem_shards)
        _log(
            f"morphem finalize skipped: {len(missing)} shard(s) missing "
            f"(e.g. {missing[0]}); rerun after MORPHEM completes"
        )
    else:
        _log("morphem finalize skipped: no morphem shards present")

    # 3. Validation, one shard at a time (see _validate_run_streaming).
    sqlite_paths = sorted(SCRATCH.glob(f"{RUN_ID}/*/output/*.sqlite"))
    validation_summary = _validate_run_streaming(
        shard_parquets,
        sqlite_paths,
        crop_dir=RUN_DIR / "crops" / "cells",
    )

    # 3b. Operational run summary (plan.md: pipeline health, not
    # biology -- shard/plate counts, coSMicQC flag rates, buscar skip
    # reasons, validation results). Separate from the reports/ HTML
    # reports, which answer "what did we discover" instead.
    run_summary = RunSummary(
        run_id=RUN_ID, plates=plate_summaries, validation=validation_summary
    )
    summary_path = write_run_summary(run_summary, RUN_DIR / "run_summary.json")
    _log(f"run summary -> {summary_path} ({run_summary.totals()})")

    # 3c. Human crop spot-check notebook (plan.md section 16/27: "random
    # crop and segmentation QC looks correct"). A convenience output, not
    # a validation gate -- skipped quietly if crops never ran for this
    # run (e.g. a finalize-only rerun).
    try:
        notebook_path = build_crop_review_notebook(run_dir=RUN_DIR)
        _log(f"crop spot-check notebook -> {notebook_path}")
    except FileNotFoundError as exc:
        _log(f"crop spot-check notebook skipped: {exc}")

    # Catalog and success marker are written by publish, after baseline
    # and projection have finished successfully.


def main() -> None:
    parser = argparse.ArgumentParser(prog="rerx-tasks")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("prepare")
    for name in ("cellprofiler", "cytotable", "crops", "quality", "morphem"):
        p = sub.add_parser(name)
        p.add_argument("shard_id")
    download = sub.add_parser("download")
    download.add_argument("shard_id", nargs="?")
    sub.add_parser("finalize")
    finalize_plate_cmd = sub.add_parser("finalize-plate")
    finalize_plate_cmd.add_argument("plate_id")
    sub.add_parser("complete-full")
    sub.add_parser("recursion-buscar")
    sub.add_parser("projection")
    sub.add_parser("publish")
    args = parser.parse_args()

    # Dispatch table keeps main() under the complexity budget as
    # subcommands grow (C901 at 11 branches otherwise).
    shard_commands = ("cellprofiler", "cytotable", "crops", "quality", "morphem")
    no_arg_commands = {
        "prepare": cmd_prepare,
        "finalize": cmd_finalize,
        "complete-full": cmd_complete_full,
        "recursion-buscar": cmd_recursion_buscar,
        "projection": cmd_projection,
        "publish": cmd_publish,
    }
    if args.command == "download":
        cmd_download(args.shard_id)
    elif args.command == "finalize-plate":
        cmd_finalize_plate(args.plate_id)
    elif args.command in shard_commands:
        {
            "cellprofiler": cmd_cellprofiler,
            "cytotable": cmd_cytotable,
            "crops": cmd_crops,
            "quality": cmd_quality,
            "morphem": cmd_morphem,
        }[args.command](args.shard_id)
    else:
        no_arg_commands[args.command]()


if __name__ == "__main__":
    main()
