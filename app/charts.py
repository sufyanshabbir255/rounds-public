"""
Inline-SVG chart helpers.

Everything renders server-side as SVG embedded straight into the page. No
charting library, no CDN, no build step — which keeps deployment to one
`git clone`, keeps a strict CSP possible, and means charts appear in the first
paint rather than after a JS round-trip.

COLOR RULES (from the data-viz method — do not improvise here):

* Colour is assigned by the JOB it does, never by taste:
    - status    → pass / partial / fail. A FIXED reserved palette, never reused
                  for "series 3". Always shipped with a text label, never colour
                  alone — one of these steps is deliberately low-contrast on
                  white, and the label is the mitigation.
    - sequential → magnitude (score heat). ONE hue, light→dark. Never a rainbow.
    - categorical → identity. Fixed slot order, never cycled.
* The palettes below were validated with the method's own validator against
  THIS app's surfaces (#ffffff light, #1b1f26 dark), not eyeballed. Categorical
  slots 1-3 pass every gate in both modes on the all-pairs list; past three
  slots the set can't clear the floors, so charts here cap at three series and
  fold the rest into "Other".
* Text never wears the series colour — values and labels stay in ink tokens and
  the coloured mark beside them carries the identity.

Re-run before changing any hex:
    node scripts/validate_palette.js "<hex,…>" --mode light --surface "#ffffff"
"""

from __future__ import annotations

import math
from markupsafe import Markup

# ---------------------------------------------------------------------------
# Palette
# ---------------------------------------------------------------------------
# Emitted as CSS custom properties by `chart_style()` so light/dark swap in one
# place and the SVG bodies are written against roles rather than raw hex.

STATUS = {
    "pass": "var(--c-good)",
    "partial": "var(--c-warn)",
    "fail": "var(--c-crit)",
    "none": "var(--c-empty)",
}

SERIES = ["var(--c-s1)", "var(--c-s2)", "var(--c-s3)"]

# Ordinal blue ramp for score heat. Light mode starts at step 250 and dark stops
# at step 600 — the method's floor for ORDINAL ramps, where even the step
# nearest the surface must stay legible (a sequential ramp may fade to nothing;
# a discrete cell may not).
HEAT_STEPS = 5


def chart_style() -> Markup:
    """The CSS custom properties every chart on the page reads.

    Included once per page via the base template.
    """
    return Markup("")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _esc(text) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _short(text, limit: int = 28) -> str:
    """Trim a label to fit its gutter.

    A long challenge title otherwise overruns the label column and prints on top
    of the bars. An ellipsis is the lesser evil — the untruncated text is still
    in the hover tooltip.
    """
    text = str(text)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip(" ,(-") + "\u2026"


def status_for(pct: float | None) -> str:
    """Map a score to its reserved status slot."""
    if pct is None:
        return "none"
    if pct >= 100:
        return "pass"
    if pct > 0:
        return "partial"
    return "fail"


def heat_level(pct: float | None) -> int:
    """Bucket a 0-100 score into an ordinal ramp step (0 = no attempt)."""
    if pct is None:
        return 0
    if pct <= 0:
        return 1
    return min(HEAT_STEPS, 1 + math.ceil(pct / 100 * (HEAT_STEPS - 1)))


# ---------------------------------------------------------------------------
# Donut — a single headline proportion
# ---------------------------------------------------------------------------

def donut(value: int, total: int, label: str = "solved", size: int = 148) -> Markup:
    """One proportion, stated as a figure with a ring around it.

    The number in the middle is the point; the ring is the at-a-glance version.
    Not used for more than one proportion — that's a bar chart's job.
    """
    total = max(total, 0)
    pct = (value / total * 100) if total else 0
    r = size / 2 - 11
    circumference = 2 * math.pi * r
    dash = circumference * pct / 100

    return Markup(f"""
<svg class="ch-donut" viewBox="0 0 {size} {size}" width="{size}" height="{size}"
     role="img" aria-label="{_esc(value)} of {_esc(total)} {_esc(label)}">
  <circle cx="{size/2}" cy="{size/2}" r="{r}" fill="none"
          stroke="var(--c-track)" stroke-width="11"/>
  <circle cx="{size/2}" cy="{size/2}" r="{r}" fill="none"
          stroke="var(--c-good)" stroke-width="11" stroke-linecap="round"
          stroke-dasharray="{dash:.2f} {circumference - dash:.2f}"
          transform="rotate(-90 {size/2} {size/2})"/>
  <text x="{size/2}" y="{size/2 - 2}" text-anchor="middle"
        class="ch-donut-value">{_esc(value)}<tspan class="ch-donut-of">/{_esc(total)}</tspan></text>
  <text x="{size/2}" y="{size/2 + 18}" text-anchor="middle"
        class="ch-donut-label">{_esc(label)}</text>
</svg>""")


# ---------------------------------------------------------------------------
# Horizontal bars — magnitude across named things
# ---------------------------------------------------------------------------

def hbars(
    items: list[dict],
    max_value: float | None = None,
    unit: str = "%",
    label_width: int = 190,
) -> Markup:
    """Ranked horizontal bars. `items` = [{label, value, status?, note?}, ...].

    Horizontal because the labels are words (challenge titles, trainee names) —
    vertical bars would force rotated labels, which are measurably slower to
    read.

    Built from HTML rather than SVG, for the same reason `columns()` is: an SVG
    with a fixed viewBox either distorts its text (`preserveAspectRatio="none"`)
    or letterboxes itself inside a wider container (`meet`), leaving half the
    card empty. A CSS grid fills whatever width it is given and keeps the labels
    crisp at any size.

    Every bar carries its value as a direct label, so colour is never the only
    channel.
    """
    if not items:
        return Markup('<p class="muted" style="font-size:13px">Nothing to show yet.</p>')

    top = max_value if max_value is not None else max((i["value"] for i in items), default=1)
    top = max(top, 1)

    rows = []
    for item in items:
        value = item["value"]
        frac = max(0.0, min(1.0, value / top))
        colour = STATUS.get(item.get("status", ""), "var(--c-s1)")
        note = item.get("note", "")
        title = f'{item["label"]} — {value}{unit}' + (f" ({note})" if note else "")

        rows.append(f"""
  <div class="ch-hrow" title="{_esc(title)}">
    <span class="ch-hlabel">{_esc(_short(item['label']))}</span>
    <span class="ch-htrack"><span class="ch-hfill"
      style="width:{max(frac * 100, 0.8):.1f}%;background:{colour}"></span></span>
    <span class="ch-hvalue">{_esc(value)}{_esc(unit)}</span>
    <span class="ch-hnote">{_esc(note)}</span>
  </div>""")

    return Markup(
        f'<div class="ch-hbars" style="--ch-label:{label_width}px" role="img">'
        f'{"".join(rows)}\n  </div>'
    )


# ---------------------------------------------------------------------------
# Column chart — distribution across ordered buckets
# ---------------------------------------------------------------------------

def columns(
    buckets: list[dict],
    height: int = 132,
    unit: str = "",
    y_label: str = "",
    x_label: str = "",
) -> Markup:
    """Vertical columns for an ORDERED axis (score bands, attempt counts).

    `y_label` and `x_label` are NOT optional decoration — a bar chart without
    them is a picture of some numbers. "14" and "60" mean nothing until the
    reader is told they are trainee-challenge pairs, and "0 / 1-49 / 100" means
    nothing until they are told it is a score. Callers should always pass both;
    they default to empty only so the signature stays usable for a sparkline.

    Built from HTML boxes rather than SVG on purpose. A stretched-to-fit SVG
    (`preserveAspectRatio="none"`) scales x and y independently, which smears
    any text inside it into an unreadable condensed face — and the labels are
    the whole point of this chart.
    """
    if not buckets:
        return Markup('<p class="muted" style="font-size:13px">No data yet.</p>')

    top = max((b["value"] for b in buckets), default=1) or 1
    cols = []
    for bucket in buckets:
        value = bucket["value"]
        colour = STATUS.get(bucket.get("status", ""), "var(--c-s1)")

        if value:
            pct = (value / top) * 100
            bar = (f'<div class="ch-c-bar" style="height:{max(pct, 2):.1f}%;'
                   f'background:{colour}"></div>')
            label = f'<div class="ch-c-v">{_esc(value)}</div>'
        else:
            # An empty bucket gets NO bar. The previous version floored every
            # bar at 1.2% height, so a zero rendered as a thin coloured sliver
            # sitting on the axis — which reads as a small amount of something
            # rather than as none of it. Zero is shown as a muted numeral above
            # an empty slot instead.
            bar = ""
            label = '<div class="ch-c-v ch-c-zero">0</div>'

        cols.append(f"""
    <div class="ch-c" title="{_esc(bucket['label'])}: {_esc(value)}{_esc(unit)}">
      {label}
      <div class="ch-c-track">{bar}</div>
      <div class="ch-c-l">{_esc(bucket['label'])}</div>
    </div>""")

    head = (f'<div class="ch-axis-y">{_esc(y_label)}</div>' if y_label else "")
    foot = (f'<div class="ch-axis-x">{_esc(x_label)}</div>' if x_label else "")

    return Markup(
        f'{head}<div class="ch-columns" style="--ch-h:{height}px" role="img">'
        f'{"".join(cols)}\n  </div>{foot}'
    )


# ---------------------------------------------------------------------------
# Area — change over time
# ---------------------------------------------------------------------------

def area(points: list[dict], height: int = 108) -> Markup:
    """Submissions over time — a line with a soft fill under it.

    The plot itself stays a stretched SVG, which is fine for pure geometry: a
    polyline has no glyphs to distort, and `vector-effect` holds the stroke to
    an even weight at any aspect ratio. The axis labels sit in HTML underneath
    for the same reason `columns()` is HTML — text and non-uniform scaling don't
    mix.

    One series, so no legend: the card heading names it. Only the endpoints and
    the peak get a marker; a dot on every point is noise.
    """
    if not points:
        return Markup('<p class="muted" style="font-size:13px">No activity yet.</p>')
    if len(points) == 1:
        points = points + points        # a single day still needs a segment

    top = max((p["value"] for p in points), default=1) or 1
    n = len(points)
    step = 100.0 / max(n - 1, 1)

    coords = [(i * step, 100 - (p["value"] / top) * 90) for i, p in enumerate(points)]
    line = " ".join(f"{x:.2f},{y:.2f}" for x, y in coords)
    fill = "0,100 " + line + " 100,100"

    peak = max(range(n), key=lambda i: points[i]["value"])
    # No point markers: a circle inside a non-uniformly stretched SVG renders as
    # an ellipse, and the distortion is obvious. The peak is called out in the
    # axis line underneath instead, which is more useful than a dot anyway.

    return Markup(f"""
<div class="ch-area-wrap">
  <svg class="ch-area" viewBox="0 0 100 100" preserveAspectRatio="none"
       height="{height}" width="100%" role="img"
       aria-label="Submissions per day, peaking at {_esc(points[peak]['value'])} on {_esc(points[peak]['label'])}">
    <defs>
      <linearGradient id="ch-area-fill" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="var(--c-s1)" stop-opacity="0.28"/>
        <stop offset="100%" stop-color="var(--c-s1)" stop-opacity="0.02"/>
      </linearGradient>
    </defs>
    <polygon points="{fill}" fill="url(#ch-area-fill)"/>
    <polyline points="{line}" fill="none" stroke="var(--c-s1)" stroke-width="2"
              vector-effect="non-scaling-stroke" stroke-linejoin="round"
              stroke-linecap="round"/>
  </svg>
  <div class="ch-area-axis">
    <span>{_esc(points[0]['label'])}</span>
    <span class="ch-area-peak">peak {_esc(points[peak]['value'])} · {_esc(points[peak]['label'])}</span>
    <span>{_esc(points[-1]['label'])}</span>
  </div>
</div>""")


# ---------------------------------------------------------------------------
# Stacked status bar — composition of one whole
# ---------------------------------------------------------------------------

def status_bar(passed: int, partial: int, failed: int, untried: int = 0) -> Markup:
    """One bar showing how a set of attempts breaks down.

    HTML, not SVG, and for the reason that has now caught this file three
    times: an SVG scaled with preserveAspectRatio="none" stretches its
    coordinate system unevenly. This bar rendered 697px wide from a 100-unit
    viewBox — 6.97x across, 1x down — so rx="2" became a corner 13.9px wide
    and 2.0px tall on a bar only 10px high. Flattened ellipses, not rounded
    ends. The same stretch smeared the labels in columns() and letterboxed
    hbars(); both moved to HTML, and so does this.

    In HTML a radius is the radius you asked for at any width.

    A gap between segments is kept deliberately: abutting fills read as one
    blurred mass otherwise. It is a real 2px gap now rather than 0.4 viewBox
    units, which was 2.8px here and something else at every other width.
    """
    total = passed + partial + failed + untried
    if not total:
        return Markup("")

    segments = [
        ("pass", passed, "Solved"),
        ("partial", partial, "Partial"),
        ("fail", failed, "Failed"),
        ("none", untried, "Not attempted"),
    ]

    parts, described = [], []
    for key, count, label in segments:
        if not count:
            continue
        pct = count / total * 100
        described.append(f"{label} {count}")
        parts.append(
            f'<span class="ch-sb-seg" style="flex-basis:{pct:.3f}%;'
            f'background:{STATUS[key]}" title="{_esc(label)}: {count}"></span>'
        )

    return Markup(
        f'<div class="ch-statusbar" role="img" '
        f'aria-label="{_esc(", ".join(described))}">{"".join(parts)}</div>'
    )


def legend(entries: list[tuple[str, str]]) -> Markup:
    """Legend for any chart with two or more encoded categories.

    Never optional above one series: colour alone is not an accessible channel,
    so the swatch always sits beside its name.
    """
    items = "".join(
        f'<span class="ch-key"><i style="background:{STATUS.get(key, key)}"></i>{_esc(name)}</span>'
        for key, name in entries
    )
    return Markup(f'<div class="ch-legend">{items}</div>')


# ---------------------------------------------------------------------------
# Performance tier
# ---------------------------------------------------------------------------

def tier_ring(overall: int, tier_slug: str, size: int = 168) -> Markup:
    """The cohort's standing as a ring with the tier named inside it.

    The tier NAME is always written, never implied by the metallic colour
    alone — the colour is decoration on a label that already says "Silver".

    The ring animates from empty on load, which is the one place motion earns
    its keep here: it draws the eye to the single number the card exists for.
    `prefers-reduced-motion` removes it entirely (see the stylesheet).
    """
    r = size / 2 - 13
    circumference = 2 * math.pi * r
    dash = circumference * max(0, min(100, overall)) / 100

    return Markup(f"""
<svg class="tier-ring" viewBox="0 0 {size} {size}" width="{size}" height="{size}"
     role="img" aria-label="{_esc(tier_slug.title())} — {_esc(overall)} out of 100"
     style="--dash:{dash:.2f};--gap:{circumference - dash:.2f}">
  <circle cx="{size/2}" cy="{size/2}" r="{r}" fill="none"
          stroke="var(--c-track)" stroke-width="12"/>
  <circle class="tier-ring-fill" cx="{size/2}" cy="{size/2}" r="{r}" fill="none"
          stroke="var(--tier)" stroke-width="12" stroke-linecap="round"
          transform="rotate(-90 {size/2} {size/2})"/>
  <text x="{size/2}" y="{size/2 - 4}" text-anchor="middle" class="tier-ring-value">{_esc(overall)}</text>
  <text x="{size/2}" y="{size/2 + 20}" text-anchor="middle" class="tier-ring-of">out of 100</text>
</svg>""")


def tier_scale(overall: int, thresholds: list) -> Markup:
    """Where this sits on the tier scale, with every boundary printed.

    The thresholds are on the page on purpose. A grade whose cut-offs are
    hidden is a grade nobody can argue with, and this one is a judgement call
    that deserves arguing with.
    """
    # thresholds arrive high-to-low; the scale reads low-to-high.
    bands = sorted(thresholds, key=lambda t: t[1])
    segments = []
    for i, (name, floor) in enumerate(bands):
        ceiling = bands[i + 1][1] if i + 1 < len(bands) else 100
        width = ceiling - floor
        segments.append(
            f'<div class="tier-band tier-{name.lower()}" style="flex:{width} 0 0">'
            f'<span class="tier-band-name">{_esc(name)}</span>'
            f'<span class="tier-band-floor">{_esc(floor)}</span></div>'
        )

    return Markup(
        f'<div class="tier-scale">'
        f'<div class="tier-bands">{"".join(segments)}</div>'
        f'<div class="tier-marker" style="left:{max(0, min(100, overall))}%">'
        f'<span class="tier-marker-dot"></span></div>'
        f'</div>'
    )


# ---------------------------------------------------------------------------
# Trophy icons
# ---------------------------------------------------------------------------
# Drawn inline rather than pulled from an icon font or an emoji: they scale,
# they recolour with the tier, and they add no network request. One consistent
# stroke style on a 24px grid.

_TROPHY_PATHS = {
    "star": '<path d="M12 3.2l2.6 5.6 6 .8-4.4 4.2 1.1 6-5.3-2.9-5.3 2.9 1.1-6L3.4 9.6l6-.8z"/>',
    "flag": '<path d="M6 21V4"/><path d="M6 4.6h11l-2.2 3.9L17 12.4H6"/>',
    "crown": '<path d="M4 8.5l3.4 3L12 5l4.6 6.5 3.4-3-1.6 9.5H5.6z"/><path d="M5 21h14"/>',
    "compass": '<circle cx="12" cy="12" r="8.5"/><path d="M15.2 8.8l-1.9 4.5-4.5 1.9 1.9-4.5z"/>',
    "bolt": '<path d="M13.2 3L5.6 13.4h5.1L10 21l7.6-10.4h-5.1z"/>',
    "shield": '<path d="M12 3.2l7 2.6v5.4c0 4.2-2.9 7.6-7 9.6-4.1-2-7-5.4-7-9.6V5.8z"/><path d="M9 12.2l2.2 2.2 4-4.2"/>',
}


def trophy_icon(name: str, size: int = 22) -> Markup:
    """One trophy glyph. Unknown names fall back to the star rather than
    rendering an empty box."""
    path = _TROPHY_PATHS.get(name, _TROPHY_PATHS["star"])
    return Markup(
        f'<svg viewBox="0 0 24 24" width="{size}" height="{size}" fill="none" '
        f'stroke="currentColor" stroke-width="1.6" stroke-linecap="round" '
        f'stroke-linejoin="round" aria-hidden="true">{path}</svg>'
    )
