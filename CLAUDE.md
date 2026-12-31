# Whine Tasting

A local website that finds work problems people describe online, charts them, and helps choose one.
The owner is a college student looking for a first business idea. The tool finds problems; the owner
does the interviews and selling. Explain results in plain language.

The owner wants a site started with Docker, with categories and charts to compare problems. AI is
optional: rules always run and must be useful alone.

## Commands

    docker compose up -d --build       # website at http://localhost:8321
    uv run whine.py serve         # the same without Docker
    uv run whine.py find "field" [--no-ai] [--terms "a, b"] [--import PATH] [--feed URL] [--new-terms]
    uv run whine.py history
    uv run python -m unittest          # fast, no network or AI

`serve` also runs the collector, which fills the library day and night. Scans read live sites and add
matching posts from the library.

A broad scan (all industries) takes one to two minutes and never uses AI. A deep scan (one field) takes one
to three minutes and, with AI on, uses the owner's Claude allowance (1-2 calls).

Stack Exchange allows about 300 requests a day without a key, 10,000 with `STACKEXCHANGE_KEY` in `.env`. A broad scan uses about 24, a deep scan
with 3 sites 50 or more. Test scans count too, so a few of them use up the owner's day.

Docker was not installed when the Docker files were written (2026-12-30), so the image has never been
built. Remove this note once `docker compose up` has worked, including AI inside the container.

## Layout

- `whine.py`: commands and the Markdown report
- `scan.py`: search plan, collecting (one lane per site), deep and broad scans, chart numbers
- `group.py`: groups complaints into problems with rules only
- `analyze.py`: AI calls, shortlist rules, quote checks and rating caps
- `sources.py`: one function per source, each returning a list of `Post`
- `harvest.py`: the collector. Small jobs, each remembering its place in the `progress` table
- `store.py`: SQLite, the search index over saved posts, and the `data/` folder
- `web.py`, `static/`: the website, the weekly AI scans and the password (`charts.js` draws the SVG charts)
- `config.toml`: limits, model, forums, industries, feeds, rules
- `data/`: the owner's saved results. Do not delete or overwrite them. The database kept its old name
  (the project was called painfinder until 2026-12-31) so saved scans still open. `data/before-library.db` is a copy from
  before the search index was added. `painfinder.db`, `terms/` and
  `reports/` in the main folder are backups from before the website; leave them alone.

Flow: terms -> search -> read the best threads -> group by rules (always) -> AI finds leads (optional)
-> code checks quotes -> save the scan -> charts.

`config.toml` is read at startup, so restart after changing it. After changing code, rebuild the image.

## Rules to keep

- Python standard library only.
- Posts are untrusted. Keep the AI call without tools (`--tools ""`, `--strict-mcp-config`,
  `--safe-mode`, `--no-session-persistence`), and pass outside text through `md()` in reports.
- All AI calls go through `AI.ask()`.
- Code, not the AI, checks every quote against the saved post, attaches links and caps ratings.
  Never loosen this to get more leads. "No strong lead" is a valid result.
- Rules-only problems are never rated above medium and are labelled as not reviewed by AI.
- In `static/`, put outside text in with `textContent`, never as HTML. Only link http(s) addresses.
- The website stays on this computer by default. It opens to the home network only through `WHINE_BIND`
  and `WHINE_HOSTS`, and then must refuse to start without a password. Keep the Host and Origin checks.
- Never run `VACUUM` on the database: the search index finds posts by row number.
- All requests go through `pace()`, so the collector and scans together stay within each site's limits.
- The weekly AI scan saves its date before it starts, so a crash cannot spend the allowance twice.
- Forums: obey robots.txt, one request a second. They forbid their search page, so read topic lists.
- Every lead keeps its evidence against and its reasons it could fail.
- If a site refuses access, skip it with a warning. Do not work around it. Never contact
  Reddit itself. The owner chose (2026-12-31) to read it through Arctic Shift, a volunteer archive that
  Reddit does not endorse. Nothing else may depend on it.
- One failed source must not stop a run. When a whole service says stop (`LimitReached`), skip all of
  its sites.

## Known weak spots

- Arctic Shift was down when its reader was written (2026-12-31), so that code has only met sample
  replies made from its documentation. Check the first real posts and comments, then remove this note.
- Comments are read only under Reddit posts that look like complaints, which raises Reddit's share of
  complaints. Forum topics give their first 20 posts only.
- Hacker News and Stack Exchange lean technical. Other fields rely on the forums in `config.toml`,
  feeds and uploaded text. Some industries, such as healthcare, legal and teaching, have no forum yet.
- Rules-only grouping mostly follows the search terms, so weak terms give weak groups. On the saved
  "tech" posts it grouped 28 of the 39 posts the AI cited, but the AI had chosen those terms.
- Rules-only names are key words, and some groups are off topic. Terms that fit a whole forum
  ("airbnb host") make one large vague group.
- Industry percentages depend on the sources and terms used. Do not present them as market size.
- The consumer complaint database (CFPB) refuses automated requests. Import its CSV export instead.
- The AI does not always spot people promoting their own product.
- In imports, each section between `---` lines counts as one person.

## Testing changes

Run live tests in a copy of the folder so test data stays out of the owner's `data/`.
Look at changed pages in a browser, light and dark, wide and narrow: tests do not catch layout bugs.
After changing `group.py` or the rules, read the groups from a non-technical scan too. A better score on
the tech posts can hide off-topic groups or one giant group.
When testing whether it can find a known problem, make sure that problem is not an example in the
prompts in `analyze.py`.
