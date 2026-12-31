# Whine Tasting

A website that runs on your own computer. It searches public discussions for problems people have at
work, sorts them, shows them as charts, and helps you choose which one to look into.

## Start it

    docker compose up -d --build     # first time, and after changing the code
    docker compose up -d             # later
    docker compose down              # stop

Then open <http://localhost:8321>. Without Docker: `uv run whine.py serve`.

- **Overview** compares industries. It takes about a minute and uses no AI.
- **Fields** scans one field in depth. Click any problem to read the quotes.
- **Decide** compares up to four problems with your own scores and notes.

- **Library** shows what has been collected in the background and what each site is doing.

Results are saved in `data/`. The `painfinder.db`, `terms/` and `reports/` outside it are untouched
copies from before the website.

## Leave it running

While the website runs, a collector reads a little from every source, day and night, and saves the posts.
Scans search these as well as the live sites, so they get better over days. If a site is down
or says stop, the collector waits and tries again by itself; a restart continues where it stopped.

For a homelab, copy `.env.example` to `.env` and look at these:

- **Stack Exchange key** (free): raises the limit from 300 to 10,000 requests a day.
- **Other devices at home:** set `WHINE_BIND`, `WHINE_HOSTS` and `WHINE_PASSWORD`. The site then asks for the
  password; any user name works. Never forward the port to the internet, because the password travels
  unencrypted.
- **Weekly AI scan:** list fields under `[auto]` in `config.toml`. The list starts empty, so nothing uses your
  Claude allowance until you fill it in. A new field waits for the next chosen day.

Reddit posts come from [Arctic Shift](https://github.com/ArthurHeitmann/arctic_shift), a free archive run by
volunteers, which Reddit does not endorse. It was down on 2026-12-31 with no date for its return. The
collector keeps checking and starts by itself. Choose subreddits in `config.toml`.

`data/` grows with time. To back it up, stop the site first, then copy the folder.

## AI is optional

Without AI, rules look for complaint words and group posts that share search terms and wording. That
is free and always runs. It cannot tell what a sentence means, so names are just key words and some
groups will be wrong. It also depends heavily on good search words: give your own when you scan.

With AI switched on, Claude suggests search words, reads the best posts and writes up the problems (1-2
calls from your Claude allowance). To set it up for Docker, run `claude setup-token`, copy
`.env.example` to `.env`, paste the token there, and run `docker compose up -d` again.

## Getting better results

- **Go narrower.** "Small accounting firms" beats "business".
- **Edit the search terms.** The first AI run saves them in `data/terms/<field>.json` and later runs reuse
  them. Add words that insiders use, or start over with `--new-terms`.
- **Add places your group talks.** The built-in sources (Hacker News and Stack Exchange) lean
  technical, so this matters most for trades and local businesses:
  - Forums: add ones that run Discourse to `config.toml`. Their robots.txt is checked every time.
  - RSS: `--feed https://forum.example/rss`, or list feeds in `config.toml`.
  - Anything else (Facebook groups, reviews, a Reddit thread): copy the text into a `.txt` file and add it
    on the Fields page (or use `--import`). Put `---` on its own line between posts by different people. Each section counts as
    one person, so without separators a whole thread counts as one. Optional first lines:

        author: Jo
        date: 2026-01-31
        url: https://...
        The post text goes here.
  - Spreadsheets saved as `.csv`, one post per row. The US consumer bureau's
    [complaint search](https://www.consumerfinance.gov/data-research/consumer-complaints/search/)
    can export these. It refuses automated tools, so download the file yourself.

## Reading a report

| Rating | Means at least |
|---|---|
| weak | someone said it |
| medium | 3 different people |
| strong | 5 different people, in 2 discussions, with lost money, time or customers |

The AI can rate lower than this, never higher. Problems found by rules alone never rate above medium. Code checks that every quote is really in the post and
that it links to the right place. It does not check that the AI understood the quote, so open the
links. People promoting their own product are shown but not counted, when the AI spots them.

A report shows that people complain, not that they will pay. Interviews settle that.

## Commands

    uv run whine.py find "plumbing" --import saved/    # same scan, plus a report in data/reports/
    uv run whine.py find "plumbing" --no-ai --terms "late invoice, change order"
    uv run whine.py history                            # AI leads across all runs
    uv run python -m unittest

Limits, rules, industries, forums, feeds and the AI model are in `config.toml`. Restart after changing
it: `docker compose restart`.
