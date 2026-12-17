"""Build an offline visual review from the saved CellProfiler runs."""

import argparse
import base64
import io
import json
from dataclasses import dataclass
from html import escape
from pathlib import Path

import numpy as np
from common import HERE, load_channels, read_sites
from PIL import Image
from score_v007 import load_labels

REFERENCE = (255, 180, 79)
FIT = (74, 229, 255)
METHODS = ("cp_jenna", "cp_v7_seeded_fit")


@dataclass(frozen=True)
class Crop:
    """One review window in zero-based source-image pixels."""

    site: str
    channel: str
    x: int
    y: int
    size: int
    title: str
    question: str


CROPS = (
    Crop(
        "HRCE-2_P5_Q08_s4",
        "DNA",
        192,
        608,
        192,
        "Nuclei: a larger difference",
        "Where do the outlines cut into a nucleus or extend into a dim halo?",
    ),
    Crop(
        "HRCE-2_P5_R16_s2",
        "Actin",
        352,
        0,
        224,
        "F-actin: a cell near the top of the field",
        "Which parts of the F-actin signal belong to the cell near the top? "
        "Does either outline include a neighbor?",
    ),
    Crop(
        "HRCE-1_P22_Z14_s2",
        "Actin",
        704,
        416,
        320,
        "F-actin: a boundary between cells",
        "Which outline follows the F-actin near the cell edge? Are any bright "
        "strands outside both outlines?",
    ),
    Crop(
        "HRCE-1_P25_AA08_s3",
        "DNA",
        160,
        368,
        192,
        "Dim well AA08: a larger difference",
        "Are any faint nuclei missing? Does either configuration merge nearby "
        "nuclei or split one nucleus into several?",
    ),
    Crop(
        "HRCE-1_P25_E08_s2",
        "DNA",
        464,
        768,
        192,
        "Dim well E08: a closer match",
        "Do the differences follow the edges of nuclei or the dim signal around them?",
    ),
    Crop(
        "HRCE-1_P22_I20_s3",
        "DNA",
        768,
        352,
        192,
        "Nuclei: a close match",
        "Do both outlines miss the same features? Mask agreement does not settle "
        "whether either outline is correct.",
    ),
)

STYLE = """
:root { color-scheme: dark; background: #101319; color: #e7ecf3; }
* { box-sizing: border-box; }
body { margin: 0; font: 16px/1.55 system-ui, sans-serif; }
main { max-width: 1216px; margin: auto; padding: 40px clamp(16px, 4vw, 48px); }
h1, h2, p, figcaption { text-align: left; }
h1 { font-size: clamp(1.85rem, 5vw, 3rem); line-height: 1.15; margin: 0 0 1rem; }
h1 a { color: inherit; text-decoration-color: #6a7e91; }
h2 { line-height: 1.25; margin: 0 0 .45rem; }
p { margin: 0 0 .75rem; }
.lede, .notes { max-width: 76ch; }
nav, .notes { margin-top: 1.5rem; }
nav ol { padding-left: 1.5rem; margin-top: .35rem; }
a { color: #9ae5ff; text-underline-offset: .2em; }
article, footer { margin-top: 56px; border-top: 1px solid #3a4655; padding-top: 24px; }
.meta { color: #bdc9d7; font-size: .93rem; overflow-wrap: anywhere; }
.panels { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
figure { min-width: 0; margin: 0; }
figcaption { margin-bottom: 5px; font-weight: 600; }
img { display: block; width: 100%; height: auto; border: 1px solid #3a4655; }
.reference { color: rgb(255, 180, 79); }
.fit { color: rgb(74, 229, 255); }
.readout { margin-top: .75rem; }
details { margin-top: 1.25rem; }
summary { padding: .5rem 0; cursor: pointer; }
.full-field { max-width: 1024px; }
.full-field figure { margin-top: 1.25rem; }
@media (max-width: 700px) {
  .panels { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .panels figure:nth-child(1) { grid-area: 1 / 1; }
  .panels figure:nth-child(4) { grid-area: 1 / 2; }
  .panels figure:nth-child(2) { grid-area: 2 / 1; }
  .panels figure:nth-child(3) { grid-area: 2 / 2; }
}
"""


def inner_edges(labels: np.ndarray) -> np.ndarray:
    """Mark one-pixel inside edges, including borders between object labels."""
    edge = np.zeros(labels.shape, dtype=bool)
    for axis in (0, 1):
        values = np.moveaxis(labels, axis, 0)
        along = np.moveaxis(edge, axis, 0)
        changes = values[1:] != values[:-1]
        along[1:] |= changes
        along[:-1] |= changes
    edge &= labels > 0
    return edge


def panel(label: str, role: str, rgb: np.ndarray, description: str) -> str:
    """Embed a lossless image so the HTML travels alone."""
    with io.BytesIO() as buffer:
        Image.fromarray(rgb).save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    width = rgb.shape[1]
    return (
        f'<figure><figcaption class="{role}">{escape(label)}</figcaption>'
        f'<img width="{width}" height="{rgb.shape[0]}" alt="{escape(description)}" '
        f'src="data:image/png;base64,{encoded}"></figure>'
    )


def image_panels(
    image: np.ndarray, ref: np.ndarray, fit: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Draw aligned full fields; use the same display range for all panels."""
    low, high = np.percentile(image, [1, 99.5])
    unit = np.clip((image - low) / max(high - low, 1), 0, 1)
    gray = np.repeat(np.rint(unit * 255).astype(np.uint8)[..., None], 3, axis=2)
    ref_overlay, fit_overlay = gray.copy(), gray.copy()
    ref_overlay[inner_edges(ref)] = REFERENCE
    fit_overlay[inner_edges(fit)] = FIT
    a, b = ref > 0, fit > 0
    diff = gray // 2
    diff[a & ~b] = REFERENCE
    diff[b & ~a] = FIT
    return gray, ref_overlay, fit_overlay, diff


def card(crop: Crop, row: dict[str, str], source: Path, work: Path, cohort: str) -> str:
    """Draw the same window on the input image and both sets of masks."""
    image = load_channels(source, row)[crop.channel]
    kind = "nuclei" if crop.channel == "DNA" else "cells"
    ref, fit = (load_labels(work, method, row)[kind] for method in METHODS)
    if ref.shape != image.shape or fit.shape != image.shape:
        raise ValueError(f"{crop.site}: source and mask shapes differ")
    x, y, size = crop.x, crop.y, crop.size
    if min(x, y) < 0 or y + size > image.shape[0] or x + size > image.shape[1]:
        raise ValueError(f"{crop.site}: crop falls outside the image")
    window = np.s_[y : y + size, x : x + size]
    a, b = ref[window] > 0, fit[window] > 0
    ref_only, fit_only = a & ~b, b & ~a
    images = image_panels(image, ref, fit)
    labels = (
        ("No outlines", "raw", f"{crop.channel} signal in {crop.site}"),
        ("Reference", "reference", f"Reference {kind} outlines"),
        ("cp-anywhere fit", "fit", f"Fitted {kind} outlines"),
        ("Pixel differences", "difference", "Pixels in only one mask"),
    )
    panels = "\n".join(
        panel(title, role, rgb[window], f"Crop: {desc}")
        for rgb, (title, role, desc) in zip(images, labels, strict=True)
    )
    full_panels = "\n".join(
        panel(title, role, rgb, f"Full field: {desc}")
        for rgb, (title, role, desc) in zip(images, labels, strict=True)
    )
    return f"""<article id="{crop.site}" data-site="{crop.site}"
  data-channel="{crop.channel}" data-x="{x}" data-y="{y}" data-size="{size}">
<h2>{escape(crop.title)}</h2>
<p class="meta">{crop.site} · {cohort} · {crop.channel} ·
{size} &times; {size} px at x={x}, y={y}</p>
<div class="panels">{panels}</div>
<p class="readout">
<span class="reference">Reference only: {ref_only.sum():,} px</span> ·
<span class="fit">Fit only: {fit_only.sum():,} px</span> ·
Both: {(a & b).sum():,} px</p>
<p>{escape(crop.question)}</p>
<details open>
<summary>Whole image ({image.shape[1]} &times; {image.shape[0]} px)</summary>
<div class="full-field">{full_panels}</div>
</details>
</article>"""


def build(source: Path, work: Path) -> str:
    """Read the saved split and render the six review examples."""
    summary = json.loads((work / "cpanywhere_v007_summary.json").read_text())
    run = summary["variants"]["v7_seeded_fit"]
    held_out = set(run["validation_ids"])
    tuning = set(run["tuning_ids"])
    plate25_sites = read_sites(HERE / "sites_plate25.csv")
    p25 = {r["site_id"] for r in plate25_sites}
    if tuning & (held_out | p25):
        raise ValueError("The review sites must not include tuning data")
    all_sites = read_sites(HERE / "sites.csv") + plate25_sites
    rows = {r["site_id"]: r for r in all_sites}
    cards = []
    for crop in CROPS:
        if crop.site not in held_out | p25:
            raise ValueError(f"{crop.site} was not in a held-out set")
        cohort = "Plate 25 transfer" if crop.site in p25 else "Held-out plate"
        cards.append(card(crop, rows[crop.site], source, work, cohort))
    links = "".join(
        f'<li><a href="#{c.site}">{escape(c.title)}</a></li>' for c in CROPS
    )
    version = escape(summary["cp_anywhere_version"])
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RxRx19a segmentation image review</title>
<style>{STYLE}</style>
</head>
<body><main>
<h1><a href="https://github.com/WayScience/RxRx19a-reanalysis">RxRx19a</a>
segmentation image review</h1>
<p class="lede">How well do these outlines separate nuclei and cells?</p>
<div class="notes">
<p>Compare two configurations on the same images, both run in CellProfiler 4.2.8.
The cp-anywhere {version} search started from the original configuration.
It used masks from the updated configuration, labeled Reference, to guide its search.
It did not tune on these sites.
The Reference is a comparison, not an answer key.</p>
<h2>Questions to consider</h2>
<ul>
<li>Does either configuration miss a nucleus, split one in two, or join neighbors?</li>
<li>Do the nuclei outlines leave out the dim halo without cutting into nuclei?</li>
<li>Do the cell outlines cover F-actin without including signal from nearby cells?</li>
</ul>
<p>Compare the outlines with the panel that has none.
Below each crop, the whole image views show the same field one panel per row.
The difference panel marks pixels covered only by the
<span class="reference">Reference (orange)</span> or by the
<span class="fit">cp-anywhere fit (cyan)</span>.
It does not show splits or merges that leave the same pixels covered.</p>
<p>In your feedback, note the site ID and what you see in the source image.
Say which result you prefer, or whether both or neither look acceptable.
Note where the image is too ambiguous to tell.</p>
</div>
<nav aria-label="Review crops"><strong>Review crops</strong><ol>{links}</ol></nav>
{"".join(cards)}
<footer>
<h2>How we chose these examples</h2>
<p>We chose six crops for visual review, not at random.
They include close matches, larger differences, and examples from both dim wells.
They do not estimate how often either configuration makes a mistake.
We have no hand-drawn outlines for these sites.</p>
<p>Each set of panels uses the same display range from its source channel.
The range spans the 1st to 99.5th percentiles of the full image.
The difference panel darkens the image to show the colored pixels.</p>
<p>Images: <a href="https://www.rxrx.ai/rxrx19a">RxRx19a by Recursion</a>
(<a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>).
We cropped the images, adjusted display contrast, and added outlines.
Reference configuration: <a href="https://github.com/WayScience/RxRx19a-reanalysis/pull/18">
ReRx pull request 18</a>, snapshot 719cf90.</p>
</footer>
</main></body></html>
"""


def main() -> None:
    """Write the standalone HTML report."""
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("--source-root", "--work-dir", "--out"):
        parser.add_argument(flag, type=Path, required=True)
    args = parser.parse_args()
    html = build(args.source_root, args.work_dir)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html, encoding="utf-8")
    print(f"Wrote {args.out} with {len(CROPS)} crops and their full fields.")


if __name__ == "__main__":
    main()
