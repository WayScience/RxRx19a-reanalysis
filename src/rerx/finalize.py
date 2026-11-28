"""
Per-plate finalize batch: annotate, normalize, select, QC gate, buscar.

Implements the compute-scaling half of plan.md sections 18-19: a full
RxRx19a run spans many plates, and each plate is its own biological batch
(its own control population), so annotate/normalize/feature_select/buscar
all run per plate rather than concatenating the whole dataset into memory
(mirrors the storage partitioning in :func:`rerx.cytotable.plate_partitions`
/ :func:`rerx.cytotable.write_partitioned_profiles`, plan.md section 24).

This module also runs a biological QC check
(:func:`rerx.validate.check_control_separation`) before buscar and reports
it, but no longer uses it to gate buscar: a median |Cohen's d| across all
features is too strict a bar (RxRx19a plates can have real signal in a
handful of features while most don't move), so buscar always gets a
chance to run. buscar's own ``calculate_buscar_scores`` can still raise
when a plate's mock and disease controls have no separating morphology
feature at all (empty on-signature -> a zero-row Earth Mover's Distance
computation); that case is caught and recorded as a skip reason rather
than allowed to crash the whole run.
"""

from dataclasses import dataclass
from functools import partial
from pathlib import Path

import pandas as pd

from rerx.buscar import BuscarConfig, PlateBuscarResult, run_buscar_for_plate
from rerx.diagnostics import stage
from rerx.pycytominer import add_perturbation_column, annotate_profiles
from rerx.pycytominer import drop_flagged_outliers as _drop_flagged_outliers
from rerx.pycytominer import flag_outliers as _flag_outliers
from rerx.pycytominer import normalize_profiles as _normalize_profiles
from rerx.pycytominer import select_features as _select_features
from rerx.validate import ControlSeparationResult, check_control_separation


@dataclass(frozen=True)
class PlateFinalizeResult:
    """
    Outcome of finalizing one plate's cell profiles.

    Attributes
    ----------
    experiment : str
        Plate's experiment id.
    plate : str
        Plate id.
    annotated : pd.DataFrame
        Profiles after :func:`rerx.pycytominer.annotate_profiles` and
        :func:`rerx.pycytominer.add_perturbation_column`.
    normalized : pd.DataFrame
        Output of :func:`rerx.pycytominer.normalize_profiles`.
    normalized_path : Path
        Where the normalized profiles were written.
    feature_selected : pd.DataFrame
        Output of :func:`rerx.pycytominer.select_features`.
    feature_selected_path : Path
        Where the feature-selected profiles were written.
    control_separation : ControlSeparationResult | None
        Biological QC gate result for this plate.
    buscar : PlateBuscarResult | None
        buscar signatures/scores for this plate, or ``None`` if skipped.
    buscar_skipped_reason : str | None
        Why buscar was skipped (e.g. failed control separation, or a
        real buscar error caught after the gate still let a bad case
        through), or ``None`` if it ran.
    n_cells_flagged_outlier : int
        Cells coSMicQC flagged (any threshold set) and dropped before
        normalization (plan.md section 18, step 2). 0 when the default
        nuclei QC thresholds don't apply (e.g. MorphEm profiles).
    """

    experiment: str
    plate: str
    annotated: pd.DataFrame
    normalized: pd.DataFrame
    normalized_path: Path
    feature_selected: pd.DataFrame
    feature_selected_path: Path
    control_separation: ControlSeparationResult | None
    buscar: PlateBuscarResult | None
    buscar_skipped_reason: str | None
    n_cells_flagged_outlier: int = 0
    n_cells_normalized: int = 0
    n_cells_feature_selected: int = 0
    n_feature_selected_cols: int = 0

    def __post_init__(self) -> None:
        # keep_frames=True callers never set the count fields, so derive
        # them from the frames; keep_frames=False callers get the real
        # counts (frames are empty by design) and keep them.
        if self.n_cells_normalized == 0 and len(self.normalized) > 0:
            object.__setattr__(self, "n_cells_normalized", len(self.normalized))
        if self.n_cells_feature_selected == 0 and len(self.feature_selected) > 0:
            object.__setattr__(
                self, "n_cells_feature_selected", len(self.feature_selected)
            )
        if self.n_feature_selected_cols == 0 and len(self.feature_selected.columns) > 0:
            object.__setattr__(
                self, "n_feature_selected_cols", self.feature_selected.shape[1]
            )


def _buscar_skip_reason(
    control_separation: ControlSeparationResult, run_buscar: bool
) -> str | None:
    """Describe why buscar won't run, or ``None`` if it should be attempted.

    Control separation (median |Cohen's d|) is reported but no longer
    blocks buscar: it's kept on ``control_separation`` for QC visibility,
    not used as a gate here.
    """
    if not run_buscar:
        return "run_buscar=False"
    if control_separation.skipped:
        return "control separation check was skipped (missing data)"
    return None


def finalize_plate(  # noqa: PLR0913, PLR0917
    raw_profiles: pd.DataFrame,
    site_metadata: pd.DataFrame,
    run_dir: Path,
    experiment: str,
    plate: str,
    buscar_config: BuscarConfig | None = None,
    run_buscar: bool = True,
    profiler: str = "cellprofiler",
    keep_frames: bool = True,
) -> PlateFinalizeResult:
    """
    Run the full per-plate finalize batch: annotate through buscar.

    Parameters
    ----------
    raw_profiles : pd.DataFrame
        One plate's merged CytoTable output (see
        :func:`rerx.cytotable.write_partitioned_profiles`'s per-plate
        groups, or :func:`rerx.cytotable.plate_partitions` directly).
    site_metadata : pd.DataFrame
        Parsed RxRx19a metadata for this plate's sites (see
        :func:`rerx.metadata.parse_metadata`).
    run_dir : Path
        Run directory; outputs land under
        ``profiles/<profiler>/{normalized,feature_selected}/experiment=<e>/plate=<p>/``
        and ``buscar/<profiler>/experiment=<e>/plate=<p>/``.
    experiment : str
        Plate's experiment id.
    plate : str
        Plate id.
    buscar_config : BuscarConfig | None
        buscar scoring configuration. Defaults to ``BuscarConfig()``.
    run_buscar : bool
        Whether to attempt buscar at all. When ``False``, only
        annotate/normalize/select_features run (useful for a fast
        per-shard partial finalize before every arm is present).
    profiler : str
        Feature source sub-tree: ``"cellprofiler"`` or ``"morphem"``.
        Selects the output paths (and the buscar feature pool comes
        from the profiles themselves either way).
    keep_frames : bool
        When ``True`` (default, for tests and interactive use) the
        result carries the annotated/normalized/feature_selected
        frames. When ``False`` (production, full-scale plates) the
        intermediate frames are freed as soon as their counts are
        recorded so peak memory stays near one frame instead of six.

    Returns
    -------
    PlateFinalizeResult
        Every artifact and QC result produced for this plate.
    """
    run_dir = Path(run_dir)
    part_dir = f"experiment={experiment}/plate={plate}"

    plate_stage = partial(stage, experiment=experiment, plate=plate, profiler=profiler)
    with plate_stage("annotate", shape=raw_profiles.shape) as progress:
        annotated = annotate_profiles(raw_profiles, site_metadata)
        progress.shape = annotated.shape
    with plate_stage("add_perturbation", shape=annotated.shape) as progress:
        annotated = add_perturbation_column(annotated)
        progress.shape = annotated.shape

    # coSMicQC outlier flag + filter, before normalization (plan.md
    # section 18, steps 2-4): flag_outliers is a no-op when the default
    # nuclei QC thresholds don't apply (e.g. MorphEm profiles have no
    # Nuclei_AreaShape_* columns), so n_cells_flagged_outlier stays 0.
    n_before_qc = len(annotated)
    with plate_stage("qc_flag", shape=annotated.shape) as progress:
        flagged = _flag_outliers(annotated)
        progress.shape = flagged.shape
    with plate_stage("qc_filter", shape=flagged.shape) as progress:
        filtered = _drop_flagged_outliers(flagged)
        progress.shape = filtered.shape
    n_cells_flagged_outlier = n_before_qc - len(filtered)
    if not keep_frames:
        # A full-scale plate can need tens of GB per frame; the flag and
        # filter outputs duplicate the annotated frame, so drop the
        # intermediates as soon as their counts are recorded.
        del flagged
        annotated = pd.DataFrame()

    normalized_path = (
        run_dir / "profiles" / profiler / "normalized" / part_dir / "profiles.parquet"
    )
    with plate_stage("normalize", shape=filtered.shape) as progress:
        normalized = _normalize_profiles(filtered, normalized_path)
        progress.shape = normalized.shape
    if not keep_frames:
        del filtered

    feature_selected_path = (
        run_dir
        / "profiles"
        / profiler
        / "feature_selected"
        / part_dir
        / "profiles.parquet"
    )
    with plate_stage("feature_selection", shape=normalized.shape) as progress:
        feature_selected = _select_features(normalized, feature_selected_path)
        progress.shape = feature_selected.shape

    with plate_stage("control_separation", shape=normalized.shape):
        control_separation = check_control_separation(normalized)

    buscar_result: PlateBuscarResult | None = None
    buscar_skipped_reason: str | None = None
    try:
        with plate_stage("buscar", shape=normalized.shape) as progress:
            buscar_skipped_reason = _buscar_skip_reason(control_separation, run_buscar)
            if buscar_skipped_reason is None:
                buscar_dest = run_dir / "buscar" / profiler / part_dir
                buscar_result = run_buscar_for_plate(
                    normalized,
                    buscar_dest,
                    experiment=experiment,
                    plate=plate,
                    profiler=profiler,
                    config=buscar_config,
                )
            if buscar_skipped_reason is not None:
                progress.outcome = f"skipped: {buscar_skipped_reason}"
    except (ValueError, ZeroDivisionError) as exc:
        # Preserve the existing biological edge-case fallback, after the
        # stage context logs the failure (including for handled exceptions).
        buscar_skipped_reason = f"buscar raised {exc.__class__.__name__}: {exc}"

    with plate_stage("finish", shape=feature_selected.shape):
        n_cells_normalized, (n_cells_feature_selected, n_feature_selected_cols) = (
            len(normalized),
            feature_selected.shape,
        )
        if not keep_frames:
            # buscar and the QC gate are the last in-memory consumers of
            # the normalized frame; capture counts before freeing frames.
            normalized = pd.DataFrame()
            feature_selected = pd.DataFrame()

        return PlateFinalizeResult(
            experiment=experiment,
            plate=plate,
            annotated=annotated,
            normalized=normalized,
            normalized_path=normalized_path,
            feature_selected=feature_selected,
            feature_selected_path=feature_selected_path,
            control_separation=control_separation,
            buscar=buscar_result,
            buscar_skipped_reason=buscar_skipped_reason,
            n_cells_flagged_outlier=n_cells_flagged_outlier,
            n_cells_normalized=n_cells_normalized,
            n_cells_feature_selected=n_cells_feature_selected,
            n_feature_selected_cols=n_feature_selected_cols,
        )
