"""
Capture image quality metrics and DoG features for each RxRx19a site.

This measures the five source channel images directly with cp-anywhere
(``ImageQuality_*`` metrics from its image quality gate) and dogscope
(``DoG_*`` blob features), before and without any segmentation.
CellProfiler's own ``MeasureImageQuality`` only covers the DNA channel,
because five channels would pass the SQLite column limit on ``Per_Image``.
Here the output is Parquet, so every channel is measured.

This module only captures numbers. It does not decide whether an image is
good or bad, and it drops nothing: no calibrated bounds exist yet for these
metrics. Use the table to pick bounds later.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
from PIL import Image

from rerx.metadata import ImageSetID

if TYPE_CHECKING:
    from cp_anywhere.quality import QcProfile

# Channel names follow the NamesAndTypes assignment in pipelines/*.cppipe,
# so ``ImageQuality_*_DNA`` here lines up with CellProfiler's
# ``Image_ImageQuality_*_DNA``.
CHANNEL_NAMES: dict[int, str] = {
    1: "DNA",
    2: "ConA",
    3: "Actin",
    4: "RNA",
    5: "Golgi",
}

IMAGE_QUALITY_ID_COLUMNS: tuple[str, ...] = (
    "Metadata_site_id",
    "Image_Metadata_Experiment",
    "Image_Metadata_Plate",
    "Image_Metadata_Well",
    "Image_Metadata_Site",
)

# cp-anywhere needs a profile to run its quality gate. This one has a bound
# no image can fail, so only the metrics are used and the gate's own
# pass/review/fail answer is never stored.
_CAPTURE_PROFILE_BOUND = -1e300


def _capture_profile() -> "QcProfile":
    from cp_anywhere import quality

    return quality.QcProfile.from_criteria(
        name="rerx-capture-only",
        version="1",
        criteria=[
            quality.QcCriterion("DNA", "MaxIntensity", minimum=_CAPTURE_PROFILE_BOUND)
        ],
    )


def measure_site_quality(images: Mapping[str, np.ndarray]) -> dict[str, object]:
    """
    Measure one site's channel images.

    Parameters
    ----------
    images : Mapping[str, np.ndarray]
        Channel name to a 2D image.

    Returns
    -------
    dict[str, object]
        ``ImageQuality_*`` and ``DoG_*`` values, plus ``quality_error``:
        ``None`` normally, or text when an input is rejected. cp-anywhere
        rejects images that are not 2D or differ in shape. Such a site has
        no measured values at all, because dogscope is not run on it.
        dogscope rejects images it cannot process (for example a side
        shorter than 40 pixels). That site keeps its ``ImageQuality_*``
        values and has no ``DoG_*`` values.
    """
    from cp_anywhere import measure_dog, quality

    report = quality.assess_image(images, _capture_profile())
    structural = [r.detail for r in report.reasons if r.kind == "structural"]
    if structural:
        return {"quality_error": "; ".join(structural)}
    row: dict[str, object] = dict(report.metrics)
    try:
        row.update(measure_dog(images).features["Image"])
        row["quality_error"] = None
    except ValueError as exc:
        row["quality_error"] = f"dogscope: {exc}"
    return row


def _load_site_images(ids: ImageSetID, source_root: Path) -> dict[str, np.ndarray]:
    images = {}
    for channel, name in CHANNEL_NAMES.items():
        path = source_root / ids.image_path(channel)
        if not path.is_file():
            raise FileNotFoundError(
                f"missing w{channel} image for {ids.site_id}: {path}"
            )
        with Image.open(path) as handle:
            images[name] = np.asarray(handle)
    return images


def measure_shard_quality(
    image_sets: Sequence[ImageSetID], source_root: Path
) -> pd.DataFrame:
    """
    Measure every site in a shard and return one row per site.

    Parameters
    ----------
    image_sets : Sequence[ImageSetID]
        The shard's sites.
    source_root : Path
        Root of the staged source PNGs.

    Returns
    -------
    pd.DataFrame
        Identifier columns (``IMAGE_QUALITY_ID_COLUMNS``) first, then the
        measured columns.

    Raises
    ------
    ValueError
        If the shard has no sites.
    FileNotFoundError
        If any channel image is missing.
    """
    if not image_sets:
        raise ValueError("no sites to measure")
    rows = []
    for ids in image_sets:
        row: dict[str, object] = {
            "Metadata_site_id": ids.site_id,
            "Image_Metadata_Experiment": ids.experiment,
            "Image_Metadata_Plate": ids.plate,
            "Image_Metadata_Well": ids.well,
            "Image_Metadata_Site": ids.site,
        }
        row.update(measure_site_quality(_load_site_images(ids, source_root)))
        rows.append(row)
    frame = pd.DataFrame(rows)
    # Fix the Parquet types. A shard with no rejected site would otherwise
    # write ``quality_error`` as an all-null column, which the catalog cannot
    # combine with a shard whose error column holds text.
    frame["quality_error"] = frame["quality_error"].astype("string")
    measured = [
        column
        for column in frame.columns
        if column not in IMAGE_QUALITY_ID_COLUMNS and column != "quality_error"
    ]
    frame[measured] = frame[measured].astype("float64")
    return frame
