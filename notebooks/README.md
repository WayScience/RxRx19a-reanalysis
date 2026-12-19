# ReRx notebooks

Exploration and analysis notebooks (plan.md's suggested repo shape:
"Use notebooks only for exploration and final analysis").

Notebooks are committed **with their outputs embedded** -- same
convention as the reports (self-contained snapshots that open anywhere,
no run directory needed). Re-running one locally needs the inputs noted
per notebook.

## segmentation_compare.ipynb

The side-by-side visual comparison behind the segmentation-thresholding
decision (see `reports/segmentation_check.html` and
`reports/decisions.html`): DNA (w1) images with mask boundaries for
Cellpose and every CellProfiler nuclei-thresholding variant (Robust
Background, Otsu, Minimum Cross-Entropy, Adaptive) on the same six real
pilot sites (AA02, AA08, AA09, AA16, E08, E16; AA08/E08 are the dim
wells).

- `comparison_meta.json` — the table the notebook renders (kept next to
  it, with the embedded outputs already showing it).
- Regenerate everything (overlays, metadata, notebook) with
  `scripts/segmentation_cytodataframe_compare.py` — needs the source
  PNGs, Cellpose masks, and the four CellProfiler variant masks; see
  that script's docstring. The rendered outputs are committed so the
  comparison is reviewable without rerunning.

## qc_threshold_comparison.ipynb

Checks `rerx.qc_pycytominer.RXRX19A_QC_THRESHOLDS` (this project's adoption
of coSMicQC's current default QC conditions -- clustered_nuclei,
low_solidity_nuclei, cells_multiple_nuclei; see that constant's docstring
in `src/rerx/qc_pycytominer.py` for provenance and the older Area/FormFactor/
Eccentricity thresholds it replaced) against real raw CytoTable profiles
from an HRCE plate and a VERO plate:

- a plain-language description of each condition (features, threshold,
  what it's meant to catch)
- a summary table of % of cells flagged per condition
- a per-condition distribution plot in that condition's own feature
  units (not one generic axis for all three), with the raw-scale
  threshold drawn in
- the actual point of this notebook: real DNA-channel crops of flagged
  cells, next to crops of cells no condition flagged, rendered via
  `CytoDataFrame` with two outlines baked into every crop -- cyan for the
  real exported "Cells" segmentation footprint, yellow for a make-shift
  nucleus boundary (Otsu-threshold the DNA signal within it) -- so the
  thresholds can be visually confirmed against the actual segmentation,
  not trusted from percentages alone.
- `cosmicqc.find_outliers`'s own printed report per condition (count,
  percent, and the real min/max value range of what each threshold
  actually caught).

**To change a threshold based on what you see in this notebook**: edit
the z-score value(s) in `RXRX19A_QC_THRESHOLDS` in
`src/rerx/qc_pycytominer.py` (that docstring explains what each
condition/value means and the reasoning behind the current ones), then
regenerate and re-commit this notebook:

```shell
uv run python scripts/qc_threshold_comparison.py \
    --run-dir /path/to/run --out /tmp/qc_threshold_comparison.py
uvx ruff check --fix /tmp/qc_threshold_comparison.py
uvx ruff format /tmp/qc_threshold_comparison.py
uv run --group notebooks jupytext --to notebook --set-kernel python3 \
    --execute /tmp/qc_threshold_comparison.py \
    -o notebooks/qc_threshold_comparison.ipynb
```

The `ruff` steps matter: this notebook is committed (with its outputs),
so its embedded code must also pass the repo's pre-commit ruff checks --
the generator template is written to pass on its own, but `repr()`'d
dynamic content (e.g. the plates dict) can still come out single-quoted,
so always run ruff on the generated `.py` before pairing it into a
notebook.

The intermediate `.py` is a scratch file (same pattern as
`scripts/segmentation_cytodataframe_compare.py`, whose intermediate
`.py` also never lands in `notebooks/`) -- only the executed `.ipynb`,
with its outputs embedded, is committed, so the comparison is reviewable
without rerunning. Re-run this check (and recommit) whenever the
thresholds change or segmentation is rerun (see
`pipelines/rxrx19a_updated.cppipe`) -- it is not expected to stay
accurate forever the way `segmentation_compare.ipynb`'s one-time
decision snapshot is.
