# Kosha web: design system

How the web app and the landing page look and behave. Read this before changing any screen. The product plan is a different file (`../DESIGN.md`).

When a design choice is corrected, add the rule here in the same change.

## Character

A working library, not a showcase. Dense but readable, like Linear or a good mail client: the posts are the content and the interface stays out of their way. Calm colour, one accent, one marker. Everything can be done from the keyboard.

## Where things live

| What | Where |
|---|---|
| Colour, radius, shadow and font tokens | `src/index.css` |
| Components (shadcn/ui on Base UI, style `base-nova`) | `src/components/ui/`, added with `pnpm dlx shadcn@latest add <name>` |
| Component config | `components.json` |
| Landing page text | `src/landing/copy.ts` |
| Landing page look | `src/landing/looks.css` |

Use a component from `src/components/ui` before writing markup. Do not hand-write a dialog, menu, combobox, toast, tooltip, switch or tabs. Change a component's look in its `cva` variants, once, not at each call site.

## Colour

Tokens are CSS variables. Screens use the token classes (`bg-surface`, `text-ink-2`, `border-line`), never a hex value and never a stock Tailwind colour (`bg-blue-500`).

| Token | Light | Dark | Used for |
|---|---|---|---|
| `bg` | `#f4f5f7` | `#0f1318` | The page |
| `surface` | `#ffffff` | `#171c23` | Cards, dialogs, fields, the sidebar |
| `sunken` | `#eceef2` | `#0b0e12` | Code, wells, hover on ghost controls, skeletons |
| `ink` | `#17202b` | `#e7eaee` | Text |
| `ink-2` | `#465160` | `#b6bec9` | Secondary text |
| `ink-3` | `#667180` | `#8b95a2` | Captions, counts, placeholders. Not for body text. |
| `line` | `#dce0e6` | `#29313b` | Borders and dividers |
| `primary` | `#2f3fb8` | `#a3adff` | The one accent: main buttons, links, the selected thing, the focus ring |
| `accent` | `#e7eafb` | `#232a52` | The soft fill behind something selected or a qualifier chip; text on it is `primary` |
| `mark` | `#d99a00` | `#f0b429` | Turmeric. One job: the item in focus. On the landing page, the one phrase that matters. |
| `danger` | `#b3261e` | `#ff8a80` | Destructive actions and errors |
| `ok` | `#1f7a4d` | `#6fd39c` | Success |

shadcn's names point at these (`background` = `bg`, `card` and `popover` = `surface`, `muted` = `sunken`, `muted-foreground` = `ink-2`, `border` and `input` = `line`, `ring` = `primary`, `destructive` = `danger`), so both vocabularies give the same colours.

Dark follows the system unless the theme button in the sidebar (or first-run setup) chose one (`data-theme` on `<html>`). The `dark:` variant follows the same rule. A new colour needs both values and a contrast check against the surfaces it sits on (4.5:1 for text).

## Type

- One family in the app: IBM Plex Sans, weights 400, 500, 600. IBM Plex Mono for queries, commands and keys.
- Root size is 15 px. Roles:

| Role | Class | Size | Weight | Use |
|---|---|---|---|---|
| Page title | `text-xl` | 18.75 px | 600 | One per screen |
| Section title | `text-base` or unset | 15 px | 600 | Cards, dialog titles |
| Body | unset | 15 px | 400 | Post text, descriptions |
| Control and secondary | `text-sm` | 13 px | 400 or 500 | Buttons, fields, menus, rows, help text |
| Caption | `text-xs` | 11.25 px | 400 | Dates, counts, keys |

These five are the scale. A size written as a one-off value (`text-[0.933rem]`) is a mistake to remove, except on the landing page's headline.

- Numbers that change use `tabular-nums`. Headings use `text-wrap: balance`. Body lines stay under about 75 characters (the reading column is 680 px).
- No all-caps body text. Small-caps labels and tracked-out kickers are not used.

## Space, radius, elevation

- 4 px grid; the usual steps are 4, 8, 12, 16, 24, 32, 48. More space above a heading than below it.
- Radius: 4 px (chips, keys), 6 px (buttons, fields), 8 px (cards, menus), 12 px (dialogs, the landing page's product frames). Full only for avatars, dots and pills. Nothing rounder.
- Borders give structure; a shadow (`shadow-pop`) is only for things that float: dialogs, menus, toasts, the palette. Never a border and a wide shadow on a flat card.
- No card unless it holds something to act on. Lists, columns and dividers first.

## Controls

- Default control height 30 px (2rem), 36 px for the main action of a dialog, 44 px for the landing page's two buttons and for anything that is mainly used by touch.
- One primary button per view. Destructive actions are an outline in `danger` and sit apart from the others.
- Every icon-only button has a tooltip with its key. Every control has the same focus ring: 2 px `primary`, 2 px offset.
- Loading is a skeleton of the same box as the content. Empty, error and offline states are designed, and say what to do next.

## Categories, facets and review

- **Category tree** (`Categories.tsx`): one tree component for the sidebar, the picker and the Categories page. A dot in the category's colour, the name, the count at the right.
- **Facet filters** are chips in the sidebar under the tree, one group per facet, each group with its own Clear. Values of one facet widen the result; a second facet narrows it.
- **Uncategorized** rows carry up to three nearest categories as buttons. One click files the post and offers Undo.
- **A ruling** of the owner (pinned here, ruled out there) shows in the reader under "Your rulings" with "Take back". Nothing an agent did looks like a ruling.
- **Organize** asks one question at a time: "Question 2 of 6" with a segment bar, option cards with a description, a note field that is always there, Skip, and previous and next. The number keys pick an option, `j` and `k` move, Cmd+Enter sends. No Markdown editor.
- **Proposed** shows a trial by category. Everything is ticked; unticking a post opens "Goes to" on that row (its previous category or Uncategorized), and one control sets it for all unticked posts. The approve button counts them ("Approve 18 of 20"); the one filled button is "Promote run".
- Screens are laid out by container width in rem. Only the shell uses the window's width, in em; its sidebar shows from 60em. A page's own breakpoint is at most 44rem, what is left beside the sidebar there; a larger one goes to one pane, back to two and to one again as the window narrows.
- Fields are 16 px on a phone, or iOS zooms the page when one gets the focus.

## Motion

- Nothing that is used many times a day animates: moving the focus, opening the reader, paging, anything started from the keyboard.
- Occasional things get one short ease-out (`cubic-bezier(0.23, 1, 0.32, 1)`): dialog and menu 150 to 200 ms, toast 200 ms. Never from `scale(0)`, never `transition: all`.
- The landing page has three motions and no more: the hero entrance, the search demo that types itself once, and results that fade in. They are CSS (`tw-animate-css`); no animation library is loaded.
- `prefers-reduced-motion` turns all of it off (the stylesheet does this globally).

## Keyboard

Every action has a key, shown in the `?` overlay, in tooltips and in menus, and remappable in Settings. Keys are ignored while typing in a field. A new component must not swallow the app's single keys or let them through while it has a text field in focus. Esc always closes the topmost thing.

## Writing

Product words, short sentences, no exclamation marks. A heading says what the area is. A claim is concrete and true today ("Each statement links to the post it came from"). On the landing page a headline may say where Kosha is going; every sentence under it is true of the code now (`src/landing/copy.ts` states this rule).

## Never

- A gradient, a glow, a blurred blob, or a second accent colour.
- Purple-on-dark, cream with an italic serif, a pill badge above a headline, a strip of invented numbers, an invented testimonial.
- Three identical cards in a row as a feature list.
- A skeleton or wireframe standing in for the real product on the landing page.
- A hover-only control, or a control without a focus ring.
- A hand-written dialog, menu, combobox, toast or tooltip.
- Motion on anything the keyboard started.

## Landing page

Positioning, in this order: organised as if you had done it yourself; four ways to search in one bar; built for an agent to operate. The hero is a working search over a sample library, never a static picture.

The look is "Paper", picked on 2 December 2026 over a dark turmeric look and a black-and-white poster look:

- The app's own tokens, unchanged, in light and dark. The page and the app are one product.
- Headings in Source Serif 4 (weight 560, tracking -0.025em), upright, never italic. Everything else stays IBM Plex Sans; queries and commands in IBM Plex Mono.
- The turmeric underlines one phrase in the headline and squares off list items. Nothing else is turmeric.
- Sections alternate `bg` and `surface` with a hairline between them. The three pillars carry a number in mono (`01 Organise`); the other sections do not.
- Visuals are small pieces of the real interface with invented sample data, and say so. No screenshots of a real library.
- Two generated pictures, each labelled or plainly decorative: the video still in the media section and the engraved card catalogue in "Your data stays yours". A new picture follows the engraving's style: indigo line on cool paper, one turmeric detail.
- The comparison table says where the others are ahead, dates its source, and writes "Not listed" for what their pages do not mention.
- Buttons are 44 px; the main one is "Try the demo", the second "Self-host it".

## References used

- Product patterns: Tweetsmash and Dewey (see the product plan, section 2).
- Landing page: Karakeep, Raindrop, Dewey and Tweetsmash for structure; Mobbin sections from Retool (numbered steps beside one product view), Cursor (one large tile and three small ones) and mymind (the private knowledge-base section).
