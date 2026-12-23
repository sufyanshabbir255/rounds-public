# Rounds — design context

**Self-contained brief.** Paste or upload this whole file into a design tool or a
fresh Claude conversation and it has everything needed to critique or redesign
the interface without seeing the codebase.

---

## 1. What Rounds is

A training platform with automated grading. An instructor teaches small cohorts
(~8–12 people, roughly 8 cohorts a year); trainees log in, read a coding
challenge, write code in the browser, and are graded instantly against hidden
test cases. Every result is recorded per cohort, permanently.

**Two audiences, opposite needs:**

| | Instructor (one person — the owner) | Trainee (8–12 per cohort) |
|---|---|---|
| Comes to | Find out who is struggling and with what, before the next session | Solve the challenge that was just assigned |
| Frequency | A few times a week, often minutes before a live call | Once or twice a week, evenings |
| Wants | Density. Every trainee × every challenge on one screen | Focus. One problem, one editor, immediate feedback |
| Emotional register | Diagnostic | Slightly anxious — they're being marked |

The instructor view should be **information-dense and scannable**. The trainee
view should be **calm and encouraging** — a trainee looking at a wall of red is
a trainee who stops submitting.

**Name:** *Rounds*, after teaching rounds — where a senior clinician walks
trainees through real cases and questions them on the spot. Deliberately not
tied to any one subject; today it teaches Python, tomorrow it might not.

---

## 2. Voice and copy rules

These are settled decisions. Please keep them.

1. **Never name another platform.** No HackerRank, LeetCode, Codeforces. Describe
   formats on their own terms: "standard input", "automated graders",
   "exact-match output". Naming a competitor in your own product reads as a clone
   and points users elsewhere. (This was violated once and cleaned up — the term
   had reached a caption, a URL slug, a challenge title, and an admin placeholder.)
2. **The product word is "batch", never "cohort".** They mean the same thing and
   the interface used both, which is pure tax on the reader — a real user had to
   ask what "cohort" meant. "Batch" is the term already in the nav, the URLs and
   the database, and it is the word the instructor uses out loud. "Cohort" is
   fine in code comments and in this document, where it is explaining the
   concept to a developer rather than labelling a button.
3. **Sentence case everywhere.** Headings, buttons, labels. No Title Case.
4. **Explain the why, briefly, under the thing.** Most cards carry one muted line
   of context — e.g. under the hardest-challenges chart: *"A challenge near the
   bottom usually means the lesson before it needs another pass, not that the
   trainees need one."* This is a teaching product; the interface teaches too.
5. **Disclose the measurement, never the readout.** Trainees are told on the
   challenge page that how they work is recorded. They are never shown their own
   paste percentage, keystroke count or flags — someone who reads "80% pasted"
   retypes the same code by hand and resubmits, and the evidence is gone before
   anyone reviews it. Telling people they are measured is honest; handing them
   the scoreboard is teaching them the workaround.
6. **Never accuse.** The authorship panel reports observations
   ("100% of the code arrived by paste"), never verdicts ("AI-generated"). AI
   authorship cannot be reliably detected, so the UI must never imply it can.
7. **Failure is information, not judgement.** "Wrong answer" not "You failed".
   Failed attempts are shown as part of the learning record.

---

## 3. Design tokens (current, exact)

Defined once at the top of `app/static/style.css` as CSS custom properties.
Dark mode is a **selected** palette, not an inversion.

### Surfaces and ink

| Role | Light | Dark |
|---|---|---|
| Page background | `#f4f5f7` | `#0e1116` |
| Card surface | `#ffffff` | `#1b1f26` |
| Raised / hover | `#f1f3f6` | `#232830` |
| Sunken / chip | `#e8ebf0` | `#2c323c` |
| Border | `#dde1e8` | `#2e3541` |
| Border strong (inputs) | `#c8cfd9` | `#3d4553` |
| Text primary | `#10131a` | `#eaecef` |
| Text secondary | `#4b5563` | `#b3bac5` |
| Text muted | `#79818f` | `#8b94a1` |

### Accent and status

| Role | Light | Dark |
|---|---|---|
| Accent | `#2a78d6` | `#6aa9e9` |
| Accent hover | `#1f63b8` | `#86bbf0` |
| Accent wash | `#e9f1fc` | `#16283d` |
| Accent ink (on wash) | `#1a5299` | `#9ecbf5` |
| Pass text | `#0a7d29` | `#5ec98a` |
| Pass wash | `#e4f5e9` | `#14301f` |
| Warn text | `#8a5a00` | `#e0b062` |
| Warn wash | `#fdf3e0` | `#302512` |
| Fail text | `#c02626` | `#f08b8b` |
| Fail wash | `#fdeaea` | `#331a1a` |

### Type

- One family throughout: `system-ui, -apple-system, "Segoe UI", Roboto, sans-serif`
- Mono: `ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace`
- Body 15px / 1.6
- `h1` 25px, weight 660, letter-spacing −0.022em
- `h2` **13px uppercase, letter-spacing 0.07em, muted** — used as a section rule,
  not a heading. Visually subordinate to card titles.
- `h3` (card title) 15px, weight 620
- Stat value 28px, weight 680, letter-spacing −0.03em
- `font-variant-numeric: tabular-nums` on every column of numbers

### Shape and depth

- Radius: 12px cards, 8px inputs/buttons/small, 999px pills
- Shadow (resting): `0 1px 2px rgba(16,19,26,.05), 0 2px 8px rgba(16,19,26,.04)`
- Content max width 1240px; page padding 22px
- Card padding 18px/20px; grid gaps 14–20px

---

## 4. Chart system

All charts are **server-rendered inline SVG or plain HTML** — no charting
library, no CDN, no build step. This is a hard constraint: it keeps deployment
to one `git clone`, allows a strict CSP, and puts charts in the first paint.

### The colour palette is validated, not chosen

Colours are assigned by the **job** they do, and the palette was run through a
CVD/contrast validator against this app's own surfaces. Do not substitute
colours by eye.

- **Status** (reserved — never reused as a series colour):
  good `#0ca30c`, warning `#fab219`, critical `#d03b3b`.
  Always paired with a text label; warning is deliberately sub-3:1 on white and
  the label is the mitigation.
- **Categorical** (identity), fixed order, capped at three because slots 1–3 are
  the largest set that clears every gate in both modes on the all-pairs list:
  light `#2a78d6 · #eb6834 · #1baf7a` / dark `#3987e5 · #d95926 · #199e70`
- **Ordinal blue ramp** (score heat, five steps):
  light `#eceff4 · #b7d3f6 · #86b6ef · #3987e5 · #1c5cab`
  dark `#262c35 · #184f95 · #256abf · #3987e5 · #86b6ef`
  Light starts no lighter than step 250 and dark stops at step 600 — a discrete
  cell must stay legible, unlike a continuous ramp which may fade to nothing.

### The chart primitives

| Primitive | Job | Used on |
|---|---|---|
| `donut` | one headline proportion | cohort progress, personal progress |
| `hbars` | ranked magnitude across named things | hardest challenges, where to focus |
| `columns` | distribution over an ordered axis | (currently unused — see note) |
| `tier_ring` + `tier_scale` | one interpretable verdict | cohort performance |
| `area` | change over time | submissions per day |
| `status_bar` | composition of one whole | accepted / partial / failed mix |
| `legend` | required companion for anything multi-category | all of the above |

### Rules that were learned the hard way

- **Never put text inside a `preserveAspectRatio="none"` SVG.** It scales x and y
  independently and smears glyphs into an unreadable condensed face. The first
  version of the column and area charts did this. Columns are now HTML boxes; the
  area keeps a stretched SVG (a polyline has no glyphs) with labels in HTML
  underneath. Circles suffer the same fate — they render as ellipses, so point
  markers were dropped.
- **Long labels truncate** with the full text in the tooltip, rather than
  overrunning the gutter and printing on top of the bars.
- **A scored-zero cell needs a ring.** In the heatmap, "attempted and got 0" and
  "never opened it" both sit at the bottom of the ramp. Colour can't separate
  them; a border does. That distinction is the one an instructor cares about most.

### Motivation belongs on the landing page

The tier, trophies and leaderboard were first built on `/profile` — and a real
user reported the trainee side had "nothing animated, no trophies, nothing to
chase." They were right, because `/dashboard` is where a trainee lands and
often the only page they open. Motivation behind a tab is motivation nobody
sees. The hero band now leads the landing page and `/profile` is the deep view.

**The headline is whichever goal is still open**, not one canned line. Below
Gold it is "Solve 2 more challenges to reach Gold"; on Gold but mid-table it
becomes "4 points behind Zara Sheikh", because the top tier otherwise reads as
"nothing left to do" to someone sitting fifth of twelve. Three trainees in
three situations produce three different headlines.

### Motion must never hide information

Entrance animations use `fill-mode: both`, which holds an element at its FROM
state for the whole delay. A 60ms stagger after a 250ms lead meant trophy
chips and leaderboard rows sat at `opacity: 0` for over half a second — real
information, invisible, and rendered as empty cards in any slow frame.

Two rules from that:

- **No entrance fade reaches opacity 0.** They start at `.25`, so a row
  mid-animation is still legible.
- **No stagger step over ~35ms and no lead over ~60ms**, so nothing is ever
  held back longer than about a quarter second.

Decorative emphasis on a figure that is also written out (the tier ring sweep)
may take longer. Content may not.

### The challenge page is a workbench, not a document

Every other page in Rounds is a document: centred in `.wrap`, max-width, the
whole page scrolls. The challenge page is the exception and overrides the frame
(`{% block main_class %}workbench{% endblock %}`, footer suppressed).

It was a document first, and that was simply the wrong shape for the job — the
editor sat in normal page flow at a fixed 340px and **scrolled off the screen
while you were typing in it**.

The layout now:

- **Full viewport height**, two panes scrolling independently. The page itself
  never scrolls.
- **Run and Submit in a fixed action bar**, so they stay put however far the
  statement or the code moves. The Submit button sits outside the form and
  reaches it with `form="solution-form"`.
- **The editor is the flexible child** — it takes whatever the head, notices and
  footer leave. On a 720px viewport that is ~430px against 360px before.
- **The results panel is content-sized** (`flex: 0 1 auto; max-height: 46%`), so
  it is ~110px when empty and grows to a cap then scrolls when there are
  results. A fixed share would spend a third of the column on an empty box.
- **Notices inside the editor column are full-bleed strips**, not floating
  cards — a rounded box there breaks the panel edge and pushes the editor down.
- **Tabs on the left** (Description / Submissions) rather than stacking, which
  keeps the statement at the top where it is read.
- **Both axes are draggable.** A divider between the panes and another between
  the editor and results, each one focusable, arrow-key operable (shift for a
  bigger step), double-click to reset, and remembered in `localStorage` so a
  trainee who prefers a wide editor gets it on every challenge.
- Under 900px it collapses back to a document and the dividers are hidden,
  because a split pane on a phone is two unusable columns.

**Every pane folds away, and its divider is the way back.** Each of the three
panes — problem, editor, results — carries two buttons in its own header: a
chevron that collapses it in the direction it travels, and an expand toggle
that maximizes it. Collapsing hides the pane entirely and leaves only its
divider, which stops being a resize handle (there is nothing left to resize)
and becomes the button that reopens it: wider, edged in `--border-strong`, a
chevron in place of the grip pointing the way the pane will open, and
`role="separator"` swapped for `role="button"` so a screen reader is told the
truth about what it now does.

**Maximizing is not a third mode — it IS collapsing the others.** The layout is
two values, one per axis, each naming at most one folded-away pane; everything
else is derived from them. So "maximize the editor" and "collapse the problem
and the results" land in exactly the same state, there is no way to get the
three panes into a configuration that contradicts itself, and a maximized pane
always has its own restore button in its own header — on top of the two
dividers. Both are remembered per browser, and double-clicking a divider
clears both the size and the fold on that axis, so there is always a way out
that is not pixel-hunting.

### Motion

Two curves and three durations, in `:root`, so the whole app moves the same way.

- `--ease-out: cubic-bezier(.22, 1, .36, 1)` — for something arriving in place:
  a bar filling, a trophy landing. It front-loads hard and settles long.
- `--ease-move: cubic-bezier(.4, 0, .2, 1)` — for something that TRAVELS: a
  pane folding, a notice growing in. `--ease-out` was tried here first and read
  as a snap with a slow tail, because roughly 80% of the distance goes by in
  the first third of the time. An even speed is what makes a movement
  followable rather than merely brief.
- `--ease-bounce: cubic-bezier(.34, 1.42, .64, 1)` — overshoots by about 11%
  and settles back. For something taking up space it is entitled to; never for
  a fade or a colour, where there is nothing past the target to travel into.
- `--dur-fold: 420ms`, `--dur-strip: 360ms`, `--dur-quick: 180ms`.

**A fold is a slide, not a squeeze.** Closing the grid track on its own reads
as the pane being crushed against its own edge with the text guillotined in
place. The pane also travels 40px in the direction it is leaving, so what you
see is a panel moving off while the space closes behind it. The containers
carry `overflow: hidden` for this: a pane sliding out has to vanish at the
edge of the grid rather than paint over its neighbour.

**The bounce lands on whatever is arriving.** Closing, the leaving pane's
track cannot go below zero, so the overshoot shows up on the pane that GAINS
the room — the editor takes about 36px more than its share and settles back.
Opening, the returning pane slides past home and comes back. That is what
makes it read as weight rather than as a wobble.

**A transition object is not an animation.** `grid-template-columns` only
interpolates when the two track lists are type-compatible track by track. The
resting list had `minmax(240px, var(--wb-split, 1fr))` and the folded one had
`0`, which are not, so the browser fell back to DISCRETE interpolation: the
track jumped from full width to zero the instant eased progress crossed 0.5 —
about 18% of the way in under a bouncing curve — while `getAnimations()` went
on reporting the full duration and the right easing. Three rounds of "make it
slower" were spent on a fold that had never animated at all; only the opacity
had. So the fold is now FLIP'd: read the used track sizes, apply the target
classes, read them again, pin the from-value, commit it, release to the
to-value. px to px always interpolates, and measuring rather than computing
means `auto` tracks and a remembered `--wb-split` need no special case. The
divider's track stays `auto`, since pinning it would freeze it mid-transition
while the element widens into the restore rail. **Verify motion by sampling
the values, not by inspecting the transition.**

**Two `transition` declarations on one element do not merge** — the later one
replaces the earlier. `.wb-right` is both a child that fades away and a
container that folds its own rows, and the fade rule matched it at equal
specificity from further down the file, silently killing the vertical fold.
It now has one combined declaration at a specificity that wins.

**Nothing appears; things arrive.** A notice that materialises is a flinch. The
strips grow into place — height, opacity, padding and the rule underneath all
travel, or the strip leaves a 20px ghost of itself at zero height. The height
is measured from the real content in JS rather than capped in CSS, because a
`max-height` big enough for the longest message makes every shorter one finish
early and land with a snap.

**Every transition has a timeout behind it.** An interrupted transition, a
backgrounded tab, or a property a browser declines to interpolate must not
leave a pane half-folded or a notice stuck open. The guards read the duration
tokens rather than hardcoding a number — they were hardcoded at 400ms against a
240ms fold, so every subsequent slowdown would have put the guard inside the
animation and cut the fold off just before it landed.

**Under `prefers-reduced-motion` the end state simply happens** — the CSS drops
the transitions and the JS skips its own sequencing, so nothing is left
mid-fold. Every state here is reachable and readable without the motion; none
of it carries information of its own.

### Folding in the gutter

A chevron sits beside every line that opens an indented block, **visible at
rest**, one step brighter than the line numbers so it reads as something to
press rather than as more gutter. It was hover-revealed first, copying what
desktop editors do, and that was wrong twice over: editors get away with it
because their users already know folding exists, and the same note had already
been made about the pane dividers. Nobody discovers a control they cannot see.
The slot is reserved on every row whether or not it has an arrow, so numbers
never shift sideways. A shut fold turns its chevron and colours it `--accent`:
the line numbers jump across a fold, and that is what says why. Numbers stay
the ones the code actually has, so `4, 6` reads as "line 5 is in there".

Foldability is pure indentation, not Python — a line heads a block when the
next non-blank line is indented deeper. A commented-out `#for ...:` whose body
is also commented therefore folds, which is right for a gutter: it goes by the
shape on screen, which is what the reader sees. Blank lines head nothing; left
to the indent rule their indent reads as zero and every empty line offers to
fold the rest of the block it sits in.

**Folding makes the textarea a view, and that is a claim on the submission
path.** The visible layer is a `<pre>` sitting exactly on top of the textarea,
so a line hidden in one and not the other would put the caret on a different
line from the code underneath it — folding has to change the textarea's own
text, which leaves `fullText` as the only complete copy. Two rails, not good
intentions:

- **Nothing is edited while folded.** Every edit path calls `ensureWhole()`
  first, which restores the full text and carries the caret to the character
  it was on, so the keystroke lands in the right place in whole code. `Tab`
  and `Enter` need this explicitly: they edit through `setRangeText()`, which
  fires no `beforeinput`.
- **Nothing is read while folded.** Submit unfolds synchronously — listeners
  run before the form serialises — and Run asks for `fullValue()` instead, so
  checking the samples does not pop a fold open.

Between them the grader cannot be handed a folded document, whatever the
trainee left collapsed on screen.

**Keyboard: `Ctrl/Cmd+Alt+[`** folds, **`]`** unfolds, **`0`** folds
everything, **`J`** unfolds everything — the combination named in each
chevron's tooltip, written with the platform's own glyphs. Matched on
`event.code`, not `event.key`, because holding Alt on a Mac turns `[` into a
typographic quote and `key` would never see the bracket. Not the `Ctrl+Shift+[`
some editors use: on macOS Chrome that is "previous tab" at the browser level
and `preventDefault()` cannot take it back.

Fold and unfold work from wherever the caret is, folding the block it sits
inside rather than only the line it is on, so pressing fold repeatedly walks
outward through the enclosing blocks. That only works if the caret survives a
fold, and rewriting the textarea's value resets it — so each fold maps the
caret through by hand, leaving a caret inside a newly hidden block at the end
of the header line that swallowed it. The fold buttons themselves stay out of
the tab order: a gutter of seventeen buttons between the code and Submit would
make the form unusable by keyboard, which is what the shortcuts are for.

**A divider has to be visible before you touch it.** The first version was a
1px line whose grip only appeared on hover, so nobody discovered it was
draggable — you cannot hover something you do not know is there. It is now an
11px gutter painted in `--bg` between two `--surface` panes, which reads as a
seam at rest, carrying three `--text-dim` dots at its centre. Hover, focus and
drag turn the dots `--accent`. The gutter also replaces the pane border it sits
on: keeping both drew two seams a hair apart.

**Place grid panes by hand once any of them can be hidden.** A `display:none`
child drops out of grid auto-placement entirely, so hiding the problem pane
shunted the divider into track 1 and the editor column into track 2 — which is
the `auto` divider track, so the editor came out 360px wide instead of filling
the window. Explicit `grid-column` / `grid-row` on every pane makes a hidden
one leave a hole instead of moving its siblings. Scoped to the desktop media
query: below 900px the layout is a single auto-flowed column and fixed track
numbers would scatter it.

**Clamp resize values in JS, not only in CSS.** The grid's `minmax()` floors
handle a value that is merely small, but a drag past the edge produces a
negative one and `minmax(240px, -800px)` is invalid — the browser drops the
track and both panes snap to full width. And a floor has to budget for the
pane's chrome: a 150px floor on the editor row left 82px of actual code area
once the 38px header and 30px footer were counted.

This is the standard shape for a browser code tool — HackerRank, Codility,
Replit and CodePen all use a version of it. It is a functional convention, not
any one product's identity; the tokens, colours and copy stay ours.

### Pasting is blocked, and the attempt is recorded

Pasting into the editor is off by default on every challenge
(`Challenge.allow_paste`, opt-in per challenge for the rare one where pasting
is the point).

The block is the easy part and the weak part — devtools can set the textarea's
value directly, so it stops the casual paste, not the determined one. What makes
it worth doing is that **the attempt is still recorded**: a blocked paste of 540
characters, followed by a submission of ~540 hand-typed characters, is a
stronger finding than the original paste would have been. Pasting can be
innocent (your own draft, your own editor); being stopped and then typing the
same thing out is the same code arriving the long way.

Only **size and count** are kept, never the clipboard contents. Someone will
eventually paste a password into a code box by accident and that must not land
in the database.

The trainee IS told the rule up front — a paste that silently does nothing reads
as a broken text box. Telling someone a rule is not the same as showing them
their score against it.

### Proctoring: flag, never punish

The editor tracks focus loss — tab switches, alt-tab, minimising. Two things
about it are load-bearing:

**It only knows they LEFT, never where they went.** A second monitor or a phone
beside the laptop triggers nothing at all. So it catches the careless, not the
determined, and auto-disqualification on it would mostly punish the honest: a
notification stealing focus, or a trainee alt-tabbing to read the lesson file,
which is exactly what the course wants them doing.

That is also the industry position. HackerRank ships tab proctoring **disabled
by default**; Codility logs each focus change with a timestamp and reports it to
a human. Neither auto-disqualifies, and both say plainly that occasional
switches are normal and only a pattern means anything.

So Rounds has two modes:

- **Normal (default).** Focus loss is logged silently and shown only to the
  instructor. No warning to the trainee — telling someone "you left the window"
  teaches them to use a second screen, the same way showing them a paste
  percentage teaches them to retype.
- **Assessment (per-challenge, opt-in).** Declared to the trainee up front, a
  visible running count while they work, and exceeding the limit marks the
  submission for review. It never blocks them, never auto-submits and never
  discards work — a false positive must cost nobody their answer.

### Competition without shaming

The leaderboard is visible to every trainee in the batch. In a group of twelve
that motivates the top half and can flatten the bottom half — and this product's
own copy says failure is information, not judgement. Three rules keep both:

1. **The chase is the point, the table is context.** Each viewer's eye lands on
   ONE named person immediately above them and the exact gap ("10 points behind
   Iqra Nawaz — the next place up"). That is an achievable target; a ranking of
   twelve is not.
2. **Nothing marks the bottom.** No last-place styling, no wooden spoon, no red.
   Only two rows are highlighted: the viewer's own, and the one they're chasing.
   The person in twelfth is styled identically to the person in first.
3. **Ties share a rank**, so people on the same score are level rather than
   arbitrarily ordered against each other.

Trophies follow the same logic: **none of them reward speed.** Rewarding
"solved it fastest" in a course whose argument is that the fourth attempt
teaches more than the first would undercut the teaching. They are earned by
finishing, by trying everything, or by coming back after failing.

An instructor viewing someone's record sees exactly the figures that person
sees on their own profile — a different number on each side would be indefensible.

### A verdict beats a distribution

The batch overview used to carry two distribution charts — score spread and
attempts-to-solve. Both were accurate and neither was readable: "14" and "60"
of what, and why should a teacher about to run a session care? They were
replaced by **Cohort performance**, a Bronze/Silver/Gold tier over a 0-100
score.

The rule that keeps it honest: **a grade must be interrogable.** The score is
the plain unweighted mean of three named figures, all shown beside it with
their own detail line; the tier cut-offs are printed on the page. Anyone can
check the arithmetic and disagree with the thresholds. A composite nobody can
take apart is a number nobody should trust.

Two traps found while building it:

- **Don't grade on a recent window.** Participation was first measured over the
  last 7 days, which meant a cohort that finished last month scored zero
  forever and showed as Bronze — grading a successful batch as its worst tier.
  It now measures whether each trainee has attempted anything at all. "Has
  someone gone quiet recently" is a different question, and the attention strip
  already answers it.
- **Don't punish the absence of failure.** Recovery (did people come back after
  a failed first attempt?) is dropped from the average when nobody has failed
  yet, rather than counted as zero.

`columns()` is kept, labelled and working, but nothing currently uses it.

### Every chart states what it counts

A bar chart without units is a picture of some numbers. "14" and "60" mean
nothing until the reader is told they are trainee–challenge pairs; "0 / 1-49 /
100" means nothing until they are told it is a score. So `columns()` takes
`y_label` and `x_label`, and every chart carries a caption naming the unit and
the population it was drawn from.

Two related rules learned from getting this wrong:

- **An empty bucket gets no bar.** Flooring every bar at a minimum height so it
  stays visible turns a zero into a thin coloured sliver, which reads as a small
  amount of something rather than none of it. Zero is a muted numeral over an
  empty slot.
- **Don't let colour editorialise.** "Attempts before solving" originally shaded
  1–2 tries green and 5+ red, which says more attempts are worse — the opposite
  of what this course believes. The axis is already ordered, so colour added
  nothing but judgement. One hue.

### Accessibility non-negotiables

- Legend present whenever two or more categories are encoded
- Every value direct-labelled — colour is never the only channel
- Status pills carry a glyph (`✓ ✕ △`) plus text, not colour alone
- `role="img"` and a title/aria-label on every chart
- A table of the same data sits beside or below every chart
- Both themes designed and checked, not auto-flipped

---

## 5. Component inventory

Class names are stable; a redesign can restyle them without touching templates.

**Shell** — `.topbar` (sticky, 60px), `.brand` + `.brand-mark` (24px gradient
square), `nav a` / `nav a.on` (active pill), `.user-chip`, `.avatar` (initials),
`.wrap`, `.foot`

**Surfaces** — `.card`, `.card-tight`, `.card-flush`, `.card-head` (title +
right-aligned hint), `.stats` / `.stat`, `.empty` (dashed placeholder)

**Layout** — `.split` (1:1), `.split-wide` (1.35:1), `.grid-2`, `.grid-3`,
`.page-head`. All collapse to one column at 980px.

**Data** — `table` / `thead` (uppercase muted on tinted row), `.grid-table` with
`.rot` rotated column headers, `.cell` + `.h0`–`.h5` heat classes, `.bar`
(inline progress, `.warn` / `.crit` variants), `.list-row`

**Status** — `.pill` with `-pass` / `-fail` / `-warn` / `-muted` / `-admin` /
`-easy` / `-medium` / `-hard`

**Forms** — `label` + `.hint`, inputs, `button`, `.btn-ghost`, `.btn-sm`,
`.linkish`, `.row`

**Feedback** — `.notice` with `-info` / `-pass` / `-warn` / `-fail`
(3px left border)

**Editor** — `.editor-shell` / `.ed-gutter` / `.ed-highlight` / `.ed-input`.
A transparent textarea sits exactly on top of a syntax-highlighted `<pre>`.
**The two layers must agree on font, size, line-height, padding and white-space
or the caret drifts off the text** — currently verified at zero pixel offset.
Token classes `.t-kw .t-str .t-com .t-num .t-bi .t-def .t-dec`.

**Domain-specific** — `.signal-grid` / `.signal` (authorship metrics, `.hot`
variant), `.comment` (`.from-instructor` variant, `.replies` nesting)

---

## 6. Page inventory

### Trainee
| Page | Contains |
|---|---|
| `/dashboard` | **the motivation lives here** — tier ring, the person one place ahead, next-tier goal, trophy strip, mini leaderboard, then progress and the challenge table |
| `/challenge/{slug}` | two columns — statement + samples left, editor + submit + history right |
| `/submission/{id}` | verdict, per-test results with input/expected/actual diff, submitted code, "how you worked" signals, discussion thread |
| `/profile` | **their own standing** — tier ring, trophies, the person they're chasing, and the batch leaderboard |
| `/my-progress` | per-batch donut + status bar + table, across every batch they've been in |
| `/topics` | what has been covered |

### Instructor
| Page | Contains |
|---|---|
| `/admin` | four stat tiles, one card per cohort with progress + attempt mix |
| `/admin/batch/{slug}` | **the main screen** — attention strip, persistent roster rail, and one swappable pane: cohort overview (default), results grid, a trainee's record, or manage. State in `?trainee=` / `?view=` |
| `/admin/trainee/{id}` | one person's full history across every cohort |
| `/admin/content` | topics and challenges |
| `/admin/challenge/{id}/tests` | test cases + verify-answer-key |

### Shared
`/login` (plus a dev-mode account picker), `/change-password`, error pages

---

## 7. Where the design most needs help

Honest list of what feels weakest:

1. ~~`/admin/batch/{slug}` is very long.~~ **Fixed.** Rebuilt as a two-pane
   cockpit: a persistent roster rail on the left, one swappable pane on the
   right (cohort overview / results grid / one trainee / manage), with an
   attention strip above it. Pane state lives in the query string, so every
   view is linkable and the back button behaves.
2. ~~No empty-state design.~~ **Fixed.** A batch missing people or work shows a
   two-step setup guide instead of the dashboard; a batch that is set up but has
   no submissions shows a waiting state instead of zeroed charts. The attention
   strip also stays silent until there is something real to say — it previously
   told a brand-new cohort to "re-teach" a lesson nobody had attempted.
3. **The results heatmap still doesn't scale past ~12 challenges.** It now has
   its own pane, which confines the horizontal scroll instead of pushing the
   whole page sideways — but at 24 challenges the name column needs pinning.
4. **The trainee challenge page is cramped on laptops.** Statement and editor
   side by side at 1280px leaves the editor narrow.
5. **No mobile design at all.** Layouts collapse at 980px but nothing was
   designed for a phone. Trainees may well want to read a problem on one.
6. **`h2` as a small uppercase rule** is doing a lot of work and may be too quiet.
7. **No motion anywhere.** No transitions on state change, no loading state for
   the 1–3 second grading wait beyond a disabled button.
8. **No brand identity** beyond a gradient square with an "R". No logo, no
   distinctive typographic voice.

---

## 8. Hard constraints on any redesign

- **Server-rendered Jinja templates + one CSS file.** No React, no Tailwind build,
  no npm. A redesign should arrive as CSS and template changes.
- **No external requests.** No web fonts from a CDN, no icon library over the
  network, no charting library. Everything self-hosted or inline. System fonts
  and inline SVG icons are fine.
- **Both themes required.** Dark follows the OS setting.
- **Charts stay server-rendered.** They must appear in the first paint.
- Accessibility rules in §4 are non-negotiable.
