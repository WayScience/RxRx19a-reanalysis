"""Report sections for the cp-anywhere 0.0.8 retry and the Plate 25 test.

Every number comes from the saved scores. Each sentence that states a result is
backed by an assertion, so the build fails when the data stop supporting it.
"""

import html
import json

import analysis

SEEDED_FIT = "v7_seeded_fit"
PLATE25_CONTROL = "cp_original_otsu"
THRESHOLD_NAMES = {
    "otsu": "Otsu",
    "robust_background": "Robust Background",
    "li": "Minimum Cross-Entropy",
}


def esc(value: object) -> str:
    """HTML-escape any value."""
    return html.escape(str(value))


def _table(header: list[str], rows: list[list[str]], numeric_from: int = 1) -> str:
    head = "".join(
        f"<th class=num>{h}</th>" if i >= numeric_from else f"<th>{h}</th>"
        for i, h in enumerate(header)
    )
    body = "".join(
        "<tr>"
        + "".join(
            f"<td class=num>{c}</td>" if i >= numeric_from else f"<td>{c}</td>"
            for i, c in enumerate(row)
        )
        + "</tr>"
        for row in rows
    )
    return f"<table><tr>{head}</tr>{body}</table>"


def _short(value: str) -> str:
    """Round long numbers in a setting value, keep everything else."""
    parts = []
    for part in value.split(","):
        try:
            number = float(part)
        except ValueError:
            parts.append(part)
        else:
            parts.append(part if len(part) <= 6 else f"{number:.4g}")  # noqa: PLR2004
    return ",".join(parts)


def settings_table(
    changes_jenna: list[tuple[str, str, str, str]],
    changes_v7: list[tuple[str, str, str, str]],
) -> tuple[str, dict[tuple[str, str], tuple[str, str, str]]]:
    """Original, Jenna and 0.0.8 values for every Identify setting that differs."""
    values: dict[tuple[str, str], list[str]] = {}
    for module, key, old, new in changes_jenna:
        if not key.startswith("notes"):
            values[(module, key)] = [old, new, old]
    for module, key, old, new in changes_v7:
        if key.startswith("notes"):
            continue
        entry = values.setdefault((module, key), [old, old, old])
        assert entry[0] == old, (module, key)
        entry[2] = new
    rows = []
    for (module, key), (orig, jenna, v7) in values.items():
        short = module.replace("Identify", "").replace("Objects", "")
        rows.append(
            [
                esc(short),
                esc(key),
                f"<code>{esc(_short(orig))}</code>",
                f"<code>{esc(_short(jenna))}</code>",
                f"<code>{esc(_short(v7))}</code>",
            ]
        )
    table = _table(
        ["Module", "Setting", "Original", "Jenna", "0.0.8 seeded + labels"],
        rows,
        numeric_from=99,
    )
    return table, {k: (v[0], v[1], v[2]) for k, v in values.items()}


def v7_table(
    scores: dict,
    summary: dict,
    methods: list[tuple[str, str]],
    validation: dict[str, set[str]],
) -> str:
    """The 16-site results of the 0.0.8 variants next to the references."""
    header = [
        "Method",
        "Nuclei<br>mean",
        "vs ref",
        "F1",
        "F1 on its<br>held-out plates",
        "Cells<br>mean",
        "vs ref",
        "F1",
        "Dice",
        "Nuclei<br>median px",
        "Fringe",
    ]
    rows = []
    for method, label in methods:
        a = analysis.aggregate(scores, method)
        held = validation.get(method)
        held_f1 = (
            f"{analysis.aggregate(scores, method, ids=held)['nuclei_f1']:.2f}"
            if held
            else "n/a"
        )
        rows.append(
            [
                esc(label),
                f"{a['nuclei_mean_count']:.1f}",
                f"{a['nuclei_signed_pct']:+.1f}%",
                f"{a['nuclei_f1']:.2f}",
                held_f1,
                f"{a['cells_mean_count']:.1f}",
                f"{a['cells_signed_pct']:+.1f}%",
                f"{a['cells_f1']:.2f}",
                f"{a['cells_dice']:.2f}",
                f"{a['nuclei_median_area']:.0f}",
                f"{a['nuclei_dim_share']:.3f}",
            ]
        )
    return _table(header, rows)


def plate25_summary_table(
    rows: list[tuple[str, str, dict]],
) -> str:
    """One row per method: error against Cellpose on all, dim and normal wells."""
    header = [
        "Method",
        "Error<br>all sites",
        "Error<br>dim wells",
        "Nuclei per<br>dim site",
        "Error<br>normal wells",
        "Nuclei per<br>normal site",
        "F1 against<br>Jenna",
        "Fringe",
    ]
    out: list[list[str]] = []
    group = None
    for g, label, s in rows:
        if g != group:
            out.append([f"<em>{esc(g)}</em>"] + [""] * (len(header) - 1))
            group = g
        out.append(
            [
                esc(label),
                f"{s['all']['mae_pct']:.1f}%",
                f"{s['dim']['mae_pct']:.1f}%",
                f"{s['dim']['mean_nuclei']:.0f}",
                f"{s['normal']['mae_pct']:.1f}%",
                f"{s['normal']['mean_nuclei']:.0f}",
                f"{s['all']['f1_vs_jenna']:.2f}",
                f"{s['all']['dim_share']:.3f}",
            ]
        )
    return _table(header, out)


def floor_table(steps: list[dict]) -> str:
    """The one-edit replay of the Plate 25 failure."""
    rows = []
    group = None
    for s in steps:
        if s["group"] != group:
            rows.append([f"<em>{esc(s['group'])}</em>"] + [""] * 5)
            group = s["group"]
        rows.append(
            [
                esc(s["step"]),
                f"{s['all']['mae_pct']:.1f}%",
                f"{s['dim']['mae_pct']:.1f}%",
                f"{s['dim']['mean_nuclei']:.0f}",
                f"{s['normal']['mae_pct']:.1f}%",
                f"{s['normal']['mean_nuclei']:.0f}",
            ]
        )
    return _table(
        [
            "Edit to the original pipeline",
            "Error<br>all sites",
            "Error<br>dim wells",
            "Nuclei per<br>dim site",
            "Error<br>normal wells",
            "Nuclei per<br>normal site",
        ],
        rows,
    )


def stability_table(runs: list[dict], vary: str) -> str:
    """Chosen settings and scores for each run. ``vary`` is "seed" or "trials"."""
    rows = []
    for variant in ("blind", "seeded_blind", "seeded_fit"):
        for r in (x for x in runs if x["variant"] == variant):
            p = r["parameters"]
            threshold = p.get("nuclei_threshold")
            cells = p.get("cells_method")
            rows.append(
                [
                    esc(variant.replace("_", " ")),
                    str(r[vary] if vary == "seed" else r["trials"]),
                    esc(THRESHOLD_NAMES[str(threshold)])
                    if threshold
                    else "none changed",
                    f"{float(p['nuclei_threshold_range_min']):.3f}"
                    if "nuclei_threshold_range_min" in p
                    else "n/a",
                    esc(str(cells).replace("_", " ")) if cells else "none changed",
                    f"{r['nuclei_f1']:.2f}",
                    f"{r['cells_dice']:.2f}",
                ]
            )
    return _table(
        [
            "Search",
            "Seed" if vary == "seed" else "Trials",
            "Threshold method",
            "Floor",
            "Cell method",
            "Nuclei F1",
            "Cells Dice",
        ],
        rows,
        numeric_from=99,
    )


def gaps_table(sources: dict[str, str]) -> str:
    """What the earlier version could not do, and what 0.0.8 does."""
    rows = [
        [
            "Cell method",
            "Always Propagation",
            f"Search picks Propagation, Watershed - Gradient, Watershed - Image or Distance - N, with or without a log transform (<code>{esc(sources['space'])}</code>)",
        ],
        [
            "Threshold method",
            "Fixed to Otsu",
            f"Search picks Otsu, Robust Background or Minimum Cross-Entropy (<code>{esc(sources['threshold'])}</code>)",
        ],
        [
            "Correction factor",
            "0.7 to 1.3",
            f"0.7 to 1.6 (<code>{esc(sources['correction'])}</code>)",
        ],
        [
            "Border rule",
            "None",
            f"Arguments <code>nuclei_exclude_border</code> and <code>cells_discard_edge</code> (<code>{esc(sources['border'])}</code>)",
        ],
        [
            "Size limits",
            "None",
            f"Argument <code>nuclei_size_range_px</code> (<code>{esc(sources['size'])}</code>)",
        ],
        [
            "Match a reference",
            "Not possible",
            f"Argument <code>reference</code> scores nuclei by F1 and cells by Dice (<code>{esc(sources['reference'])}</code>)",
        ],
        [
            "Start from a pipeline file",
            "Not possible",
            f"Argument <code>seed_cppipe</code>, and <code>write_cppipe</code> saves the result (<code>{esc(sources['seed'])}</code>)",
        ],
        [
            "Replay of low-resolution maxima",
            "Error, so replays turned it off",
            "Replays run with it on",
        ],
        [
            "Import of a whole pipeline file",
            "Failed on SaveImages and on MeasureImageQuality",
            f"Both PR #18 pipeline files load whole, including MeasureImageQuality (<code>{esc(sources['quality'])}</code>)",
        ],
    ]
    return _table(["Capability", "Earlier version", "0.0.8"], rows, numeric_from=99)


def sections(  # noqa: PLR0913, PLR0915
    *,
    scores: dict,
    summary: dict,
    stability: dict,
    trials: dict,
    p25: dict[str, list[dict]],
    p25_stats: dict[str, dict],
    p25_summary: dict,
    probe: list[dict],
    changes_jenna: list[tuple[str, str, str, str]],
    changes_v7: list[tuple[str, str, str, str]],
    v7_cppipe: str,
    sources: dict[str, str],
    labels: dict[str, str],
    cellpose_well_sums: dict[str, int],
) -> dict[str, str]:
    """Return the HTML blocks for the new sections."""
    variants = summary["variants"]
    validation = {
        m: set(variants[v]["validation_ids"])
        for m, v in (
            ("v7_blind", "v7_blind"),
            ("v7_blind_policy", "v7_blind_policy"),
            ("v7_fit", "v7_fit"),
            ("v7_seeded_blind", "v7_seeded_blind"),
            ("v7_seeded_fit", "v7_seeded_fit"),
            ("cp_v7_seeded_fit", "v7_seeded_fit"),
        )
    }

    def agg(method: str, ids: set[str] | None = None) -> dict:
        return analysis.aggregate(scores, method, ids=ids)

    ref, orig = agg("cp_jenna"), agg("cp_original")
    r_jenna, r_orig = agg("v7_replay_jenna"), agg("v7_replay_original")
    blind, blind_pol = agg("v7_blind"), agg("v7_blind_policy")
    seeded_blind = agg("v7_seeded_blind")
    seeded_fit, real_fit = agg("v7_seeded_fit"), agg("cp_v7_seeded_fit")
    earlier = agg("autoseg")

    # --- Checks behind the 16-site sentences.
    assert r_jenna["nuclei_f1"] > 0.95 and r_jenna["cells_f1"] > 0.9  # noqa: PLR2004
    # The replay of the original file must match real CellProfiler on the same labels.
    assert abs(r_orig["nuclei_mean_count"] - orig["nuclei_mean_count"]) < 1.0
    assert abs(r_orig["nuclei_f1"] - orig["nuclei_f1"]) < 0.02  # noqa: PLR2004
    assert abs(r_orig["cells_f1"] - orig["cells_f1"]) < 0.02  # noqa: PLR2004
    assert blind["nuclei_f1"] > earlier["nuclei_f1"]
    assert blind["cells_f1"] < 0.2  # noqa: PLR2004
    assert blind_pol["cells_f1"] > blind["cells_f1"] + 0.4
    assert seeded_fit["nuclei_f1"] > 0.9 and seeded_fit["cells_f1"] > 0.9  # noqa: PLR2004
    assert abs(real_fit["nuclei_f1"] - seeded_fit["nuclei_f1"]) < 0.02  # noqa: PLR2004
    assert abs(real_fit["cells_f1"] - seeded_fit["cells_f1"]) < 0.02  # noqa: PLR2004
    assert seeded_blind["nuclei_f1"] < orig["nuclei_f1"]
    assert seeded_blind["nuclei_dim_share"] > orig["nuclei_dim_share"]
    assert abs(blind["cells_mean_count"] - blind["nuclei_mean_count"]) < 0.5  # noqa: PLR2004
    assert seeded_fit["nuclei_median_area"] > ref["nuclei_median_area"]
    assert seeded_fit["nuclei_dim_share"] > ref["nuclei_dim_share"]
    area_gain = (seeded_fit["nuclei_median_area"] / ref["nuclei_median_area"] - 1) * 100
    held_fit = agg("v7_seeded_fit", validation["v7_seeded_fit"])
    held_real = agg("cp_v7_seeded_fit", validation["cp_v7_seeded_fit"])

    settings_html, settings = settings_table(changes_jenna, changes_v7)
    method_key = ("IdentifyPrimaryObjects", "Thresholding method")
    assert settings[method_key][1] == "Robust Background", settings[method_key]
    assert settings[method_key][2] == "Minimum Cross-Entropy", settings[method_key]
    # The notes of the exported file still describe the original method.
    primary_header = next(
        line
        for line in v7_cppipe.splitlines()
        if line.startswith("IdentifyPrimaryObjects:")
    )
    assert "Thresholding method is Robust Background" in primary_header
    secondary_header = next(
        line
        for line in v7_cppipe.splitlines()
        if line.startswith("IdentifySecondaryObjects:")
    )
    assert "by propagation" in secondary_header
    assert (
        settings[
            (
                "IdentifySecondaryObjects",
                "Select the method to identify the secondary objects",
            )
        ][2]
        != "Propagation"
    )

    ladder = variants["v7_ladder"]["stages"]
    assert ladder["threshold"]["nuclei_f1"] < ladder["size"]["nuclei_f1"]
    assert ladder["border"]["nuclei_f1"] > ladder["autoseg"]["nuclei_f1"]

    rows16 = [
        ("cp_jenna", labels["cp_jenna"]),
        ("cp_original", labels["cp_original"]),
        ("v7_replay_original", labels["v7_replay_original"]),
        ("v7_replay_jenna", labels["v7_replay_jenna"]),
        ("v7_blind", labels["v7_blind"]),
        ("v7_blind_policy", labels["v7_blind_policy"]),
        ("v7_fit", labels["v7_fit"]),
        ("v7_seeded_blind", labels["v7_seeded_blind"]),
        ("v7_seeded_fit", labels["v7_seeded_fit"]),
        ("cp_v7_seeded_fit", labels["cp_v7_seeded_fit"]),
    ]
    v7_results = v7_table(scores, summary, rows16, validation)

    # --- Stability across seeds and across trial counts.
    def key(run: dict) -> str:
        return json.dumps(run["parameters"], sort_keys=True)

    runs = [{"trials": summary["trials"], **r} for r in stability["runs"]]
    n_seeds = len({r["seed"] for r in runs})
    trials_main = summary["trials"]
    assert {r["trials"] for r in runs} == {trials_main}
    assert {r["seed"] for r in trials["runs"]} == {summary["seed"]}
    for variant in ("blind", "seeded_blind", "seeded_fit"):
        same = [r for r in runs if r["variant"] == variant]
        assert len(same) == n_seeds, variant
        assert len({key(r) for r in same}) == 1, f"seed changed the settings: {variant}"
    trial_runs = trials["runs"]
    trial_counts = sorted({r["trials"] for r in trial_runs})
    assert len(trial_counts) >= 3  # noqa: PLR2004
    changed = {
        v: len({key(r) for r in trial_runs if r["variant"] == v})
        for v in ("blind", "seeded_blind", "seeded_fit")
    }
    assert changed["blind"] > 1 and changed["seeded_blind"] > 1
    blind_by_trials = {r["trials"]: r for r in trial_runs if r["variant"] == "blind"}
    assert (
        blind_by_trials[min(trial_counts)]["parameters"]["nuclei_threshold"] != "otsu"
    )
    fit_f1 = [r["nuclei_f1"] for r in trial_runs if r["variant"] == "seeded_fit"]
    blind_f1 = [r["nuclei_f1"] for r in trial_runs if r["variant"] == "blind"]
    seeded_blind_f1 = [
        r["nuclei_f1"] for r in trial_runs if r["variant"] == "seeded_blind"
    ]

    # --- Plate 25.
    stats = p25_stats
    dim_n = stats["cp_original_otsu"]["dim"]["mean_nuclei"]
    control_all = stats["cp_original_otsu"]["all"]["mae_pct"]
    orig_all = stats["cp_original"]["all"]["mae_pct"]
    jenna25 = stats["cp_jenna"]
    fit25 = stats["cp_v7_seeded_fit"]
    assert control_all > 100 and dim_n > 500  # noqa: PLR2004
    assert abs(orig_all - 13.3) < 0.3  # noqa: PLR2004
    assert abs(control_all - 107.1) < 0.5  # noqa: PLR2004
    assert abs(fit25["all"]["mae_pct"] - jenna25["all"]["mae_pct"]) < 1.0
    assert jenna25["all"]["mae_pct"] < orig_all
    transfer_blind = stats["p25_transfer_blind"]
    assert transfer_blind["all"]["mae_pct"] > orig_all
    assert transfer_blind["dim"]["mae_pct"] > 20  # noqa: PLR2004
    all_blind = stats["p25_all_blind"]
    assert all_blind["all"]["mae_pct"] < orig_all
    all_seeded_blind = stats["p25_all_seeded_blind"]
    assert all_seeded_blind["dim"]["mae_pct"] > 20  # noqa: PLR2004
    transfer_fit = stats["p25_transfer_seeded_fit"]
    assert abs(transfer_fit["all"]["mae_pct"] - fit25["all"]["mae_pct"]) < 0.5  # noqa: PLR2004
    assert (
        jenna25["normal"]["signed_pct"]
        < 0
        < stats["cp_original"]["normal"]["signed_pct"]
    )
    for well, total in {"AA08": 585, "E08": 557, "AA02": 537}.items():
        assert cellpose_well_sums[well] == total, well
    assert sum(cellpose_well_sums.values()) == 3360  # noqa: PLR2004

    probe_by = {(s["group"], s["step"]): s for s in probe}
    otsu_as = probe_by[("Otsu", "as written")]
    otsu_floor = probe_by[("Otsu", "+ floor 0.038")]
    mce_as = probe_by[("Minimum Cross-Entropy", "as written")]
    mce_floor = probe_by[("Minimum Cross-Entropy", "+ floor 0.038")]
    mce_full = probe_by[("Minimum Cross-Entropy", "+ floor 0.038 and Shape declumping")]
    rb_floor = probe_by[("Robust Background (the original)", "+ floor 0.038")]
    otsu_shape = probe_by[("Otsu", "+ Shape declumping")]
    otsu_corr = probe_by[("Otsu", "+ correction 1.5")]
    assert (
        abs(otsu_as["all"]["mae_pct"] - control_all) < 0.2  # noqa: PLR2004
    )  # the replay matches real CellProfiler
    assert abs(mce_as["all"]["mae_pct"] - 29.8) < 0.3  # matches plan.md  # noqa: PLR2004
    assert otsu_as["dim"]["mae_pct"] > 250 and otsu_floor["dim"]["mae_pct"] < 20  # noqa: PLR2004
    assert otsu_shape["dim"]["mae_pct"] > 50 and otsu_corr["dim"]["mae_pct"] > 50  # noqa: PLR2004
    floor_counts = {
        round(s["dim"]["mean_nuclei"], 3) for s in (otsu_floor, mce_floor, rb_floor)
    }
    assert len(floor_counts) == 1, floor_counts
    assert mce_full["dim"]["mae_pct"] < 5  # noqa: PLR2004

    chosen_all_blind = p25_summary["variants"]["p25_all_blind"]["parameters"]
    assert chosen_all_blind["nuclei_threshold"] == "robust_background"
    all_fit_params = p25_summary["variants"]["p25_all_seeded_fit"]["parameters"]
    assert (
        all_fit_params
        == p25_summary["variants"]["p25_transfer_seeded_fit"]["parameters"]
    )
    seeded_blind_params = p25_summary["variants"]["p25_all_seeded_blind"]["parameters"]
    floors = {
        "fit": float(
            p25_summary["variants"]["p25_transfer_fit"]["parameters"][
                "nuclei_threshold_range_min"
            ]
        ),
        "seeded and fit": float(all_fit_params["nuclei_threshold_range_min"]),
        "blind with Plate 25": float(chosen_all_blind["nuclei_threshold_range_min"]),
        "seeded without labels, with Plate 25": float(
            seeded_blind_params["nuclei_threshold_range_min"]
        ),
    }
    assert all(0.03 <= floors[k] <= 0.04 for k in list(floors)[:3])  # noqa: PLR2004
    assert floors["seeded without labels, with Plate 25"] < 0.03  # noqa: PLR2004

    p25_rows = [
        (
            "Real CellProfiler 4.2.8",
            labels["cp_original_otsu"],
            stats["cp_original_otsu"],
        ),
        ("Real CellProfiler 4.2.8", labels["cp_original"], stats["cp_original"]),
        ("Real CellProfiler 4.2.8", labels["cp_jenna"], stats["cp_jenna"]),
        (
            "Real CellProfiler 4.2.8",
            labels["cp_v7_seeded_fit"],
            stats["cp_v7_seeded_fit"],
        ),
        (
            "0.0.8 settings chosen on the 16 earlier sites",
            labels["p25_transfer_blind"],
            stats["p25_transfer_blind"],
        ),
        (
            "0.0.8 settings chosen on the 16 earlier sites",
            labels["p25_transfer_blind_policy"],
            stats["p25_transfer_blind_policy"],
        ),
        (
            "0.0.8 settings chosen on the 16 earlier sites",
            labels["p25_transfer_fit"],
            stats["p25_transfer_fit"],
        ),
        (
            "0.0.8 settings chosen on the 16 earlier sites",
            labels["p25_transfer_seeded_blind"],
            stats["p25_transfer_seeded_blind"],
        ),
        (
            "0.0.8 settings chosen on the 16 earlier sites",
            labels["p25_transfer_seeded_fit"],
            stats["p25_transfer_seeded_fit"],
        ),
        (
            "0.0.8 with Plate 25 in the search",
            labels["p25_all_blind"],
            stats["p25_all_blind"],
        ),
        (
            "0.0.8 with Plate 25 in the search",
            labels["p25_all_seeded_blind"],
            stats["p25_all_seeded_blind"],
        ),
        (
            "0.0.8 with Plate 25 in the search",
            labels["p25_all_seeded_fit"],
            stats["p25_all_seeded_fit"],
        ),
    ]

    # ---- Prose.
    gaps = f"""
<p>The earlier version of autoseg lacked several options. Jenna's file uses most of them.
cp-anywhere 0.0.8 adds them. The table lists each gap and where 0.0.8 handles it.
The line numbers refer to the installed 0.0.8 package.</p>
{gaps_table(sources)}
<p>The replay of Jenna's file now matches real CellProfiler without edits to the Identify settings.
Against real CellProfiler on the same file, nuclei F1 is {r_jenna["nuclei_f1"]:.2f} and cells F1 is {r_jenna["cells_f1"]:.2f}.
The replay of the original file gives the same counts and scores as real CellProfiler does ({r_orig["nuclei_mean_count"]:.1f} against {orig["nuclei_mean_count"]:.1f} nuclei).
Both replays ran with the low-resolution maxima option on, as in the files.</p>
"""

    retry = f"""
<p>This section runs the same {ref["n_sites"]} sites again with the released 0.0.8 package.
Every search uses {summary["trials"]} trials and seed {summary["seed"]}.
The five searches differ in what they are told.</p>
<ul>
<li><strong>Blind.</strong> Autoseg with its defaults. It never sees Jenna's output.</li>
<li><strong>Blind with her rules.</strong> The same search, plus her border rule and her size limits (12 to 60 px). These are rules, not tuned values.</li>
<li><strong>Fit to her labels.</strong> The search also receives the labels from real CellProfiler running her file, and tries to match them. It uses the same rules.</li>
<li><strong>Seeded, no reference.</strong> The search starts from the original <code>.cppipe</code> file and changes only the settings it can search. It sees no labels.</li>
<li><strong>Seeded and fit.</strong> The same start, with her labels. The result is written back to a <code>.cppipe</code> file with <code>write_cppipe</code>, and that file runs in real CellProfiler.</li>
</ul>
{v7_results}
<p>"Fringe" is the share of each nucleus that is dimmer than half of its own bright core.
It is a rough stand-in for the perinuclear bleedthrough that Jenna's notes describe. Lower is better. It is a proxy and has no ground truth.
"F1 on its held-out plates" uses the plates that each search kept out of its own tuning. Each search splits the plates in its own way.</p>
<h3>What the numbers show</h3>
<ul>
<li>The seeded and fit result agrees with Jenna's labels: nuclei F1 {seeded_fit["nuclei_f1"]:.2f} and cells F1 {seeded_fit["cells_f1"]:.2f}.
Real CellProfiler running the exported file gives {real_fit["nuclei_f1"]:.2f} and {real_fit["cells_f1"]:.2f}, so the export holds.
On the plates kept out of the tuning, nuclei F1 is {held_fit["nuclei_f1"]:.2f} in cp-anywhere and {held_real["nuclei_f1"]:.2f} in CellProfiler.</li>
<li>Her border and size rules do the most for blind autoseg. They lift cells F1 from {blind["cells_f1"]:.2f} to {blind_pol["cells_f1"]:.2f} and bring the nuclei count within {abs(blind_pol["nuclei_signed_pct"]):.1f}% of hers.</li>
<li>Blind autoseg alone still does not reach her cells: cells F1 is {blind["cells_f1"]:.2f} and it finds {blind["cells_mean_count"]:.0f} cells against her {ref["cells_mean_count"]:.0f}.
Nuclei F1 is {blind["nuclei_f1"]:.2f}, a little above the earlier version's {earlier["nuclei_f1"]:.2f}.</li>
<li>Seeded without labels is worse than the original file. Nuclei F1 is {seeded_blind["nuclei_f1"]:.2f} against {orig["nuclei_f1"]:.2f}, and the fringe rises from {orig["nuclei_dim_share"]:.3f} to {seeded_blind["nuclei_dim_share"]:.3f}.</li>
</ul>
<h3>The exported settings next to Jenna's</h3>
<p>The seeded and fit search matches her labels, but it chooses different settings.</p>
{settings_html}
<h3>Critique against what Jenna set out to do</h3>
<p>Her notes in the file give two goals. Nuclei must not include the perinuclear bleedthrough in the DNA channel. Cells must cover the F-actin signal, especially for isolated cells.
Read against those goals, the 0.0.8 results leave these problems.</p>
<ol>
<li><strong>It matches her output, not her reasoning.</strong> The fit is circular, because her labels are the score.
It picks Minimum Cross-Entropy, not Robust Background, and a different correction factor.
Its nuclei are {area_gain:.0f}% larger at the median ({seeded_fit["nuclei_median_area"]:.0f} px against {ref["nuclei_median_area"]:.0f} px), and its fringe is {seeded_fit["nuclei_dim_share"]:.3f} against her {ref["nuclei_dim_share"]:.3f}.
That is more of the dim edge she wanted removed, at the same F1.</li>
<li><strong>Without labels, nothing protects her goals.</strong> A search without labels ranks each trial by the number of nuclei of plausible size, times a term that prefers cells covering about half of the image (<code>{esc(sources["score"])}</code>). Neither term measures bleedthrough or F-actin coverage.
Blind and seeded searches also give every nucleus a cell, unless the border rule is set. That is why blind cells outnumber hers.</li>
<li><strong>The answer depends on the number of trials.</strong> The seed does not change it, but a short search picks different settings from a long one (tables below).</li>
<li><strong>The exported file keeps the old notes.</strong> Its nuclei note still says "Thresholding method is Robust Background (not Otsu)", and the setting is now Minimum Cross-Entropy.
Its cells note still says "propagation", and the method is no longer Propagation.
A reader of the file gets the wrong reason for each setting.</li>
<li><strong>Her numbers do not transfer one at a time.</strong> On the blind selection, the border rule lifts nuclei F1 from {ladder["autoseg"]["nuclei_f1"]:.2f} to {ladder["border"]["nuclei_f1"]:.2f}.
Adding her threshold and floor values on top lowers it to {ladder["threshold"]["nuclei_f1"]:.2f}. They work only together with her other settings.</li>
<li><strong>There are no hand labels.</strong> All agreement here is with her output, not with the cells.</li>
</ol>
<h3>How much does the answer change?</h3>
<p>The first test repeats each search with {n_seeds} seeds and {trials_main} trials. The seed does not change the chosen settings or the scores in any search.</p>
{stability_table(runs, "seed")}
<p>The second test changes the number of trials and keeps the seed. Here the choice changes.</p>
{stability_table(trial_runs, "trials")}
<p>Across {len(trial_counts)} trial counts, blind autoseg picked {changed["blind"]} different sets of settings, and its nuclei F1 ranged from {min(blind_f1):.2f} to {max(blind_f1):.2f}.
Seeded without labels picked {changed["seeded_blind"]} different sets, and its nuclei F1 ranged from {min(seeded_blind_f1):.2f} to {max(seeded_blind_f1):.2f}.
Seeded and fit picked {changed["seeded_fit"]} different set{"s" if changed["seeded_fit"] != 1 else ""}, and its nuclei F1 ranged from {min(fit_f1):.2f} to {max(fit_f1):.2f}.
One run does not tell a user whether more trials would change the answer.</p>
"""

    plate25 = f"""
<p>HRCE-1 Plate 25 has two dim wells, AA08 and E08. ReRx found earlier that CellProfiler with Otsu finds three to seven times the Cellpose count there.
Robust Background fixed it, and that is why the original pipeline uses it.
This section asks whether the 0.0.8 settings bring the failure back.</p>
<div class="box">
<p><strong>Read this first.</strong></p>
<ul>
<li>The reference here is a Cellpose nuclei count for each of 24 sites. ReRx saved the counts in its own segmentation check. They are an independent count, not ground truth. The version of Cellpose is not recorded with them.</li>
<li>The per-well sums match <code>plan.md</code>: AA02 {cellpose_well_sums["AA02"]}, AA08 {cellpose_well_sums["AA08"]}, E08 {cellpose_well_sums["E08"]}, and {sum(cellpose_well_sums.values()):,} in all.</li>
<li>The ReRx Cellpose script has no step that removes nuclei at the border. Jenna's file drops them. On the normal wells her count sits {abs(jenna25["normal"]["signed_pct"]):.1f}% under Cellpose, and the original sits {stats["cp_original"]["normal"]["signed_pct"]:+.1f}% over. A lower count there is not necessarily an error.</li>
<li>"Error" is the mean absolute percent difference in nuclei count per site. The dim wells are AA08 and E08. The normal wells are AA02, AA09, AA16 and E16.</li>
</ul></div>
<h3>First, the control</h3>
<p>The test only means something if the known failure appears in this setup.
Real CellProfiler with Otsu on the original pipeline gives an error of {control_all:.1f}% on all sites and {dim_n:.0f} nuclei per dim site.
Robust Background gives {orig_all:.1f}%. These match the numbers in <code>plan.md</code> (107% and 13%).</p>
<h3>Results</h3>
{plate25_summary_table(p25_rows)}
<ul>
<li><strong>The seeded and fit pipeline holds up.</strong> In real CellProfiler it has an error of {fit25["all"]["mae_pct"]:.1f}% against Jenna's {jenna25["all"]["mae_pct"]:.1f}%, and {fit25["dim"]["mae_pct"]:.1f}% on the dim wells.
It was fit on the 16 earlier sites and never saw Plate 25. The same settings in cp-anywhere give {transfer_fit["all"]["mae_pct"]:.1f}%.</li>
<li><strong>Jenna's file does better than the original here.</strong> Her error is {jenna25["all"]["mae_pct"]:.1f}% against {orig_all:.1f}%. On the dim wells it is {jenna25["dim"]["mae_pct"]:.1f}% against {stats["cp_original"]["dim"]["mae_pct"]:.1f}%.
This is a second measure, independent of her own output, that supports her settings.</li>
<li><strong>Blind autoseg is risky on dim wells.</strong> With settings chosen on the 16 earlier sites, its error is {transfer_blind["all"]["mae_pct"]:.1f}% and {transfer_blind["dim"]["mae_pct"]:.1f}% on the dim wells. That is worse than the original.</li>
<li><strong>Dim wells in the evidence fix blind autoseg.</strong> With Plate 25 in the search, blind gets {all_blind["all"]["mae_pct"]:.1f}%. It chose Robust Background with a floor of {float(chosen_all_blind["nuclei_threshold_range_min"]):.3f}.
It learned the protection from the data.</li>
<li><strong>Seeded without labels is not safe.</strong> With Plate 25 in the search it gets {all_seeded_blind["all"]["mae_pct"]:.1f}% and {all_seeded_blind["dim"]["mae_pct"]:.1f}% on the dim wells.
It chose {esc(THRESHOLD_NAMES[str(seeded_blind_params["nuclei_threshold"])])} with a floor of {float(seeded_blind_params["nuclei_threshold_range_min"]):.3f}.</li>
</ul>
<h3>What fixes the dim wells</h3>
<p>The exported pipeline uses Minimum Cross-Entropy. <code>plan.md</code> tested that method alone and found it worse than Robust Background.
The next table shows why the exported pipeline still works. It replays the original pipeline in cp-anywhere and changes one nuclei setting at a time.
The replay of each control matches real CellProfiler: Otsu gives {otsu_as["all"]["mae_pct"]:.1f}%, and Minimum Cross-Entropy gives {mce_as["all"]["mae_pct"]:.1f}%, as in <code>plan.md</code>.</p>
{floor_table(probe)}
<ul>
<li>A lower threshold bound of 0.038 (the floor) takes the dim-well error with Otsu from {otsu_as["dim"]["mae_pct"]:.0f}% to {otsu_floor["dim"]["mae_pct"]:.0f}%.</li>
<li>With the floor, Otsu, Minimum Cross-Entropy and Robust Background give the same count on the dim wells ({otsu_floor["dim"]["mean_nuclei"]:.0f} per site). This is what to expect if the floor, and not the method, sets the threshold on those wells.</li>
<li>Shape declumping alone ({otsu_shape["dim"]["mae_pct"]:.0f}%) and correction 1.5 alone ({otsu_corr["dim"]["mae_pct"]:.0f}%) help but do not fix it.</li>
<li>The floor with Shape declumping brings the dim wells to {mce_full["dim"]["mae_pct"]:.1f}% ({mce_full["dim"]["mean_nuclei"]:.0f} nuclei per site against Cellpose's {stats["cp_jenna"]["dim"]["mean_cellpose"]:.0f}).</li>
</ul>
<p>The floor is the setting in Jenna's pull request that matters here.
Autoseg's floor range is 0 to 0.05. It chose {floors["fit"]:.3f} when it fit her labels, {floors["seeded and fit"]:.3f} when seeded and fit, and {floors["blind with Plate 25"]:.3f} when blind with Plate 25 in the search.
Seeded without labels, with Plate 25 in the search, chose {floors["seeded without labels, with Plate 25"]:.3f}, and that run failed on the dim wells.</p>
<p>The floor is a fixed number on a 0 to 1 intensity scale. A value that works for these wells can cut real nuclei in a dimmer field.
No site in this test is dimmer than AA08 and E08, so this report cannot say where the floor fails.</p>
"""
    next_steps = f"""
<ul>
<li><strong>Add label-free terms to the search.</strong> Score the fringe of each nucleus and the F-actin coverage of isolated cells. Today a search without labels cannot tell that it gave up Jenna's goals. Seeded without labels made the fringe worse.</li>
<li><strong>Do not accept a seeded result that is worse than its seed.</strong> Seeded without labels scored below the original file on nuclei F1 ({seeded_blind["nuclei_f1"]:.2f} against {orig["nuclei_f1"]:.2f}). Compare with the seed before writing the file.</li>
<li><strong>Let a user pin the threshold floor or method.</strong> Blind autoseg found a good floor when Plate 25 was in its evidence. Seeded without labels did not, even with Plate 25 in its evidence.</li>
<li><strong>Rewrite the notes of changed modules in <code>write_cppipe</code>.</strong> Record the old and new value, the score, the version and the seed. The exported file now carries notes that describe settings it no longer has.</li>
<li><strong>Report how much the answer changes with the number of trials</strong>, as the second table above does. One run gives no sign of it. The seed made no difference in these searches.</li>
<li><strong>Replay whole pipeline files.</strong> Both PR #18 files load whole in this version. The replays here still keep only the Identify modules.</li>
<li><strong>Label crops by hand.</strong> About 20 crops would show whether Jenna's settings are more accurate, and not only different. The same crops would show whether the exported pipeline is closer to the cells or only to her output.</li>
<li><strong>Test a dimmer field.</strong> Plate 25 is the dimmest known set. A field dimmer than AA08 would test the floor.</li>
</ul>
"""
    method = f"""
<ul>
<li>The 16 earlier sites are in <code>sites.csv</code>. The 24 Plate 25 sites are in <code>sites_plate25.csv</code>. The Cellpose counts are in <code>plate25_cellpose_counts.csv</code>.</li>
<li>cp-anywhere {esc(summary["cp_anywhere_version"])} ran every search with {summary["trials"]} trials, seed {summary["seed"]}, pixel size 0.65 µm, and a nucleus diameter of {summary["typical_diameter_px"]:.1f} px. Her size limits (12 to 60 px) are given to autoseg as {summary["size_range_multiples"][0]:.2f} to {summary["size_range_multiples"][1]:.2f} times that diameter.</li>
<li>The seed test used seeds {", ".join(str(s) for s in sorted({r["seed"] for r in runs}))}. The trial test used {", ".join(str(t) for t in trial_counts)} trials.</li>
<li>Searches that have a reference score nuclei by F1 and cells by foreground Dice. Searches without a reference use the ranking described in the critique above.</li>
<li>With Plate 25 in the search, one half of the plates held {len(p25_summary["variants"]["p25_all_blind"]["tuning_ids"])} sites and the other held {len(p25_summary["variants"]["p25_all_blind"]["validation_ids"])}, because the split is by whole plate.</li>
<li>The cp-anywhere examples and tables replay with Identify modules only. The whole files load in this version, but these replays keep only the Identify modules.</li>
</ul>
"""
    return {
        "gaps": gaps,
        "retry": retry,
        "plate25": plate25,
        "next": next_steps,
        "method7": method,
    }
