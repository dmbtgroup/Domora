# Prompt: build a product home page in the Belcentra format

Copy everything below the line into a new session. Replace the **[brackets]** with the new product's details.
Belcentra's own page (belcentra.com, `site/accounts/templates/home.html` in this repository) is the reference.

---

Build a one-page marketing home page for **[Product name]**, a **[one-line description, e.g. "condo management portal"]**,
in the same format as belcentra.com. Show me screenshots (desktop, and phone in dark mode) before publishing anything,
and don't deploy until I say so.

## Principles

- Show the real product, not illustrations: every feature section has a screenshot of the actual app, taken from a
  demo account filled with **made-up data only** (fictional names, emails on `.example`, phones in 555-01xx). Never use
  a real customer's data.
- No big sign-in panel on the home page. "Sign in" is a small link in the top menu.
- The "try the demo" panel sits near the bottom and looks like a sign-in card, so visitors feel they are signing in.
- Two languages (English and French), one web address per language (see "Languages and search engines").
- Calm, warm, premium look; generous white space; one accent colour; light and dark mode.
- Plain, short copy. No jargon, no explanations of how things work behind the scenes.

## Page structure (top to bottom)

1. **Header**: logo + wordmark (letter-spaced capitals) on the left; on the right: "Pricing" link, "Sign in" link,
   and an EN | FR pill switch (the active language filled with the accent colour).
2. **Hero** (two columns on desktop: text 45 %, picture 55 %; stacked on phones):
   - small uppercase eyebrow line: "[Tagline, e.g. Property management, reimagined.]"
   - big headline on two lines, the second line in the accent colour: "[Your building,] / [all in one place.]"
   - one-sentence lead in muted colour listing what the product does and for whom.
   - two buttons: filled "**Try the demo**" (scrolls to the demo panel, `#demo`) and outlined "**See pricing**".
   - on the right: a screenshot of the main dashboard inside a "browser frame" (rounded card, thin top bar with three
     small grey dots, soft shadow).
3. **Feature section 1 – [Dashboards and financial performance]** (text left 40 %, picture right 60 %):
   eyebrow, an H2 headline ("Know where your building stands, at a glance."), a short paragraph, and three
   check-mark bullets; picture: the part of the dashboard that shows the key numbers.
4. **Feature section 2 – [Performance]** (mirrored: picture left, text right): eyebrow, H2 ("See exactly where the money
   goes."), paragraph; picture: the single clearest chart (we chose "Costs by category" bars over a monthly chart).
5. **Feature section 3 – [Communications and notifications]** (text left, pictures right): eyebrow, H2 ("Everyone hears
   about it, in their own language."), paragraph, three bullets; pictures: two stacked shots (the notices page and one
   notification).
   Feature sections are separated by a thin top border and 48 px of vertical padding.
6. **Four small boxes in a row** (2 × 2 on tablets, 1 column on phones): short title + one line each, with a thin gold
   top border — e.g. Maintenance, Weighted votes, Documents, "Your data in Canada".
7. **Demo panel** (`id="demo"`), a wide rounded panel with a soft gold-to-background gradient:
   - left: eyebrow "Try the demo", H2 "Step inside a real building.", a sentence naming the demo condo and inviting the
     visitor to look around.
   - right: a white card that looks like a sign-in form: a small header with the logo, the demo's name and "Demo";
     "Sign in as" dropdown (e.g. Board president · [name], Owner and treasurer · [name], Owner · [name],
     Tenant · [name]); a read-only Email field that changes to the chosen person's demo email; a read-only Password field
     showing dots; a full-width filled button "**Sign in to the demo**".
   - the card is a GET form to the demo's `/demo/start?role=<role>&lang=<en|fr>` endpoint, which signs the visitor in
     as that person (demo only) and opens the demo in the page's language.
8. **Contact**: H2 "Want [Product] for your building?", one line + "See pricing →", then three boxes: Sales email,
   Support email, Phone.
9. **Footer**: "© [year] [Product]" · Terms of use · Privacy · sales email · support email.

## Look and feel

- Colour tokens (light / dark):
  - accent `#E8612C` / `#F2834F`; accent for buttons `#C94F1D` / `#F2834F`
  - gold `#C9A961` / `#D4B676`; gold-soft `#F6EDD6` / `#3A2F1E`; gold-ink (eyebrows, wordmark) `#6E5320` / `#EBD9A3`
  - background `#FAF7F2` / `#16120E`; surface `#FFFFFF` / `#211B16`; text `#2A211B` / `#F3ECE2`;
    muted `#7A6D61` / `#B3A595`; borders `#ECE3D6` / `#362C23`
  - dark mode via `@media (prefers-color-scheme: dark)`.
- Font: the system UI stack (`system-ui, -apple-system, "Segoe UI", Roboto, sans-serif`), 16 px body, line height 1.55.
- H1 `clamp(2.2rem, 5vw, 3.6rem)`, tight line height (1.05), slight negative letter-spacing; section H2s
  `clamp(1.6rem, 3.2vw, 2.2rem)`.
- Eyebrows: uppercase, letter-spacing .12em, .8rem, bold, gold-ink.
- Cards: radius 14–16 px, 1 px border, soft two-layer shadow; buttons radius 12 px, bold; bullets use a ✓ in the accent
  colour.
- Content width 1080 px with 16 px side padding; no horizontal scroll at 390 px wide; the header shrinks the logo and
  spacing below 480 px.
- Respect `prefers-reduced-motion` for any animated logo.

## Pictures

- Take the screenshots from the demo (made-up data) at 1280 px wide, 2× pixel density, with any "demo" banner hidden,
  in the page's main language; crop each to the part that tells the story.
- Save as WebP (quality ~82, max 1400 px wide; the five pictures together ~200 KB), `loading="lazy"`, with a real
  `alt` text in each language.

## Languages and search engines

- One address per language: `/` and `/fr/` (and the same for other public pages, e.g. `/pricing` ↔ `/fr/tarifs`).
  Each page is fully rendered in one language on the server (no hidden text in the other language).
- The EN | FR switch links to the twin page and remembers the choice.
- In `<head>`: a title and description per language using the words people search for (e.g. "Condo management software
  in Québec and Canada | [Product]" / "Logiciel de gestion de copropriété au Québec | [Product]");
  `<link rel="canonical">`; `hreflang` alternates (en-CA, fr-CA, x-default); Open Graph and Twitter tags with a
  1200 × 630 sharing picture per language (logo, headline, dashboard screenshot).
- JSON-LD structured data: Organization and SoftwareApplication (with its offers/prices).
- `robots.txt` (allow the public pages, disallow sign-in and account pages, point to the sitemap) and `sitemap.xml`
  listing every public page with its language alternates.
- Private apps (each customer's portal, the demo) send `X-Robots-Tag: noindex, nofollow`.

## Copy (English / French) used on belcentra.com, as a model

- Eyebrow: "Property management, reimagined." / "La gestion immobilière, réinventée."
- Headline: "Your building, / all in one place." / "Votre immeuble, / tout au même endroit."
- Lead: "Condo fees, payments, repairs, documents and votes for owners, residents and the board, in English and French,
  on any device." / "Frais de copropriété, paiements, réparations, documents et votes pour les copropriétaires, les
  résidents et le conseil, en français et en anglais, sur tous les appareils."
- Dashboards: "Know where your building stands, at a glance." — "The dashboard opens on what matters: where the money
  went this year, outstanding dues, units with a balance, open repairs and insurance to follow up. Every number links to
  the details behind it." Bullets: "Balances for every unit, always up to date" · "Income, costs and the bank balance
  side by side" · "Compared with last year, category by category".
- Performance: "See exactly where the money goes." — "Every cost is sorted by category, so the board and owners see at a
  glance what weighs most in the budget: insurance, maintenance, repairs, utilities. Click a category to see every cost
  behind it, for the year or the last 12 months."
- Communications: "Everyone hears about it, in their own language." — "Post a notice and every resident sees it, in
  English or French. Pin what matters, like the annual meeting. New votes, repair updates and payments arrive as
  notifications, so nobody misses a deadline." Bullets: "Notices to the whole building, pinned when needed" ·
  "Notifications for votes, repairs and payments" · "Each person reads in their own language".
- Demo: "Step inside a real building." — "[Demo condo] is a made-up condo with everything filled in. Choose who you want
  to be and sign in: look around, post a notice, open a request, vote." Button: "Sign in to the demo" /
  "Se connecter à la démo".

## Checks before showing me

- Screenshots: desktop (1280 px) light mode, phone (390 px) dark mode in French, and the demo card up close.
- No horizontal scroll on phones; every picture loads; no JavaScript errors.
- Choosing a person in the demo card changes the email; the button opens the demo signed in as that person.
- The French page contains no English text, and the English page no French text.
- Tests for: both language addresses, `hreflang`/canonical links, robots.txt, sitemap, and the demo sign-in endpoint.
