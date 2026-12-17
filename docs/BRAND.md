# PolyWeather brand

PolyWeather trades Polymarket temperature markets using live airport
observations. The mark combines both halves of the name. Two rising
probability bars stand for a bracket ladder, and a thermometer stands in as the
tallest bar. The colours run from a cool market blue in the tile to warm amber
and red in the mercury.

## Files

All sources are hand-written SVGs in [`assets/brand/`](../assets/brand). They
use a `viewBox`, need no external fonts or links, and the wordmark is already
converted to outlines.

| File | Use |
| --- | --- |
| `mark.svg` | The app mark in full colour on its blue tile. Use it for avatars, the dashboard and docs. |
| `mark-mono.svg` | A one-colour mark with no tile, filled with `currentColor`. Use it inline, in print, as a watermark, or anywhere only one ink is available. |
| `logo.svg` | The horizontal logo (mark and wordmark) for light backgrounds. |
| `logo-dark.svg` | The horizontal logo for dark backgrounds. |
| `favicon.svg` | The mark tuned for 16–32 px: flat tile, thicker shapes, solid mercury. |
| `social-preview.svg` | Source for the GitHub social preview card, 1280×640. |
| `favicon-32.png` | 32×32 PNG favicon fallback. |
| `apple-touch-icon.png` | 180×180 full-bleed icon. iOS rounds the corners itself. |
| `mark-512.png` | 512×512 mark with a transparent background, for package registries and chat avatars. |
| `social-preview.png` | 1280×640 card. Upload it under GitHub → Settings → General → Social preview. |
| `render.sh` | Renders every PNG above from its SVG. |

The dashboard keeps its own copies of the icons, because the Docker build only
copies `web/admin`:

- `web/admin/public/favicon.svg`, a copy of `favicon.svg`
- `web/admin/src/assets/brand/mark.svg`, `favicon-32.png` and `apple-touch-icon.png`

If you change a source here, copy it to those paths too.

## Regenerating the PNGs

```bash
assets/brand/render.sh                       # finds chromium / google-chrome / Playwright's Chromium
CHROME=/path/to/chrome assets/brand/render.sh
```

The script screenshots each SVG with headless Chromium at its exact pixel size.
`favicon-32.png` and `mark-512.png` keep a transparent background. The
apple-touch icon uses a Poly Blue background, and the social card uses an Ink
background.

## Palette

| Name | Hex | Usage |
| --- | --- | --- |
| Poly Blue | `#2E6BFF` | Primary. Mark tile, the "Weather" half of the light wordmark, badges. |
| Deep Blue | `#1F55EE` | End stop of the tile gradient. Blue text and links on white (5.9:1). |
| Bright Blue | `#4A84FF` | Start stop of the tile gradient. Not for text. |
| Sky | `#6FA2FF` | Blue on dark backgrounds: the "Weather" half of the dark wordmark and the dashboard `--accent` (7.4:1 on Ink). |
| Amber | `#FFB020` | Warm accent. The top of the mercury, highlights. |
| Heat | `#FF4D3D` | The hot end of the mercury gradient. Never use it as a P&L or error colour in brand work. |
| Ink | `#0B1220` | Text on light backgrounds, dark backgrounds, the "Poly" half of the light wordmark. |
| Paper | `#F5F8FC` | Light backgrounds, the "Poly" half of the dark wordmark. |
| Slate | `#8B98A9` | Secondary text on dark backgrounds (6.4:1 on Ink). |

**Temperature gradient.** Cool runs to warm: Poly Blue `#2E6BFF`, then Amber
`#FFB020`, then Heat `#FF4D3D`. The gradient means "temperature" and nothing
else.

**Contrast.** Poly Blue on white is exactly 4.5:1, so it only just meets AA for
body text. Use Deep Blue for small blue text on light backgrounds and Sky on
dark ones.

**The dashboard.** It has a dark and a light theme; the default follows the
operating system. `--accent` is Sky on dark and Deep Blue on light. The P&L and
status colours (`--up` green, `--down` red, `--warn`, `--live`) are functional,
not part of the brand, so do not recolour them to match it.

## Typography

The wordmark is set in **Inter Display Bold**, 36 px on the 64 px logo grid,
with the font's own kerning. "Poly" is drawn in Ink or Paper and "Weather" in
Poly Blue or Sky. The glyphs are converted to outlines, so the logo looks the
same everywhere. Inter is © Rasmus Andersson and licensed under the SIL Open
Font License 1.1. The dashboard self-hosts Archivo, set semi-expanded, for
headings and large figures, IBM Plex Sans with tabular figures for text and
tables, and JetBrains Mono only for code and JSON (all OFL, licenses next to
the files in `web/admin/src/assets/fonts/`). Amber to Heat is the mercury of
the dashboard's bracket thermometer and running-max line; it is never a P&L
colour.

## Clear space and minimum size

- **Clear space.** Leave at least ¼ of the mark's height empty on every side of
  the mark or logo. On the 64-unit grid that is 16 units. Keep text, edges and
  other logos out of that space.
- **Minimum size.**
  - Mark: 16 px. Below 24 px, use `favicon.svg`.
  - Horizontal logo: 20 px tall (about 92 px wide). Below that, use the mark on
    its own.
  - Mono mark: 12 px.
- The gap between the tile and the wordmark is fixed at 18 units. Use the logo
  files as they are rather than rebuilding the lockup.

## Do

- Use `logo.svg` on light backgrounds and `logo-dark.svg` on dark ones. In
  Markdown, a `<picture>` element with `prefers-color-scheme` picks the right
  one, as the README does.
- Use `mark-mono.svg` with a single brand or neutral colour (`color: …`) when
  the full-colour tile would clash.
- Scale the files proportionally from their SVG sources.

## Don't

- Don't recolour the tile, swap the mercury gradient, or add effects such as
  shadows, outlines or glows.
- Don't stretch, rotate, or rearrange the bars and the thermometer.
- Don't set the wordmark in another typeface or retype it as live text in a
  different weight.
- Don't put the full-colour mark on a busy photo or on a blue close to Poly
  Blue. Use the mono mark instead.
- Don't pair the mark with Polymarket's logo, wordmark or colours in a way that
  suggests a partnership.

## Trademark and affiliation

PolyWeather is an independent open-source project. It is **not affiliated
with, endorsed by, or sponsored by Polymarket**. "Polymarket" is a trademark of
its owner and appears here only to describe the markets this software trades.
The PolyWeather mark and logo are original artwork. They do not reuse
Polymarket's logo, wordmark or other brand assets.

The code is MIT-licensed, and the files in `assets/brand/` are covered by the
same license. If you fork the project and change what it does, please use a
different name and logo so users don't confuse your fork with this project.
