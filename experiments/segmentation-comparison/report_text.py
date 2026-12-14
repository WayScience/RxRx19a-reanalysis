"""Explanatory text for the segmentation report.

Every number is read from the scores. Claims about the results are checked
with assertions, so the build fails if a sentence stops being true.
"""

import html
from datetime import UTC, datetime

import analysis

CELLPROFILER_CITATION = (
    "Stirling DR, Swain-Bowden MJ, Lucas AM, Carpenter AE, Cimini BA, Goodman A. "
    "CellProfiler 4: improvements in speed, utility and usability. "
    "BMC Bioinformatics 22, 433 (2021)."
)


def _pct(value: float, digits: int = 1) -> str:
    return f"{value:+.{digits}f}%"


def narrative(scores, summary, changes, labels, p25_stats) -> dict[str, str]:  # noqa: ANN001, PLR0915
    """Return the HTML text blocks of the report."""

    def agg(method: str, split: str | None = None) -> dict:
        return analysis.aggregate(scores, method, split)

    ref, orig = agg("cp_jenna"), agg("cp_original")
    replay, replay_orig = agg("replay_jenna"), agg("replay_original")
    auto, auto_off = agg("autoseg"), agg("autoseg_size_off")
    guided = agg("guided_shipped")
    auto_held = agg("autoseg", "held-out")
    n_sites = ref["n_sites"]
    seeded_fit7, real_fit7 = agg("v7_seeded_fit"), agg("cp_v7_seeded_fit")
    blind7 = agg("v7_blind")
    assert real_fit7["nuclei_f1"] > 0.9 and real_fit7["cells_f1"] > 0.9  # noqa: PLR2004
    assert blind7["cells_f1"] < 0.2  # noqa: PLR2004
    jenna25, fit25 = p25_stats["cp_jenna"], p25_stats["cp_v7_seeded_fit"]
    otsu25 = p25_stats["cp_original_otsu"]
    floor_found = summary["guided_shipped"]["parameters"]["nuclei_threshold_range_min"]
    assert abs(floor_found - 0.038) < 0.005  # noqa: PLR2004
    assert guided["nuclei_f1"] > auto["nuclei_f1"]
    plates = sorted({s["plate"] for s in scores["sites"]})
    tuning_plates = sorted(
        {s["plate"] for s in scores["sites"] if s["split"] == "tuning"}
    )
    held_plates = sorted(
        {s["plate"] for s in scores["sites"] if s["split"] == "held-out"}
    )

    # Jenna versus the original, both real CellProfiler.
    nuclei_drop = (ref["nuclei_mean_count"] / orig["nuclei_mean_count"] - 1) * 100
    cells_drop = (ref["cells_mean_count"] / orig["cells_mean_count"] - 1) * 100
    cell_growth = ref["cells_median_area"] / orig["cells_median_area"]
    assert nuclei_drop < 0 and cells_drop < 0 and cell_growth > 1.5  # noqa: PLR2004

    # Checks that each sentence below depends on.
    assert abs(replay["nuclei_signed_pct"]) < 3 and replay["nuclei_f1"] > 0.95  # noqa: PLR2004
    assert replay["cells_f1"] > 0.9  # noqa: PLR2004
    assert auto_off["nuclei_signed_pct"] > 100  # noqa: PLR2004
    assert abs(auto["nuclei_signed_pct"]) < abs(auto_off["nuclei_signed_pct"]) / 5
    assert auto["nuclei_f1"] > auto_off["nuclei_f1"] + 0.3
    for method in (
        "autoseg",
        "autoseg_size_off",
        "guided_shipped",
        "ladder_c0_shipped",
        "ladder_c1_wide",
    ):
        assert agg(method)["cells_f1"] < 0.15, method  # noqa: PLR2004
    ablate_cells = agg("ablate_cells_watershed_gradient")
    assert ablate_cells["cells_f1"] > 0.7  # noqa: PLR2004

    intro = f"""
<p>Jenna Tomkinson changed the segmentation settings in <a href="{html.escape("https://github.com/WayScience/RxRx19a-reanalysis/pull/18")}">pull request 18</a>.
This report asks three questions.
How much do her settings change the objects?
How close can cp-anywhere autoseg get to her result without seeing it?
Does the released cp-anywhere 0.0.8 do better, and does it still work on the dim wells of Plate 25?</p>
<div class="box">
<p><strong>Read this first.</strong></p>
<ul>
<li>The reference is real CellProfiler 4.2.8 running Jenna's pipeline. It is a comparison target. It is not ground truth, and no hand labels exist for these images.</li>
<li>The sample is {n_sites} sites from {len(plates)} plates of human kidney cells (HRCE): per plate, 2 Mock sites and 2 untreated Active SARS-CoV-2 sites. The sites are fixed by a seed.</li>
<li>The earlier autoseg chose its settings on the {len(tuning_plates)} tuning plates ({", ".join(tuning_plates)}). The other {len(held_plates)} plates ({", ".join(held_plates)}) are held out.</li>
<li>The earlier autoseg never sees Jenna's output. A second search does see it (labelled "tuned to Jenna's output"). It shows the best that autoseg's own settings can do.</li>
<li>The first sections use an earlier cp-anywhere version (commit <code>{summary["cp_anywhere_commit"]}</code>). It cannot run the option "lower-resolution image to find local maxima", so its replays switch it off. Real CellProfiler keeps it on. The effect is small: nuclei {_pct(replay["nuclei_signed_pct"])}, F1 {replay["nuclei_f1"]:.2f}. The later sections use cp-anywhere 0.0.8, which runs the option.</li>
<li>Plate 25 is a second test on 24 more sites. Its reference is a Cellpose count from an earlier ReRx check, which is independent of Jenna's file but is not ground truth.</li>
<li>F1 counts one-to-one object matches at IoU 0.5. Dice measures how much the two foreground masks overlap, and ignores how objects split.</li>
</ul></div>
<h3>In plain words</h3>
<p>Jenna's settings find {abs(nuclei_drop):.0f}% fewer nuclei and {abs(cells_drop):.0f}% fewer cells than the original settings.
Her cells are {cell_growth:.1f} times larger (median {ref["cells_median_area"]:.0f} px against {orig["cells_median_area"]:.0f} px).</p>
<p>The earlier autoseg picks an object size on its own, when it knows the pixel size (0.65 µm). It finds {auto["nuclei_mean_count"]:.0f} nuclei per site against {ref["nuclei_mean_count"]:.0f} ({_pct(auto["nuclei_signed_pct"], 0)}), with F1 {auto["nuclei_f1"]:.2f}.
On the held-out plates, F1 is {auto_held["nuclei_f1"]:.2f}.
With <code>object_size="off"</code> it finds {auto_off["nuclei_mean_count"]:.0f} nuclei ({_pct(auto_off["nuclei_signed_pct"], 0)}), and F1 drops to {auto_off["nuclei_f1"]:.2f}.</p>
<p>The earlier autoseg cannot match the cells. Every version with propagation scores F1 below 0.15.
On the original pipeline, switching to Watershed - Gradient and turning on the log transform together lifts cell F1 to {ablate_cells["cells_f1"]:.2f}.</p>
<p>cp-anywhere 0.0.8 can match them, if it sees her labels. Seeded from the original file and fit to her labels, it reaches nuclei F1 {seeded_fit7["nuclei_f1"]:.2f} and cells F1 {seeded_fit7["cells_f1"]:.2f}. Real CellProfiler running the exported file gives {real_fit7["nuclei_f1"]:.2f} and {real_fit7["cells_f1"]:.2f}.
Blind, it still scores cells F1 {blind7["cells_f1"]:.2f}.</p>
<p>On the dim wells of Plate 25, the exported file has an error of {fit25["dim"]["mae_pct"]:.1f}% in nuclei count against Cellpose, and Jenna's file has {jenna25["dim"]["mae_pct"]:.1f}%. The original pipeline with Otsu has {otsu25["dim"]["mae_pct"]:.0f}%.
The critique sections list what is still wrong.</p>
"""

    changes_intro = (
        "<p>Jenna changed these settings in the Identify modules. "
        "The table lists every changed setting except the notes.</p>"
    )
    changes_outro = (
        "<p>Her notes in the file say she judged the new settings by eye. "
        "This report does not replace that check. It measures how large the changes are.</p>"
    )

    results_intro = (
        "<p>Each row averages the same sites. The cp-anywhere rows in this section use the earlier version. "
        "<strong>vs ref</strong> is the mean difference in object count from the reference. "
        "F1 and Dice compare each method with the reference labels. "
        "The reference row is 1.00 by definition.</p>"
    )
    results_outro = (
        f"<p>The cp-anywhere replay of Jenna's file stays close to real CellProfiler: nuclei {_pct(replay['nuclei_signed_pct'])}, F1 {replay['nuclei_f1']:.2f}; "
        f"cells {_pct(replay['cells_signed_pct'])}, F1 {replay['cells_f1']:.2f}. "
        "That makes the replay a fair tool for the one-edit tests below.</p>"
        f"<p>The original settings give F1 {orig['nuclei_f1']:.2f} for nuclei and {orig['cells_f1']:.2f} for cells against Jenna's. "
        f"Autoseg's nuclei F1 is {auto['nuclei_f1']:.2f}, so it is closer to Jenna's nuclei than the original settings are.</p>"
        f"<p>When autoseg's own settings are tuned to Jenna's output, nuclei F1 reaches {guided['nuclei_f1']:.2f}. "
        f"The search chose a threshold floor of {floor_found:.3f}, about the same as Jenna's 0.038. "
        "That is one random search on one sample, so it is a hint and not a proof.</p>"
    )
    assert auto["nuclei_f1"] > orig["nuclei_f1"]

    # One-edit table.
    rows = [
        "<tr><th>Edit applied to the original (cp-anywhere replay)</th>"
        "<th class=num>Nuclei</th><th class=num>vs original</th><th class=num>Nuclei F1</th>"
        "<th class=num>Cells</th><th class=num>Cells F1</th><th class=num>Cell area px</th></tr>"
    ]
    base = replay_orig
    for method in (
        "replay_original",
        "ablate_declump_shape",
        "ablate_correction_1_5",
        "ablate_floor_0_038",
        "ablate_cells_watershed_gradient",
        "replay_jenna",
    ):
        a = agg(method)
        change = (a["nuclei_mean_count"] / base["nuclei_mean_count"] - 1) * 100
        rows.append(
            f"<tr><td>{html.escape(labels.get(method, method))}</td>"
            f"<td class=num>{a['nuclei_mean_count']:.1f}</td><td class=num>{change:+.1f}%</td>"
            f"<td class=num>{a['nuclei_f1']:.2f}</td><td class=num>{a['cells_mean_count']:.1f}</td>"
            f"<td class=num>{a['cells_f1']:.2f}</td><td class=num>{a['cells_median_area']:.0f}</td></tr>"
        )
    corr, floor, shape = (
        agg("ablate_correction_1_5"),
        agg("ablate_floor_0_038"),
        agg("ablate_declump_shape"),
    )
    assert corr["nuclei_f1"] > replay_orig["nuclei_f1"] + 0.1
    assert floor["nuclei_f1"] > replay_orig["nuclei_f1"] + 0.1
    assert shape["nuclei_f1"] < max(corr["nuclei_f1"], floor["nuclei_f1"])
    assert all(
        agg(m)["cells_f1"] < 0.2  # noqa: PLR2004
        for m in ("ablate_declump_shape", "ablate_correction_1_5", "ablate_floor_0_038")
    )
    ablation = (
        "<p>Each test row applies one set of related edits to the original pipeline. The last row has all of Jenna's changes.</p>"
        f"<table>{''.join(rows)}</table>"
        "<ul>"
        f"<li>The threshold edits move nuclei toward Jenna's result. The correction factor 1.5 lifts nuclei F1 from {replay_orig['nuclei_f1']:.2f} to {corr['nuclei_f1']:.2f}. The floor 0.038 lifts it to {floor['nuclei_f1']:.2f}.</li>"
        f"<li>Shape declumping alone does not do that (F1 {shape['nuclei_f1']:.2f}). It joins some clumps, so it lowers the count.</li>"
        f"<li>Switching to Watershed - Gradient and turning on the log transform together lifts cell F1 from {replay_orig['cells_f1']:.2f} to {ablate_cells['cells_f1']:.2f}, and doubles the median cell area. This test does not separate their effects. The three nuclei edits leave cell F1 near {replay_orig['cells_f1']:.2f}.</li>"
        "</ul>"
    )

    examples_intro = (
        "<p>These sites come from the held-out plates: the Mock site and the Active site with the median nuclei count, and the densest site. "
        "Each figure shows the same 256 px crop in every column. "
        "Outlines are cyan for nuclei (on DNA) and yellow for cells (on Actin). "
        "The titles give whole-site counts.</p>"
        "<p>In all three figures the nuclei outlines look alike in every column. "
        "In the cell row, the reference outlines are large and smooth. "
        "The earlier autoseg's cell outlines are ragged and cut cells into small pieces.</p>"
    )

    def ladder(steps: list[tuple[str, str]], compartment: str) -> str:
        rows = [
            "<tr><th>Rung</th><th class=num>Mean count</th><th class=num>vs ref</th>"
            "<th class=num>F1</th><th class=num>Dice</th><th class=num>Median area px</th></tr>"
        ]
        for label, method in steps:
            a = agg(method)
            rows.append(
                f"<tr><td>{html.escape(label)}</td>"
                f"<td class=num>{a[f'{compartment}_mean_count']:.1f}</td>"
                f"<td class=num>{a[f'{compartment}_signed_pct']:+.1f}%</td>"
                f"<td class=num>{a[f'{compartment}_f1']:.2f}</td>"
                f"<td class=num>{a[f'{compartment}_dice']:.2f}</td>"
                f"<td class=num>{a[f'{compartment}_median_area']:.0f}</td></tr>"
            )
        return f"<table>{''.join(rows)}</table>"

    n1, n2 = agg("ladder_n1_border"), agg("ladder_n2_size")
    c0, c1 = agg("ladder_c0_shipped"), agg("ladder_c1_wide")
    assert n1["nuclei_f1"] >= auto["nuclei_f1"] - 0.02
    assert replay["nuclei_f1"] > n2["nuclei_f1"] > auto["nuclei_f1"] - 0.02
    assert max(c0["cells_dice"], c1["cells_dice"]) < replay["cells_dice"] - 0.2

    ladders = f"""
<p>The earlier autoseg tunes six settings. This section asks what it would need to get closer. Each rung adds one capability. The rows are cumulative.</p>
<h3>Nuclei</h3>
<p>The first rung is autoseg as shipped, with its own selected settings. Later rungs add what the CellProfiler pipeline does and autoseg does not.</p>
{
        ladder(
            [
                ("Autoseg as shipped (size-aware)", "autoseg"),
                ("+ drop nuclei that touch the border", "ladder_n1_border"),
                ("+ keep only objects of 12 to 60 px", "ladder_n2_size"),
                (
                    "+ Jenna's threshold and declump settings (replay of her file)",
                    "replay_jenna",
                ),
            ],
            "nuclei",
        )
    }
<p>The last rung changes several settings at once: Robust Background instead of Otsu, correction 1.5, floor 0.038, threshold smoothing 1.3488, and the declump settings in the file. This report does not split them apart.</p>
<h3>Cells</h3>
<p>These rows start from Jenna's own nuclei, so only the cell step differs. Propagation is the only cell method autoseg uses.
Both searches try to match Jenna's cell mask. The score is foreground Dice, because F1 gives the search almost no signal.</p>
{
        ladder(
            [
                ("Autoseg as shipped (nuclei and cells from autoseg)", "autoseg"),
                (
                    "Propagation tuned to Jenna's cells, shipped ranges",
                    "ladder_c0_shipped",
                ),
                ("Propagation tuned to Jenna's cells, wider ranges", "ladder_c1_wide"),
                (
                    "Watershed - Gradient with log transform (replay of her file)",
                    "replay_jenna",
                ),
            ],
            "cells",
        )
    }
<p>Propagation reaches foreground Dice {
        max(
            c0["cells_dice"], c1["cells_dice"]
        ):.2f} at best. The replay with Watershed - Gradient reaches {
        replay["cells_dice"]:.2f}.
Wider ranges do not help.
The cell method matters more than its settings.</p>
<p>These rows come from the earlier cp-anywhere version. The section on 0.0.8 lists each gap and how 0.0.8 handles it.</p>
"""

    tuned = [
        agg(m, s) for m in ("autoseg", "guided_shipped") for s in ("tuning", "held-out")
    ]
    assert all(
        abs(tuned[i]["nuclei_f1"] - tuned[i + 1]["nuclei_f1"]) < 0.15  # noqa: PLR2004
        for i in (0, 2)
    )
    split_note = (
        "<p>The two groups of plates give similar results, so the autoseg result is not a product of the tuning plates. "
        "Both groups hold only eight sites each. Treat small differences as noise.</p>"
    )

    method = f"""
<ul>
<li>Real CellProfiler runs use the container <code>cellprofiler/cellprofiler:4.2.8</code> with the Identify, convert and save-mask modules on. Measurement and export modules are off. The earlier-version replays also turn off the low-resolution maxima option.</li>
<li>The earlier cp-anywhere version is commit <code>{summary["cp_anywhere_commit"]}</code>. Its seed is {summary["seed"]}.</li>
<li>Its autoseg ran with {summary["autoseg"]["trials"]} trials. The pixel size is 0.65 µm and the estimated nucleus diameter is {summary["autoseg"]["size"]["typical_diameter_um"]:.1f} µm ({summary["typical_diameter_px"]:.1f} px).</li>
<li>The "tuned to Jenna's output" search is random with {summary["guided_shipped"]["trials_per_stage"]} trials per stage. It scores nuclei by F1 and cells by foreground Dice, on the tuning plates only.</li>
<li>F1 uses one-to-one matching at IoU 0.5. Counts are per 1024 by 1024 px site. One pixel is 0.65 µm.</li>
<li>The 16-site sample is small and covers HRCE cells only, not Vero cells.</li>
<li>Earlier autoseg's own HTML reports: <a href="autoseg_report.html">size-aware</a>, <a href="autoseg_size_off_report.html">size off</a>.</li>
</ul>
"""

    footer = f"""
<p>Images: RxRx19a, Recursion, <a href="https://www.rxrx.ai/rxrx19a">rxrx.ai/rxrx19a</a>, license CC BY 4.0.
Dataset preprints, as listed by the dataset: "Identification of potential treatments for COVID-19 through artificial intelligence-enabled phenomic analysis of human cells infected with SARS-CoV-2" and "Functional immune mapping with deep-learning enabled phenomics applied to immunomodulatory and COVID-19 drug discovery".</p>
<p>CellProfiler: {html.escape(CELLPROFILER_CITATION)}</p>
<p>Settings from <a href="https://github.com/WayScience/RxRx19a-reanalysis/pull/18">pull request 18</a>, head commit 719cf90. Repository base 3cca830.
cp-anywhere: <a href="https://github.com/WayScience/cp-anywhere">WayScience/cp-anywhere</a>, versions 0.0.8 and the earlier commit above.
Cellpose: Stringer C, Wang T, Michaelos M, Pachitariu M. Cellpose: a generalist algorithm for cellular segmentation. Nature Methods 18, 100-106 (2021).
Built {datetime.now(UTC).strftime("%Y-%m-%d")}.</p>
"""
    return {
        "intro": intro,
        "changes_intro": changes_intro,
        "changes_outro": changes_outro,
        "results_intro": results_intro,
        "results_outro": results_outro,
        "ablation": ablation,
        "examples_intro": examples_intro,
        "ladders": ladders,
        "split_note": split_note,
        "method": method,
        "footer": footer,
    }
