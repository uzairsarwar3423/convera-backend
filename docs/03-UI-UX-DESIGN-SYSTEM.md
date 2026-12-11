# 03 — UI/UX Design System

**Product Name:** The Converted  
**Document Version:** 1.0.0  
**Status:** Draft for Review  
**Last Updated:** 2026-12-06  

---

## 1. Design Philosophy & Brand Direction

**The Converted** is designed to feel like a flagship precision utility—calm, monochrome, fast, and dependable. Drawing aesthetic discipline from **Linear** (crisp borders and typographic hierarchy), **Things 3** (effortless task flow), **Notion** (clean structured surfaces), **Raycast** (keyboard/command-like clarity), and **Apple system utilities** (native tactile feedback), the interface eliminates visual noise.

### Core Visual Rules
1. **Grayscale Dominance (95%+ of pixels):** Surfaces, borders, typography, category chips, and navigation rely strictly on neutral grayscale steps.
2. **One Purposeful Accent Color:** Used exclusively for primary conversion/confirmation CTAs and minimal live progress cues—never for decorative icons, card backgrounds, or banners.
3. **Hairline Structure Over Heavy Shadows:** Depth comes from subtle surface contrast (`#FFFFFF` vs `#F8F8F8` in Light; `#09090B` vs `#18181B` in Dark) and 1px hairline borders rather than drop-shadow clutter.
4. **Honest Feedback:** Every file state, stage transition, limitation, and error is communicated clearly without fake percentages or marketing fluff.

---

## 2. Color System

### 2.1 Grayscale Tokens

#### Light Theme
| Token | Hex | Usage |
| :--- | :--- | :--- |
| `bg.primary` | `#FFFFFF` | Primary screen canvas, bottom sheet background |
| `bg.secondary` | `#F8F8F8` | Grouped backgrounds, input wells, secondary surface |
| `bg.tertiary` | `#F1F1F1` | Pressed states, subtle pill chips, inactive segments |
| `border.subtle` | `#E4E4E7` | 1px card hairlines, dividers *(derived neutral zinc-200 step for crisp definition between `#F8F8F8` and `#FFFFFF`)* |
| `text.tertiary` | `#A1A1AA` | Placeholders, disabled labels, muted timestamps |
| `text.secondary` | `#52525B` | Subtitles, metadata captions *(ensures WCAG AA ≥ 4.5:1 on `#FFFFFF` and `#F8F8F8`)* |
| `text.strong` | `#27272A` | Secondary headings, icon strokes, active tab icons |
| `text.primary` | `#09090B` | Primary headings, body copy, high-contrast labels |

#### Dark Theme
| Token | Hex | Usage |
| :--- | :--- | :--- |
| `bg.primary` | `#09090B` | Primary screen canvas |
| `bg.secondary` | `#18181B` | Cards, elevated containers, tab bar, bottom sheets |
| `bg.tertiary` | `#27272A` | Pressed states, input fields, subtle pill chips |
| `border.subtle` | `#27272A` | 1px card hairlines, dividers |
| `text.tertiary` | `#71717A` | Disabled states |
| `text.secondary` | `#A1A1AA` | Subtitles, metadata captions, inactive tab labels |
| `text.primary` | `#FFFFFF` | Primary headings, body copy, active tab icons |

> **Accessibility Note on `#A1A1AA`:** On `#FFFFFF`, `#A1A1AA` has a contrast ratio of ~2.3:1, which is suitable only for decorative placeholders/disabled hints. All readable secondary copy in Light Mode uses `#52525B` (contrast ~7.5:1) or `#27272A` (~14.7:1). In Dark Mode, `#A1A1AA` on `#18181B` achieves ~6.8:1 (passes WCAG AA cleanly).

### 2.2 Selected Accent Color & Rationale

- **Selected Accent:** **Electric Cobalt**
  - **Light Mode:** `#2563EB` (Pressed: `#1D4ED8`, Text on Accent: `#FFFFFF`, Contrast: ~5.17:1)
  - **Dark Mode:** `#3B82F6` (Pressed: `#2563EB`, Text on Accent: `#FFFFFF`, Contrast: ~4.61:1 with `#FFFFFF` or use `#2563EB` for solid buttons where white text stays > 5.1:1!)
  - *Refinement:* Standardize solid Primary CTA fill at **`#2563EB`** in both Light and Dark themes (hover/pressed `#1D4ED8`) with **`#FFFFFF`** label text so WCAG AA contrast (> 5.1:1) is guaranteed across both themes! Use `#3B82F6` strictly for hairline focus rings or thin active progress indicators on `#09090B`.
- **Rationale:** Cool cobalt projects technical precision, trust, and productivity (aligned with Linear/Apple utility aesthetics) while maintaining sharp contrast against monochrome `#FFFFFF` and `#09090B` surfaces.
- **Strict Usage Rule:** Apply **only** to:
  1. Primary CTA buttons (`Get Started`, `Convert Now`, `Start Processing`, `Download File`).
  2. Active stage indicator dot / indeterminate progress bar during live conversion.
  3. Focused text input border ring (`1.5px`).
  - **Forbidden:** Do NOT tint tool category icons, card backgrounds, navigation bars, or badges with the accent color.

### 2.3 Semantic Status Tokens (Restrained)
Status indicators appear **only** inside small badges, validation messages, or result banners—never as large colored surfaces:
- **Success:** `#16A34A` (Light) / `#22C55E` (Dark) — small checkmark icon / status pill text.
- **Warning:** `#D97706` (Light) / `#F59E0B` (Dark) — file limitation or approaching expiration hint.
- **Error:** `#DC2626` (Light) / `#EF4444` (Dark) — validation error, failed job badge, destructive confirm.

---

## 3. Typography

### Font Families
- **iOS:** System SF Pro (`SF Pro Display` for headings ≥ 20pt, `SF Pro Text` for ≤ 18pt) or bundled **Inter** (`Inter-Regular`, `Inter-Medium`, `Inter-SemiBold`, `Inter-Bold`) for cross-platform parity.
- **Android:** Bundled **Inter** (via `expo-font` / `@expo-google-fonts/inter`) with **Plus Jakarta Sans** optional only for Welcome Display Hero (`32px`) if desired, or unified **Inter** across all weights for crisp tabular alignment.
- **Monospace (File sizes, timestamps, page counts):** `SF Mono` (iOS) / `JetBrains Mono` or `monospace` with `fontVariant: ['tabular-nums']`.

### Type Scale

| Style Token | Size | Line Height | Weight | Letter Spacing | Usage |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `display.hero` | 30px | 36px (1.20) | 700 (Bold) | -0.6px | Welcome Screen headline |
| `heading.xl` | 24px | 30px (1.25) | 600 (SemiBold) | -0.4px | Screen titles (`Home`, `Tools`, `History`, `Settings`) |
| `heading.lg` | 20px | 26px (1.30) | 600 (SemiBold) | -0.3px | Tool Detail header, Success title |
| `heading.md` | 16px | 22px (1.38) | 600 (SemiBold) | -0.2px | Section headers, Card titles |
| `body.md` | 15px | 22px (1.47) | 400 (Regular) | -0.1px | Descriptions, instructions, modal body |
| `body.sm` | 13px | 18px (1.38) | 400 / 500 | 0px | Card subtitles, file metadata, options |
| `label.md` | 15px | 20px (1.33) | 600 (SemiBold) | -0.1px | Primary/Secondary button labels |
| `caption` | 12px | 16px (1.33) | 500 (Medium) | +0.2px | Category tags, tab bar labels, timestamps |

---

## 4. Spacing, Radius & Elevation System

### 4.1 4px Base Spacing Scale
- `xs = 4px` (tight icon-to-text gaps)
- `sm = 8px` (stacked metadata, inline chips)
- `md = 12px` (inner compact padding, grid gutters)
- `lg = 16px` (standard screen horizontal margin, card padding)
- `xl = 24px` (section vertical separation)
- `2xl = 32px` (hero spacing, top/bottom breathing room)
- `3xl = 48px` (Welcome screen vertical rhythm)

### 4.2 Border Radius Tokens
- `radius.sm = 8px` (badges, small chips, inline tags)
- `radius.md = 12px` (buttons, input fields, list rows)
- `radius.lg = 16px` (tool cards, file dropzone, summary panels)
- `radius.xl = 24px` (bottom modal sheets)
- `radius.full = 9999px` (pills, status dots, circular icon buttons)

### 4.3 Elevation & Borders
- **Default Card:** `0` shadow in Dark Mode; `1px` solid `border.subtle` in both themes. Optional whisper-soft elevation on Light Mode floating modals only (`shadowOpacity: 0.04, shadowRadius: 8, offsetY: 2`).

---

## 5. Core Component Standards

### 5.1 Buttons
- **Primary Button (Accent):** Height `52px`, radius `12px`, fill `#2563EB`, text `#FFFFFF` (`label.md`), full-width inside Tool Detail & Welcome screens. Disabled state: `opacity: 0.45` (or grayscale `#A1A1AA` in Light / `#27272A` in Dark). Press feedback: subtle scale `0.985` + fill `#1D4ED8`.
- **Secondary Button:** Height `48px`, radius `12px`, fill `bg.secondary`, border `1px border.subtle`, text `text.primary`.
- **Ghost / Text Action:** Height `40px`, transparent fill, text `text.strong` / `text.primary`.
- **Destructive Action (Delete / Cancel Job):** Secondary button outline with `#DC2626` / `#EF4444` text (no loud red fills except inside confirmation modal).

### 5.2 Tool Cards
- **Standard Grid Card (2-column on Home/Tools):**
  - Background: `bg.secondary` (`#F8F8F8` Light / `#18181B` Dark), `1px` `border.subtle`, radius `16px`, padding `16px`.
  - Top row: `36×36px` rounded (`10px`) monochrome icon container (`bg.tertiary`) with `20px` crisp `1.5px`-stroke icon in `text.primary`.
  - Bottom block: Tool name (`heading.md` 15–16px SemiBold, 1 line) + concise format pair (`PDF → DOCX`, `caption` / `body.sm` in `text.secondary`).
- **Featured Horizontal Card (Home):** Wider format (`220px` width) with short 1-line benefit subtitle.

### 5.3 Icons
- **Library:** `lucide-react-native` exclusively (uniform `1.5px` stroke width, rounded caps/joins).
- **Sizes:** `16px` (inline metadata), `20px` (tool cards, inputs), `22px` (bottom tabs), `24px` (navigation header actions), `32px` (dropzone/empty state).

### 5.4 Input Fields & Option Controls
- **Text / Password Input:** Height `48px`, radius `12px`, `bg.secondary`, `1px` `border.subtle` (focus: `1.5px` `#2563EB`), inline eye-toggle for password visibility.
- **Segmented Control (e.g., Compression: `Low | Balanced | Maximum`):** Full-width track (`bg.tertiary`, radius `10px`, padding `3px`) with elevated `bg.primary` active segment (`1px` border).
- **Toggle Switch:** Native-feel pill switch (`44×26px`), monochrome active track (`#09090B` Light / `#FFFFFF` Dark with contrasting thumb) to preserve grayscale discipline.

### 5.5 Bottom Tab Navigation
- 4 tabs: **Home**, **Tools**, **History**, **Settings**.
- Height: `60px` + safe area bottom inset.
- Background: `bg.primary` / `bg.secondary` with `1px` top hairline `border.subtle`.
- Active tab: `text.primary` icon + label; Inactive tab: `text.tertiary` / `text.secondary`. No colored floating pills.

### 5.6 Bottom Sheets & Modals
- Native-feeling draggable sheet (`@gorhom/bottom-sheet` or Reanimated modal) with `36×4px` monochrome drag handle, `radius.xl` top corners, `24px` padding. Used for: confirmation prompts, file limit info, compression level explainer, and tool quick-actions.

---

## 6. Screen-by-Screen Specifications & Flows

### Screen 1: Welcome Screen
- **Layout:** Clean centered/upper-third editorial layout with ample whitespace (`48px+`).
- **Elements:**
  - Minimal geometric monochrome app mark (`48×48px`).
  - Headline: **"Everything You Need. One Place."** (`display.hero`)
  - Subcopy: *"Convert, manage, and organize your files effortlessly with powerful tools designed for speed and simplicity."* (`body.md`, `text.secondary`)
  - Minimal 3-row monochrome capability summary (e.g., *14 Document & PDF Tools · Real-Time Processing · Private & Temporary*).
  - Pinned bottom CTA: **`Get Started`** (Primary `#2563EB` button, `52px` height).
  - Subtle footnote: *"No account required. Files auto-delete after 24 hours."*

### Screen 2: Home Screen
- **Header:** Brand wordmark **"The Converted"** on left; compact theme quick-indicator or quick link on right.
- **Search Bar:** Monochrome pill/rounded input (`"Search 14 tools or recent files..."`) filtering tools dynamically.
- **Featured Tools:** Horizontal scroll strip (e.g., `PDF to Word`, `Merge PDF`, `Compress PDF`, `Image to PDF`).
- **Frequently Used:** Adaptive row of top 3–4 tools used on this device (appears once ≥ 1 conversion exists).
- **Categorized Tool Grid / Sections:** Collapsible or stacked 2-column grids for:
  1. Document Conversion (6)
  2. Image Conversion (2)
  3. Spreadsheet Conversion (2)
  4. PDF Management (4)
- **Recent Files:** Up to 3–5 latest jobs with compact status pill (`Completed`, `Failed`, `Processing`), filename, conversion pair, and quick `Share`/`Open` icon button.

### Screen 3: Tools Screen
- **Header:** Title **"Tools"** + inline category filter chips (`All (14)`, `Documents`, `Images`, `Spreadsheets`, `PDF Tools`).
- **Body:** Organized sections showing uniform 2-column tool cards for all 14 tools.

### Screen 4: History Screen
- **Header:** Title **"History"** + overflow/filter (`All`, `Completed`, `Failed`) and "Clear Expired" action.
- **Job Row Card:**
  - Leading monochrome file-type badge (`PDF`, `DOCX`, `XLSX`).
  - Original filename (`heading.md`, truncated cleanly middle/tail) + conversion label (`PDF → Word`) + relative date/time (`Today, 2:14 PM`) + output filename when complete.
  - Status pill (`Completed`, `Processing`, `Failed`, `Expired`).
  - Action row: `Download` (if not yet saved locally & not expired), `Share` (available when downloaded locally or fetched), `Retry` (if `Failed` and input unexpired), `Delete` (removes local entry & triggers server delete).

### Screen 5: Settings Screen
- **Appearance Section:** Segmented selector (`System`, `Light`, `Dark`).
- **Storage & Cache Section:** Displays local downloaded cache size (e.g., `18.4 MB`) + **`Clear Local Cache`** button with confirmation modal.
- **Privacy & Retention Section:** Informational row explaining 24-hour auto-deletion and anonymous device identity (`Device ID` copyable for support).
- **Legal & Support Section:** Privacy Policy, Terms of Service, Support (`support@theconverted.com` / web link), About (App Version, Build, `theconverted.com`).

### Screen 6: Tool Detail Screen (Uniform 8-Step Flow + Special Workflows)
Every tool shares one coherent vertical/stateful flow:
1. **Header & Intro:** Tool name, concise 1-sentence description, accepted extensions & size cap badge (`Max 10–40 MB`). Honest quality note banner (e.g., *"Complex multi-column PDFs may shift slightly during Word reconstruction"*).
2. **File Selection Zone:** Minimalist dashed `1.5px` dropzone (`Select File` / `Choose Photos`).
3. **Selected File Card(s):** Shows filename, extension pill, exact file size, and page/image count (when readable locally). Includes `Replace` or `Remove`.
4. **Conversion Options Panel (Tool-Specific):**
   - *PDF to Word / PDF to Excel:* OCR toggle (`Auto / Force OCR` for scanned PDFs).
   - *PDF to Image:* Format (`PNG` | `JPG`), Quality/DPI (`Standard 150 DPI` | `High 300 DPI`), Page range (`All` or `e.g. 1-5`).
   - *Image to PDF:* Page size (`Auto / Fit Image`, `A4`, `Letter`), Orientation (`Auto`, `Portrait`, `Landscape`), Margin (`None`, `Small`, `Medium`), Reorderable image list.
   - *Merge PDF:* Drag-and-drop vertical file list (`react-native-gesture-handler` + `Reanimated`) with drag handles, add-more button, and output filename field.
   - *Split PDF:* Mode selector (`Extract Page Range` e.g. `1-3, 5` vs `Split Every Page into Separate PDFs`).
   - *Compress PDF:* 3-tier segmented selector (`Low Compression — Best Quality`, `Balanced — Recommended`, `Maximum — Smallest Size`) with plain-language trade-off description.
   - *Protect PDF:* Password input + Confirm password input + real-time password match & strength check (`min 6 chars`, masked by default with toggle). Optional "Restrict printing/copying" toggle.
5. **Primary Action CTA:** Full-width `#2563EB` button (`Convert Now`, `Merge PDFs`, `Split PDF`, `Compress PDF`, `Protect PDF`).
6. **Processing State View:** Clean centered card showing:
   - Subtle animated monochrome-to-accent stepper/stage indicator.
   - Live stage label (`Uploading file...` → `Validating document...` → `Queued for processing...` → `Converting to DOCX...` → `Finalizing...` → `Uploading result...`).
   - **Rule:** Never display fake progress percentages. Only show real byte-upload `%` during step 1 (`Uploading: 64%`), followed by true stage names thereafter.
   - `Cancel` secondary link while in `Uploading` or `Queued`.
7. **Success / Result View:**
   - Subtle green checkmark badge + *"Ready"* headline.
   - Result metadata card: output filename, output file size (plus `% size reduction` badge for `Compress PDF`), and 24-hour expiration notice.
8. **Download / Share Actions:**
   - Primary `#2563EB` button: **`Download & Save`** (or **`Open File`** once downloaded).
   - Secondary button: **`Share File`** (native OS Share Sheet).
   - Tertiary link: **`Convert Another File`** (resets state cleanly).

---

## 7. Motion, States & Responsive Guidelines

### Animations & Micro-Interactions
- **Duration:** `150–250ms` cubic/spring transitions via `react-native-reanimated` (`withTiming` / `withSpring` with `damping: 20, stiffness: 220`). No bouncy or theatrical animations.
- **Haptics:** Light impact (`expo-haptics`) on primary CTA tap, drag-reorder snap, and completion success.
- **Respect Reduced Motion:** Disable continuous pulse/slide transitions when OS `Reduce Motion` is enabled.

### Standard UX States
- **Loading State:** Monochrome shimmer skeletons matching card geometry (`#F1F1F1` / `#27272A`), never generic spinners covering the whole screen.
- **Empty State:** Monochrome `32px` icon + 1-line title + 1-line helpful guidance (e.g., History empty state: *"No conversions yet — Converted files will appear here for quick download and sharing."* + `Browse Tools` button).
- **Error State:** Calm inline banner or card with clear cause, actionable recovery (`Retry`, `Choose Another File`), and zero raw stack traces.

### Responsive Considerations
- Support small phones (`360px` width) up to large Pro Max devices and tablets (`768px+` constrained max content width `640px` centered, or 3-column tool grid on tablets).
- Respect safe areas (`react-native-safe-area-context`) on notched devices, Android gesture navigation bars, and keyboard avoidance on `Protect PDF` / `Split PDF` forms.
