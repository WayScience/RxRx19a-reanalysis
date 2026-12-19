"""
Tests for the image quality capture module.
"""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from PIL import Image

from rerx.catalog import build_run_catalog
from rerx.image_quality import (
    CHANNEL_NAMES,
    IMAGE_QUALITY_ID_COLUMNS,
    measure_shard_quality,
    measure_site_quality,
)
from rerx.metadata import ImageSetID


def _channels(seed: int = 0, size: int = 128) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    return {
        name: rng.integers(0, 255, (size, size), dtype=np.uint8)
        for name in CHANNEL_NAMES.values()
    }


def _stage_site(root: Path, ids: ImageSetID, seed: int = 0) -> None:
    for channel, name in CHANNEL_NAMES.items():
        path = root / ids.image_path(channel)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(_channels(seed)[name]).save(path)


def test_channel_names_follow_the_pipeline_assignment() -> None:
    assert CHANNEL_NAMES == {1: "DNA", 2: "ConA", 3: "Actin", 4: "RNA", 5: "Golgi"}


def test_site_quality_has_cp_anywhere_metrics_for_every_channel() -> None:
    row = measure_site_quality(_channels())
    for name in CHANNEL_NAMES.values():
        assert f"ImageQuality_FocusScore_{name}" in row
    assert row["quality_error"] is None


def test_site_quality_has_dogscope_features_for_every_channel() -> None:
    row = measure_site_quality(_channels())
    for name in CHANNEL_NAMES.values():
        assert f"DoG_BrightBlobCount_{name}" in row


def test_site_quality_is_deterministic() -> None:
    assert measure_site_quality(_channels(3)) == measure_site_quality(_channels(3))


def test_site_quality_does_not_decide_pass_or_fail() -> None:
    row = measure_site_quality(_channels())
    assert not {"status", "quality_status", "criteria_failed"} & row.keys()


def test_blank_images_still_get_a_row_without_an_error() -> None:
    blank = {
        name: np.zeros((64, 64), dtype=np.uint8) for name in CHANNEL_NAMES.values()
    }
    row = measure_site_quality(blank)
    assert row["quality_error"] is None
    assert "ImageQuality_FocusScore_DNA" in row


def test_mismatched_channel_shapes_are_recorded_not_raised() -> None:
    images = _channels()
    images["Actin"] = images["Actin"][:50]
    row = measure_site_quality(images)
    error = str(row["quality_error"])
    assert "Actin" in error
    assert "shape" in error


def test_rejected_site_skips_dog_even_when_a_channel_is_too_short_for_it() -> None:
    images = _channels()
    images["Actin"] = images["Actin"][:32]  # below dogscope's 40-pixel minimum
    row = measure_site_quality(images)
    assert "Actin" in str(row["quality_error"])
    assert not [key for key in row if key.startswith(("DoG_", "ImageQuality_"))]


def test_non_2d_images_are_recorded_not_raised() -> None:
    images = {
        name: np.zeros((64, 64, 3), dtype=np.uint8) for name in CHANNEL_NAMES.values()
    }
    row = measure_site_quality(images)
    assert row["quality_error"] is not None


def test_dog_rejection_of_accepted_images_is_recorded_not_raised() -> None:
    small = _channels(size=30)  # cp-anywhere accepts these, dogscope does not
    row = measure_site_quality(small)
    assert "dogscope" in str(row["quality_error"])
    assert "ImageQuality_FocusScore_DNA" in row
    assert not [key for key in row if key.startswith("DoG_")]


def test_shard_quality_has_one_row_per_site_with_ids(tmp_path: Path) -> None:
    sites = [
        ImageSetID("HRCE-1", "2", "A01", 1),
        ImageSetID("HRCE-1", "2", "A01", 2),
    ]
    for seed, ids in enumerate(sites):
        _stage_site(tmp_path, ids, seed)
    frame = measure_shard_quality(sites, tmp_path)
    assert list(frame.columns[: len(IMAGE_QUALITY_ID_COLUMNS)]) == list(
        IMAGE_QUALITY_ID_COLUMNS
    )
    assert frame["Metadata_site_id"].tolist() == ["HRCE-1_2_A01_1", "HRCE-1_2_A01_2"]
    assert frame["Image_Metadata_Experiment"].unique().tolist() == ["HRCE-1"]
    assert frame["Image_Metadata_Plate"].unique().tolist() == ["2"]
    assert frame["Image_Metadata_Site"].tolist() == [1, 2]
    assert frame["Metadata_site_id"].is_unique


def test_shard_quality_matches_measuring_the_site_directly(tmp_path: Path) -> None:
    ids = ImageSetID("HRCE-1", "2", "B02", 3)
    _stage_site(tmp_path, ids, 5)
    frame = measure_shard_quality([ids], tmp_path)
    direct = measure_site_quality(_channels(5))
    for column in ("ImageQuality_FocusScore_DNA", "DoG_BrightBlobCount_Golgi"):
        assert frame.loc[0, column] == pytest.approx(direct[column])


def test_shard_quality_fails_loudly_on_a_missing_image(tmp_path: Path) -> None:
    ids = ImageSetID("HRCE-1", "2", "A01", 1)
    _stage_site(tmp_path, ids)
    (tmp_path / ids.image_path(4)).unlink()
    with pytest.raises(FileNotFoundError, match="w4"):
        measure_shard_quality([ids], tmp_path)


def test_shard_quality_rejects_an_empty_shard(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no sites"):
        measure_shard_quality([], tmp_path)


def test_shard_quality_frame_round_trips_through_parquet(tmp_path: Path) -> None:
    ids = ImageSetID("HRCE-1", "2", "A01", 1)
    _stage_site(tmp_path, ids)
    frame = measure_shard_quality([ids], tmp_path)
    frame.to_parquet(tmp_path / "q.parquet", index=False)
    assert pd.read_parquet(tmp_path / "q.parquet").shape == frame.shape


def test_catalog_registers_shards_with_and_without_rejected_sites(
    tmp_path: Path,
) -> None:
    """A rejected site in one shard must not stop the catalog mapping the table."""
    good_site = ImageSetID("HRCE-1", "2", "A01", 1)
    bad_site = ImageSetID("HRCE-1", "2", "A01", 2)
    _stage_site(tmp_path / "source", good_site, 1)
    _stage_site(tmp_path / "source", bad_site, 2)
    short = tmp_path / "source" / bad_site.image_path(3)
    Image.fromarray(np.zeros((32, 128), dtype=np.uint8)).save(short)  # wrong shape

    run = tmp_path / "run"
    partition = (
        run / "quality_control" / "image_quality" / "experiment=HRCE-1" / "plate=2"
    )
    partition.mkdir(parents=True)
    for shard_id, site in (("s-0000", good_site), ("s-0001", bad_site)):
        frame = measure_shard_quality([site], tmp_path / "source")
        frame.to_parquet(partition / f"{shard_id}.parquet", index=False)

    result = build_run_catalog(run, tmp_path / "c.ducklake", tmp_path / "data")

    table = next(t for t in result.tables if t.table == "image_quality")
    assert table.row_count == 2
