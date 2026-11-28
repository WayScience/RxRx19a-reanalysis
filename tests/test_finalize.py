"""
Tests for the finalize module (per-plate batch orchestration).
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import rerx.finalize as finalize_module
from rerx.finalize import PlateFinalizeResult, finalize_plate


def _plate_raw_profiles(well_prefix: str = "A") -> pd.DataFrame:
    rng = np.random.default_rng(0)
    n_cells_per_well = 10
    rows = []
    wells = [
        (f"{well_prefix}01", "Mock", None, None),
        (f"{well_prefix}02", "Active SARS-CoV-2", None, None),
        (f"{well_prefix}03", "Active SARS-CoV-2", "Remdesivir (GS-5734)", "1.0"),
    ]
    for well, disease, treatment, conc in wells:
        shift = 0.0 if disease == "Mock" else 5.0
        for cell_idx in range(n_cells_per_well):
            rows.append(
                {
                    "Metadata_cell_id": f"{well}_c{cell_idx}",
                    "Image_Metadata_Experiment": "HRCE-1",
                    "Image_Metadata_Plate": "25",
                    "Image_Metadata_Well": well,
                    "Image_Metadata_Site": 1,
                    "Cells_AreaShape_Area": rng.normal(shift, 1.0),
                    "Cells_Intensity_MeanIntensity_DNA": rng.normal(shift, 1.0),
                    # Never separates mock vs. disease -- an off-signature
                    # feature, matching real profiles where most of the
                    # ~1500 features don't move for a given perturbation.
                    "Cells_AreaShape_Perimeter": rng.normal(0.0, 1.0),
                    "_disease_condition": disease,
                    "_treatment": treatment,
                    "_treatment_conc": conc,
                }
            )
    df = pd.DataFrame(rows)
    return df


def _site_metadata() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "experiment": "HRCE-1",
                "plate": "25",
                "well": "A01",
                "site": 1,
                "disease_condition": "Mock",
                "treatment": None,
                "treatment_conc": None,
            },
            {
                "experiment": "HRCE-1",
                "plate": "25",
                "well": "A02",
                "site": 1,
                "disease_condition": "Active SARS-CoV-2",
                "treatment": None,
                "treatment_conc": None,
            },
            {
                "experiment": "HRCE-1",
                "plate": "25",
                "well": "A03",
                "site": 1,
                "disease_condition": "Active SARS-CoV-2",
                "treatment": "Remdesivir (GS-5734)",
                "treatment_conc": "1.0",
            },
        ]
    )


def test_finalize_plate_writes_all_stages(tmp_path: Path) -> None:
    raw = _plate_raw_profiles().drop(
        columns=["_disease_condition", "_treatment", "_treatment_conc"]
    )
    site_metadata = _site_metadata()
    run_dir = tmp_path / "run"

    result = finalize_plate(
        raw_profiles=raw,
        site_metadata=site_metadata,
        run_dir=run_dir,
        experiment="HRCE-1",
        plate="25",
    )

    assert isinstance(result, PlateFinalizeResult)
    assert result.normalized_path.is_file()
    assert result.feature_selected_path.is_file()
    assert result.buscar is not None
    assert result.buscar.signatures_path.is_file()
    assert result.buscar.scores_path.is_file()
    assert "Metadata_perturbation" in result.normalized.columns
    assert result.control_separation is not None


def test_finalize_plate_control_separation_flags_bad_plate(tmp_path: Path) -> None:
    # Same distribution for every well -> mock and disease controls
    # overlap, so buscar has no on-signature and is skipped rather than
    # crashing.
    rng = np.random.default_rng(1)
    rows = []
    for well, disease in [("A01", "Mock"), ("A02", "Active SARS-CoV-2")]:
        for cell_idx in range(30):
            rows.append(
                {
                    "Metadata_cell_id": f"{well}_c{cell_idx}",
                    "Image_Metadata_Experiment": "HRCE-1",
                    "Image_Metadata_Plate": "25",
                    "Image_Metadata_Well": well,
                    "Image_Metadata_Site": 1,
                    "Cells_AreaShape_Area": rng.normal(0.0, 1.0),
                }
            )
    raw = pd.DataFrame(rows)
    site_metadata = pd.DataFrame(
        [
            {
                "experiment": "HRCE-1",
                "plate": "25",
                "well": "A01",
                "site": 1,
                "disease_condition": "Mock",
                "treatment": None,
                "treatment_conc": None,
            },
            {
                "experiment": "HRCE-1",
                "plate": "25",
                "well": "A02",
                "site": 1,
                "disease_condition": "Active SARS-CoV-2",
                "treatment": None,
                "treatment_conc": None,
            },
        ]
    )
    run_dir = tmp_path / "run"

    result = finalize_plate(
        raw_profiles=raw,
        site_metadata=site_metadata,
        run_dir=run_dir,
        experiment="HRCE-1",
        plate="25",
    )

    assert result.control_separation is not None
    assert not result.control_separation.passed
    assert result.buscar is None
    assert result.buscar_skipped_reason is not None


def test_finalize_plate_runs_buscar_despite_weak_median_effect_size(
    tmp_path: Path,
) -> None:
    # One feature separates strongly but nine don't, so the *median*
    # Cohen's d across all ten features fails the 0.5 threshold even
    # though buscar's own per-feature signature detection has plenty to
    # work with. The gate must not block buscar here (issue #19): a
    # weak aggregate shouldn't stop a plate that still has usable signal.
    rng = np.random.default_rng(0)
    n_cells_per_well = 10
    n_noise_features = 9
    rows = []
    for well, disease in [("A01", "Mock"), ("A02", "Active SARS-CoV-2")]:
        shift = 0.0 if disease == "Mock" else 5.0
        for cell_idx in range(n_cells_per_well):
            row = {
                "Metadata_cell_id": f"{well}_c{cell_idx}",
                "Image_Metadata_Experiment": "HRCE-1",
                "Image_Metadata_Plate": "25",
                "Image_Metadata_Well": well,
                "Image_Metadata_Site": 1,
                "Cells_AreaShape_Area": rng.normal(shift, 1.0),
            }
            for i in range(n_noise_features):
                row[f"Cells_Noise_{i}"] = rng.normal(0.0, 1.0)
            rows.append(row)
    raw = pd.DataFrame(rows)
    site_metadata = pd.DataFrame(
        [
            {
                "experiment": "HRCE-1",
                "plate": "25",
                "well": "A01",
                "site": 1,
                "disease_condition": "Mock",
                "treatment": None,
                "treatment_conc": None,
            },
            {
                "experiment": "HRCE-1",
                "plate": "25",
                "well": "A02",
                "site": 1,
                "disease_condition": "Active SARS-CoV-2",
                "treatment": None,
                "treatment_conc": None,
            },
        ]
    )

    result = finalize_plate(
        raw_profiles=raw,
        site_metadata=site_metadata,
        run_dir=tmp_path / "run",
        experiment="HRCE-1",
        plate="25",
    )

    assert result.control_separation is not None
    # The gate's own threshold isn't met, confirming this plate would
    # have been skipped under the old blocking behavior ...
    assert not result.control_separation.passed
    # ... but buscar still runs and scores it under the new gate.
    assert result.buscar is not None
    assert result.buscar_skipped_reason is None


def test_finalize_plate_keep_frames_false_frees_frames_but_keeps_counts(
    tmp_path: Path,
) -> None:
    # Production plates OOM'd when annotated/normalized/feature_selected
    # all stayed live; keep_frames=False frees them but must still report
    # true counts (the run summary reads the count fields, not the frames).
    raw = _plate_raw_profiles().drop(
        columns=["_disease_condition", "_treatment", "_treatment_conc"]
    )
    result = finalize_plate(
        raw_profiles=raw,
        site_metadata=_site_metadata(),
        run_dir=tmp_path / "run",
        experiment="HRCE-1",
        plate="25",
        keep_frames=False,
    )
    assert len(result.annotated) == 0
    assert len(result.normalized) == 0
    assert len(result.feature_selected) == 0
    assert result.n_cells_normalized == len(raw) - result.n_cells_flagged_outlier
    assert result.n_cells_feature_selected > 0
    assert result.n_feature_selected_cols > 0
    assert result.normalized_path.is_file()
    assert result.feature_selected_path.is_file()
    assert result.buscar is not None


def test_finalize_plate_buscar_keeps_profiler_label(tmp_path: Path) -> None:
    # buscar outputs must carry the profiler the plate was finalized
    # with (summary filename + "profiler" field), not the default label.
    raw = _plate_raw_profiles().drop(
        columns=["_disease_condition", "_treatment", "_treatment_conc"]
    )
    result = finalize_plate(
        raw_profiles=raw,
        site_metadata=_site_metadata(),
        run_dir=tmp_path / "run",
        experiment="HRCE-1",
        plate="25",
        profiler="morphem",
    )
    assert result.buscar is not None
    summary_path = (
        tmp_path
        / "run"
        / "buscar"
        / "morphem"
        / "experiment=HRCE-1"
        / "plate=25"
        / "morphem_summary.json"
    )
    assert summary_path.is_file()
    assert json.loads(summary_path.read_text())["profiler"] == "morphem"


def test_finalize_plate_flags_and_drops_cosmicqc_outliers(tmp_path: Path) -> None:
    # A plate whose raw profiles include Nuclei_AreaShape_* columns (the
    # real CellProfiler case) must have coSMicQC's default outlier
    # checks run and the flagged cells dropped before normalization.
    rng = np.random.default_rng(2)
    rows = []
    for well, disease in [("A01", "Mock"), ("A02", "Active SARS-CoV-2")]:
        for cell_idx in range(30):
            # One deliberately huge+low-formfactor nucleus per well to
            # trip the "large_nuclei" default threshold set.
            is_outlier = cell_idx == 0
            rows.append(
                {
                    "Metadata_cell_id": f"{well}_c{cell_idx}",
                    "Image_Metadata_Experiment": "HRCE-1",
                    "Image_Metadata_Plate": "25",
                    "Image_Metadata_Well": well,
                    "Image_Metadata_Site": 1,
                    "Cells_AreaShape_Area": rng.normal(0.0, 1.0),
                    "Nuclei_AreaShape_Area": (
                        2000.0 if is_outlier else rng.normal(100.0, 2.0)
                    ),
                    "Nuclei_AreaShape_FormFactor": (
                        0.2 if is_outlier else rng.normal(0.8, 0.01)
                    ),
                    "Nuclei_AreaShape_Eccentricity": rng.normal(0.5, 0.05),
                }
            )
    raw = pd.DataFrame(rows)
    site_metadata = pd.DataFrame(
        [
            {
                "experiment": "HRCE-1",
                "plate": "25",
                "well": "A01",
                "site": 1,
                "disease_condition": "Mock",
                "treatment": None,
                "treatment_conc": None,
            },
            {
                "experiment": "HRCE-1",
                "plate": "25",
                "well": "A02",
                "site": 1,
                "disease_condition": "Active SARS-CoV-2",
                "treatment": None,
                "treatment_conc": None,
            },
        ]
    )

    result = finalize_plate(
        raw_profiles=raw,
        site_metadata=site_metadata,
        run_dir=tmp_path / "run",
        experiment="HRCE-1",
        plate="25",
        run_buscar=False,
    )

    assert result.n_cells_flagged_outlier >= 2
    assert len(result.normalized) == len(raw) - result.n_cells_flagged_outlier
    assert not any(c.startswith("Metadata_cqc_") for c in result.normalized.columns)


@pytest.mark.parametrize("keep_frames", [True, False])
@pytest.mark.parametrize("run_buscar", [True, False])
def test_finalize_logs_stage_boundaries(
    tmp_path: Path, capsys, monkeypatch, keep_frames: bool, run_buscar: bool
) -> None:
    raw = _plate_raw_profiles().drop(
        columns=["_disease_condition", "_treatment", "_treatment_conc"]
    )

    def forbid_memory_scan(*_args: object, **_kwargs: object):
        raise AssertionError("diagnostics must not scan frame contents")

    monkeypatch.setattr(pd.DataFrame, "memory_usage", forbid_memory_scan)
    result = finalize_plate(
        raw,
        _site_metadata(),
        tmp_path,
        "HRCE-1",
        "25",
        profiler="morphem",
        keep_frames=keep_frames,
        run_buscar=run_buscar,
    )
    lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("[rerx ")
    ]
    stages = [
        "annotate",
        "add_perturbation",
        "qc_flag",
        "qc_filter",
        "normalize",
        "feature_selection",
        "control_separation",
        "buscar",
        "finish",
    ]
    assert [
        (line.split("stage=")[1].split()[0], line.split("event=")[1].split()[0])
        for line in lines
    ] == [(stage, event) for stage in stages for event in ("start", "end")]
    for line in lines:
        assert "experiment=HRCE-1 plate=25 profiler=morphem" in line
        assert "rows=30 cols=" in line
        assert "rss_mib=" in line and "peak_rss_mib=" in line
    assert f"cols={raw.shape[1]}" in lines[0]
    assert f"cols={result.n_feature_selected_cols}" in lines[-1]
    if not run_buscar:
        assert "run_buscar=False" in lines[-3]


def test_finalize_logs_failure_before_propagating(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    def fail_normalize(*_args: object, **_kwargs: object):
        output = capsys.readouterr().out
        assert "stage=normalize event=start" in output
        raise RuntimeError("normalization failed")

    monkeypatch.setattr(finalize_module, "_normalize_profiles", fail_normalize)
    raw = _plate_raw_profiles().drop(
        columns=["_disease_condition", "_treatment", "_treatment_conc"]
    )
    with pytest.raises(RuntimeError, match="normalization failed"):
        finalize_plate(raw, _site_metadata(), tmp_path, "HRCE-1", "25")
    output = capsys.readouterr().out
    assert "stage=normalize event=failed" in output
    assert "error=RuntimeError" in output
    assert "stage=feature_selection" not in output


@pytest.mark.parametrize("error", [ValueError("edge case"), ZeroDivisionError("zero")])
def test_finalize_logs_handled_buscar_failure(
    tmp_path: Path, capsys, monkeypatch, error
) -> None:
    def fail_buscar(*_args: object, **_kwargs: object):
        raise error

    monkeypatch.setattr(finalize_module, "run_buscar_for_plate", fail_buscar)
    raw = _plate_raw_profiles().drop(
        columns=["_disease_condition", "_treatment", "_treatment_conc"]
    )
    result = finalize_plate(raw, _site_metadata(), tmp_path, "HRCE-1", "25")
    assert result.buscar is None
    assert (
        result.buscar_skipped_reason == f"buscar raised {type(error).__name__}: {error}"
    )
    output = capsys.readouterr().out
    assert f"error={type(error).__name__}" in output
    assert "stage=buscar event=failed" in output
    assert "stage=buscar event=end" not in output
    assert "stage=finish event=end" in output
