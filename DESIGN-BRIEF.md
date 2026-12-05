# Design brief: Agentic Hotel Search web UI

The source of truth for the web UI. Every build step reads it; nothing here changes without asking.

## Purpose

| Question | Answer |
|---|---|
| What is it? | A **web app UI**: a single-purpose search tool |
| Main goal for a visitor | **Search:** type a stay request in plain language, answer a question if asked, read the hotels and why each fits |
| Audience | **Recruiters and engineers** (interview demo): polished, and it shows the agent's work (understood filters, honest reasons) |
| Languages | **English only** (the agent itself still understands requests typed in French) |

## Look

- **Theme:** follows the system setting (`prefers-color-scheme`), light and dark.
- **Feel:** calm and minimal. Quiet space, one accent colour; the hotels and their reasons are the focus.
- **Palette: Harbour teal**

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#F7F6F2` | `#0E1420` | Page background |
| `--surface` | `#FFFFFF` | `#161E2D` | Cards, input |
| `--text` | `#14213D` | `#E8ECF2` | Main text |
| `--muted` | `#5B6475` | `#9AA4B2` | Secondary text, labels |
| `--border` | `#E4E2DC` | `#253046` | Hairlines, card borders |
| `--accent` | `#0F766E` | `#2DD4BF` | Buttons, focus ring, links |
| `--accent-text` | `#0B5A54` | `#5EEAD4` | Accent used **as text** (contrast-safe) |
| `--on-accent` | `#FFFFFF` | `#0E1420` | Text on accent buttons |

- **Typography:** Inter Tight 600 (display) · Inter 400/500 (body) · IBM Plex Mono 400 (understood filters, small data labels). Google Fonts.
- **Density:** balanced. Five hotel cards fit on a laptop screen with a little scrolling.

## Layout and motion

- **Width:** a single centered column, **max 760px**, with a 16px side gutter on phones.
- **Navigation:** a minimal top bar: a teal tile mark and the project name on the left; on the right, a **data source switch** (Live: LiteAPI / Test data: local Montreal).
- **Motion:** subtle. Results fade in one by one; a calm progress indicator shows the agent's steps during the 6–12 s search; small hovers. `prefers-reduced-motion` turns all of it off.
- **Breakpoints to verify:** 360, 390, 820, 1024, 1180, 1366, 1440, 1920px.

## Page structure and states

1. **Top bar** (described above).
2. **Hero band (search):** a full-width soft-teal band (gradient into the page; content stays in the 760px column) with a tagline pill, the two-line heading (second line in the accent), the lead line, one multi-line input with an example placeholder, a Search button, and example requests. Enter submits; Shift+Enter adds a new line.
3. **States below the input:**
   - **Searching:** progress steps such as "Understanding your request", "Finding hotels", "Explaining the picks". Honest: no fake percentages.
   - **Question:** Claude's clarifying question shown as a prompt with its own answer field. Answering continues the same search.
   - **Results:**
     - an "Understood as" line, in mono, built from the data (city, area, dates, budget, amenities, preferences);
     - the unsupported-request note when there is one ("Can't filter on: EV charger. Check it with the hotel.");
     - up to 5 hotel cards in ranked order.
   - **No results:** the filters plus a hint ("Try a higher budget or fewer required amenities").
   - **Error:** one plain sentence (missing key, rate limit, unknown city, currency) and a retry.
4. **Hotel card:**
   - name, price per night + currency, rating (or "unrated"), distance from the requested area when known, amenities as small chips;
   - **the reason in its own visually distinct line, labelled as written by Claude**;
   - the real LiteAPI photo when available, no image otherwise.
   - Everything except the reason comes from the data.
5. **Footer:** the models and data used, and a link to the README's "How a request flows" (the pipeline and the eval numbers). The on-page "How it works" panel was removed at the user's request (2026-12-04).

## Build

- **Stack:** plain HTML, CSS and JS (no build step), served by a small **FastAPI** app in the same Python project.
- **Components:** hand-built.
- **Imagery:** real LiteAPI hotel photos when available; never stock or invented images.
- **References:** none; follow this brief only.

## Do not

- No invented facts, prices, ratings, reviews, photos or testimonials. Every shown value comes from the API response.
- No stock photos or decorative illustrations.
- No UI kit, no Node build step, no React.
- No expressive animation, no scroll-jacking, no fake progress percentages.
- No French UI strings (English only).
- No accent colour used for body text on light backgrounds; use `--accent-text`.
- The UI never decides anything the agent's code decides (ranking, filtering, grounding): it only displays results.
