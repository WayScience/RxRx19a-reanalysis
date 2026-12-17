# Segmentation settings comparison

This experiment compares two sets of CellProfiler segmentation settings.
It measures how close cp-anywhere autosegment gets to the newer set.
It does this for an earlier cp-anywhere commit and for the released 0.0.8.
It also tests 0.0.8 on the dim wells of Plate 25.
The spec is in `spec.yaml`.
The [full comparison report](report/index.html) includes counts, overlap scores, and the Plate 25 results.
The [built-in cp-anywhere 0.0.8 AutoSegment report](report/cp-anywhere-0.0.8-autosegment-seeded-fit.html) shows the seeded search that fit the reference masks.
For visual feedback, start with the [image review preview](report/segmentation-image-review-preview.png).
Download the [standalone image review](report/segmentation-image-review.html) and open it in a browser to see the full page offline.

## What it compares

- The original settings: `pipelines/rxrx19a.cppipe` in this repository.
- Jenna Tomkinson's settings from
  [pull request 18](https://github.com/WayScience/RxRx19a-reanalysis/pull/18).
  The scripts read [the updated pipeline](../../pipelines/rxrx19a_updated.cppipe) directly.
  The saved reports use the configuration from commit `719cf90`.
- Real CellProfiler 4.2.8 running Jenna's file is the reference.
  It is a comparison target, not ground truth.

## The samples

`sites.csv` lists 16 sites of human kidney cells (HRCE).
Two plates come from each experiment.
Each plate gives 2 Mock sites and 2 untreated Active SARS-CoV-2 sites.
`prepare_sites.py` picks them with a fixed seed.

`sites_plate25.csv` lists 24 sites of HRCE-1 Plate 25.
Wells AA08 and E08 are dim.
`plate25_cellpose_counts.csv` holds the Cellpose nuclei count of each site.
It comes from the ReRx segmentation check.
The well sums match `plan.md`.

## Rerun it

You need Docker and `uv`.
Start in the ReRx repository root.
Use absolute paths for `<images>`, `<work>`, `<venv>`, and both checkouts.
The work directory must not sit under a hidden folder, because the
CellProfiler Images module skips hidden paths.

The commands that use `<venv>/bin/python` need `cp-anywhere==0.0.8`,
NumPy, SciPy, tifffile, Pillow, and Matplotlib in that environment.
The earlier-version run (step 3) needs a cp-anywhere checkout at commit
`d0d0b16`, with its native extension built.

```bash
# 1. Download the 80 images of the 16 sites.
uv run python experiments/segmentation-comparison/prepare_sites.py \
    --source-root <images> --out experiments/segmentation-comparison/sites.csv

# 2. Run both pipelines in real CellProfiler (segmentation only).
uv run python experiments/segmentation-comparison/run_cellprofiler.py \
    --source-root <images> --work-dir <work>

# 3. Earlier cp-anywhere commit: replays, one-edit tests, autosegment, ladders.
(
    cd <cp-anywhere at d0d0b16> && env -u CONDA_PREFIX uv run --no-sync python \
        <this repo>/experiments/segmentation-comparison/run_cpanywhere.py \
        --source-root <images> --work-dir <work>
)

# 4. cp-anywhere 0.0.8: replays, searches, built-in report, export, and ladder.
<venv>/bin/python experiments/segmentation-comparison/run_cpanywhere_v007.py \
    --source-root <images> --work-dir <work>

# 5. Run the exported pipeline in real CellProfiler.
uv run python experiments/segmentation-comparison/run_cellprofiler_exported.py \
    --pipeline <work>/pipelines/v7_seeded_fit.cppipe --run-id v7_seeded_fit \
    --source-root <images> --work-dir <work>

# 6. Seed and trial-count tests.
<venv>/bin/python experiments/segmentation-comparison/stability_v007.py \
    --source-root <images> --work-dir <work>
<venv>/bin/python experiments/segmentation-comparison/stability_v007.py \
    --source-root <images> --work-dir <work> --seeds 7 --trials 4 8 16 32 \
    --out-name stability_trials_v007.json

# 7. Plate 25: images, the Otsu control, and real CellProfiler runs.
uv run python experiments/segmentation-comparison/prepare_plate25.py \
    --source-root <images> --work-dir <work>
uv run python experiments/segmentation-comparison/run_cellprofiler.py \
    --source-root <images> --work-dir <work> \
    --sites experiments/segmentation-comparison/sites_plate25.csv
for run in original_otsu v7_seeded_fit; do
    uv run python experiments/segmentation-comparison/run_cellprofiler_exported.py \
        --pipeline <work>/pipelines/$run.cppipe --run-id $run \
        --source-root <images> --work-dir <work> \
        --sites experiments/segmentation-comparison/sites_plate25.csv
done

# 8. Plate 25 searches and the one-edit replays.
<venv>/bin/python experiments/segmentation-comparison/run_plate25_v007.py \
    --source-root <images> --work-dir <work>
<venv>/bin/python experiments/segmentation-comparison/floor_probe_plate25.py \
    --source-root <images> --work-dir <work>

# 9. Build the report.
<venv>/bin/python experiments/segmentation-comparison/build_report.py \
    --source-root <images> --work-dir <work> \
    --out experiments/segmentation-comparison/report
```

## Files

### Segmentation image review

The image review is a separate HTML page with six side-by-side crops.
Below each crop, the HTML and PNG show the whole image one panel per row.
In the HTML, select “Whole image” to collapse or expand those panels.
It compares the two configurations in CellProfiler on sites outside the cp-anywhere fit.
It asks reviewers about missed, split, or merged objects and how well the outlines follow the image signal.
The page embeds its images, so you can share the HTML file on its own.
To build it, use the images and CellProfiler masks from steps 2, 5, and 7 and the search summary from step 4.

```bash
<venv>/bin/python experiments/segmentation-comparison/build_image_review.py \
    --source-root <images> --work-dir <work> \
    --out experiments/segmentation-comparison/report/segmentation-image-review.html
```

The report uses crops from [RxRx19a by Recursion](https://www.rxrx.ai/rxrx19a) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
The figures adjust display contrast and add segmentation outlines to the crops.

### Experiment files

| File                           | Role                                                           |
| ------------------------------ | -------------------------------------------------------------- |
| `prepare_sites.py`             | Picks the 16 sites and downloads the images                    |
| `prepare_plate25.py`           | Downloads Plate 25 and builds the Otsu control pipeline        |
| `run_cellprofiler.py`          | Runs the two repository pipelines in the CellProfiler image    |
| `run_cellprofiler_exported.py` | Runs one exported pipeline in the CellProfiler image           |
| `run_cpanywhere.py`            | Earlier cp-anywhere commit: every variant, label images        |
| `run_cpanywhere_v007.py`       | cp-anywhere 0.0.8: replays, searches, `write_cppipe`, ladder   |
| `stability_v007.py`            | Repeats the searches for other seeds and trial counts          |
| `run_plate25_v007.py`          | 0.0.8 searches on Plate 25, with and without Plate 25 in them  |
| `floor_probe_plate25.py`       | Replays the original pipeline with one nuclei edit at a time   |
| `score_v007.py`                | Fringe proxy and label loading for the 0.0.8 variants          |
| `score_plate25.py`             | Plate 25 error against the Cellpose counts                     |
| `figure_v007.py`               | Draws outline crops for any set of methods                     |
| `analysis.py`                  | Loads label images and scores them against the reference       |
| `build_report.py`              | Draws figures and writes `report/index.html`                   |
| `report_text.py`               | Prose for the earlier-version sections, checked by assertions  |
| `report_v007.py`               | Tables and prose for 0.0.8 and Plate 25, checked by assertions |
| `common.py`                    | Shared helpers and the older F1 and Dice metrics               |
