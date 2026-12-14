# QuoteRunner design: a broker's desk file

**One line:** quiet, credible, every value sourced. The screen should feel like a
well-kept account file on a broker's desk: paper, ink, a pen mark where something
needs attention, and nothing that shouts.

## Keep
- **Type.** Inter Tight for text and headings (display sizes tracked `-0.035em`,
  weight 600); JetBrains Mono for every number, money amount, date, field label,
  status chip and source reference. Numbers are always mono, so columns line up.
- **Paper and ink.** `--paper #f4f1ea`, `--ink #16150f`, `--card #fbfaf6`,
  hairlines `--line #ddd8cc`. Dark mode keeps the same roles.
- **The split review layout.** Application on the left, the source it came from
  on the right; the source panel follows the value you are looking at.

## Add: our own mark and one signature accent
This stops it reading as the ramiyer.tech portfolio system (green accent, "QR"
pill).

- **Signature accent: Carbon `#2446a6`** (dark mode `#8fa8ff`), the blue-black of
  a broker's pen and of carbon-copy forms. It marks *the agent's and the broker's
  hand on the file*: source links, the live step in the run theatre, focus rings,
  the primary button, the memo's recommendation. Nothing else is blue.
  Background tint `--carbon-bg #e6eaf6`.
- **Status colours stay functional, never decorative:** green `#0f6b4f` only for
  "Quoted"/"Approved", amber `#9a5b00` for "Needs info" and recoveries, red
  `#a3261f` for declines and failed checks.
- **Product mark: "the docket".** A sheet with a dog-eared top-right corner, two
  ink rules, and a carbon tick on the second rule: a file that has been checked.
  18 px in the header next to the word *QuoteRunner* (Inter Tight 600, -0.02em),
  also the favicon. SVG, single path set, `currentColor` for the sheet, Carbon for
  the tick. No "QR" pill, no gradient.

## Layout rules
- One column of reading width (≤ 72ch) for prose; data in tables with mono
  numbers right-aligned.
- Cards are flat: `--card` fill, 1 px hairline, radius 10 px, no shadow.
- **Advice memo column** on review and compare: a narrow right column (320 px at
  ≥ 1100 px; below the application on smaller screens) headed *Broker memo*, with
  flags grouped *Coverage gaps · Quote checks · Loss history*, each a one-line
  title, a one-sentence why, and the fact it rests on in mono.
- **Phone (375 px):** single column, 16 px side padding, tap targets ≥ 44 px, no
  horizontal scroll anywhere; the owner page has no site nav and no footer, just
  the mark, the business name and the chat.
- **Navigation:** *Broker desk* · *How it's built* (Evals and Ops live under it).
  An *Under the hood* switch (off by default, remembered in `localStorage`)
  reveals model names, token costs, trace ids and eval links inline.
- **Demo ribbon:** one slim line above the header: "Demo · fictional businesses
  and carriers · nothing is bound". All other demo explanations live there or
  under the hood, not in the working UI.

## Motion: the run theatre
The run theatre shows every chosen carrier being worked at once, one column (lane)
per carrier, each with the latest portal screenshot on top and a step log below.

| Moment | Motion |
|---|---|
| New step in a lane | slides up 6 px and fades in, 160 ms, `cubic-bezier(.2,.7,.2,1)` |
| Lane is working | a 2 px Carbon bar sweeps under the lane header, 1.2 s loop; no spinners |
| New screenshot | crossfade 200 ms over the previous one; never a layout jump (fixed 4:3 frame) |
| Recovery ("503, retrying", "signed in again") | the step's left rule turns amber, background tint fades out over 600 ms |
| Field mapping decision | appears as a mono line `portal label → our field`, no animation beyond the step's |
| Lane finishes | sweep bar stops; status chip changes colour in 120 ms; premium counts in mono, no count-up |
| Whole run done | a single line at the top: "Done in 41 s · 4 quotes · 1 needs info"; nothing bounces |

`prefers-reduced-motion: reduce` removes all transforms and the sweep; changes are
instant. At most one moving thing per lane at a time.

## Voice
Broker to broker: plain, specific, short. Say what happened and what to do next.
Numbers and dates exact, in mono. No exclamation marks, no "AI", no "oops", no
exception class names. The software is "the agent"; the person is "you"; the
client is "the owner" or the business's name.

1. "Golden Kitchen is ready for your review. 3 values need a look."
2. "Valid until 01/13/2027, 11 days before the policy would start on 01/24/2027. Ask for a later expiry or a new quote."
3. "Premium $8,880 is 60% under the expiring $22,140, with 2 open claims. Check what was left out before you present it."
4. "Serves alcohol, and general liability usually excludes liquor liability. Quote it separately."
5. "Delivers through third-party apps, not its own drivers. Hired and non-owned auto still worth a question."
6. "Harborline needs one more fact: the year the building was built. Asked the owner."
7. "The portal returned an error (503). Tried again; it went through."
8. "Couldn't read Loss run.pdf. No facts were taken from it; upload it again or enter the claims by hand."
9. "Approved by you at 15:42. Nothing goes to a carrier before this."
10. "Recommend Granite: lowest premium with the requested limits, quote valid past inception, no new exclusions."
