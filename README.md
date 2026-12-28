# Repo Radar

**An early-warning radar for open source.** Repo Radar measures how fast GitHub
repositories gain stars and records when a rise holds. Its scoreboard compares
live alerts with actual GitHub Trending polls. A code X-ray shows where Python
files import one another, with links to the pinned source.

## Why

GitHub Trending shows a project when everyone has already found it. To see a
project earlier you need its star *growth*, and GitHub publishes no star
history: not in the REST API, not in GraphQL, and the public event archives
now carry a fraction of a percent of star events.

So Repo Radar counts for itself. It watches thousands of young repositories,
records their stars every few hours, and ranks by acceleration instead of
size.

## How it works today

```
GitHub Actions requests a run hourly and skips a recent successful snapshot
  1 Discover   young repos and a daily sweep of active, established repos
  2 Benchmark  record what github.com/trending shows right now
  3 Refresh    current counts for every other watched repo
  4 Detect     rank star growth and record sustained rises
  5 Publish    render the dashboard and scoreboard as static HTML
```

The Trending page is recorded on purpose: it is the baseline to beat. For
every repo the radar flags, the data will show how many days later (if ever)
it reached Trending.

## Run it

Python 3.12 or newer, no dependencies.

```bash
git clone https://github.com/Nextoz/repo-radar && cd repo-radar
git worktree add data data            # the data branch, checked out beside the code
GH_TOKEN="$(gh auth token)" python -m radar collect --data data
python -m radar status --data data    # is the newest snapshot fresh?
python -m unittest discover -s tests -t .
```

Build an offline preview from a data checkout:

```bash
python -m radar build-data --data data --profile profile --out local/site-data
python -m radar render --site-data local/site-data --out local/site
```

Open `local/site/index.html`. To generate historical examples on a local data
checkout, run `python -m radar detect --data data --replay` before building.
Only the running collector and detector can produce live alert evidence.

## Run your own radar

1. Use **Use this template** on GitHub and create a public repository from the
   default branch. The first collection creates its own `data` branch.
2. Edit the bullet list in `profile/interests.md` to choose terms for your
   dashboard's **For you** lane. The profile is public and the lane matches
   these keywords against repository metadata.
   Replace the name and links in `profile/site.json` and the link-preview
   picture `profile/og.png` with your own, or delete
   both for a site without owner branding.
3. In **Settings → Pages**, choose **GitHub Actions** as the source.
4. In **Actions → Collect**, enable workflows if asked, then select **Run
   workflow**.
5. Open the Pages URL after the run. Growth rankings need at least one day of
   snapshot history. Breakout alerts also need growth to hold across multiple
   observations.

The collector, dashboard, keyword lane and parser-verified X-ray run without a
model key. To switch on the AI judge, add an Anthropic API key as the
repository secret `ANTHROPIC_API_KEY`. The judge then summarises each candidate
and ranks the **For you** lane by an AI-estimated fit with your interests. It
spends at most `AI_DAILY_BUDGET_USD` (in `radar/config.py`, default $0.50) a day.

## Data

Everything lives as plain files on the [`data` branch](../../tree/data):

| File | Content |
|---|---|
| `snapshots/YYYY/MM/DD/HHMMSSZ.jsonl.gz` | Stars, forks and last push for every watched repo, one file per run |
| `repos.jsonl` | Append-only registry: when and how each repo was first seen |
| `trending/YYYY-MM.jsonl` | What GitHub Trending showed at each run |
| `gone.jsonl` | Repos that were deleted or made private |
| `runs.jsonl` | One summary line per run, including errors |
| `detect/flags.jsonl` | First live alert per repository and detector version |
| `detect/replay/flags.jsonl` | Historical signals shown as replay examples |

## Design rules

- **Facts from code, meaning from AI.** Counting, parsing and validating are
  ordinary code. Models are used only where judgement is needed.
- **Test with real data.** Every fixture in `tests/fixtures/` is a captured
  API response (`scripts/capture_fixtures.py`), never a hand-written one.
- **Fail loudly.** A run that could not collect everything still stores what
  it has, then exits non-zero. Health is judged by the age of the newest
  snapshot, not by the job being scheduled.
- **Untrusted input.** Repository names, descriptions and READMEs are written
  by strangers and are treated as data, never as instructions.
