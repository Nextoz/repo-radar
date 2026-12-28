# Decisions

| Date | Decision | Why |
|---|---|---|
| 2026-11-13 | Measure star growth from our own snapshots | GitHub exposes no star history (REST 404, GraphQL empty) and GH Archive now carries about 0.3% of star events |
| 2026-11-13 | GraphQL for discovery and refresh | 100 repos with all needed fields cost 1 rate-limit point |
| 2026-11-13 | One search query per creation day | Search returns at most 1,000 results per query; a single day at 10+ stars is about 650 |
| 2026-11-13 | Plain append-only files on a `data` branch | No server, free hosting, every run is a small reviewable commit, DuckDB can query the files directly |
| 2026-11-13 | Record github.com/trending every run | It is the benchmark; lead time cannot be reconstructed afterwards |
| 2026-11-13 | Standard library only for the collector | Nothing to install, nothing to break in a scheduled job |
| 2026-11-13 | Static Hugo site on GitHub Pages | No backend to run; all AI work happens in the pipeline and is published as data |
| 2026-11-15 | Watch established repos (500+ stars, active in the last 7 days) as a second tier | All 19 repos seen on Trending were older than the 30-day discovery window |
| 2026-11-15 | Hourly cron with a skip rule, plus a backup trigger | GitHub started the 3-hourly schedule only 5 times in 36 hours |
| 2026-11-15 | Growth is a rate over the real interval between snapshots | Intervals were 4 to 9 hours, not 3 |
| 2026-11-15 | Breakout threshold starts at 5x normal pace | 3x flagged 207 repos on real data, 5x flagged 66 |
| 2026-11-15 | Radar home page uses layout A: three lanes side by side | Owner's choice from two mockups; general and personal stay visible together |
| 2026-11-25 | Add a taste loop (WP5b): the judge learns from the owner's ratings, measured round by round | Owner's choice of three options (taste loop, trained breakout predictor, research agent); it serves "find what is interesting to me" directly and reuses the judge |
| 2026-11-25 | Only randomly picked ratings are test data; results carry a 90% interval | The judge's own picks would bias the test set; about 48 test ratings are too few for a point estimate alone |
| 2026-11-25 | Ship established-repo watching and the live detector together, first | Only a running detector issues alerts that count as evidence; both reviews found the old order lost days |
| 2026-11-25 | Lead time is measured from live alerts against the last Trending poll that did not show the repo; replays never count | Trending is polled hours apart, and replayed flags could claim a time nobody saw |
| 2026-11-25 | The scoreboard is built for zero hits; a median is shown only from 5 early alerts; the 14-day hit rate only for alerts 14 days old | Too little time before the freeze for a large sample |
| 2026-11-25 | Each workflow that writes data has its own concurrency group | GitHub cancels a waiting run when a newer one joins the same group |
| 2026-11-25 | X-ray workflow split into parse (no secrets), explain (key, no write) and publish (write, no key) | Untrusted code, the model key and a write token never share a job |
| 2026-11-25 | The validator checks references, not prose; prose is labelled as AI interpretation | A sentence can cite a real edge and still be wrong; the threat model says so |
| 2026-11-25 | Round 0: 50 blind ratings, 20 to choose the model and 30 as a frozen test set; one learning round is Must | Separates model choice from measurement and keeps the owner's load at about 25 minutes. Replaces the earlier rule that random picks in every round are the test set |
| 2026-11-25 | For the freeze the Radar shows two lanes, Breaking out and For you | The third lane (Just discussed) needs Hacker News, which is Could |
| 2026-11-25 | A high fork ratio alone is a caution, not an exclusion | Templates and teaching repos are forked a lot for legitimate reasons |
| 2026-12-08 | Use Python for the static dashboard | Owner choice after three completed reviews agreed that Python removes a deployment dependency for the 13 Dec freeze |
| 2026-12-08 | Compare live issuance against observed Trending fetch intervals | Collector run start predates the page fetch. Historical replays have no live issuance time |
| 2026-12-08 | Show a keyword-based interests lane and one parser-verified X-ray for the first release | The dashboard can run offline and without a model key. Model judgements and X-ray explanations need a separate verification pass |
| 2026-12-08 | Detector 2: a repo older than 30 days needs its own 7-day or 72-hour star history for a baseline; the lifetime average is used only for young repos | On the live data, 314 repo-snapshots in the last 30 qualified only through the lifetime average, while their 7-day pace showed normal growth. 60 repos were in the hold window when the fix was made |
| 2026-12-08 | A new detector version starts a new live record; the scoreboard counts alerts and misses only from that start | Alerts from different detector rules must not be mixed into one lead-time number. The archived replay was computed by detector 1 and stays labelled as history |
| 2026-12-09 | The AI judge uses Claude Haiku 5.5 | Owner choice; three of four reviewers recommended the cheapest model for a short fit label that code re-checks |
| 2026-12-09 | The model-written X-ray explanation is demoed on Repo Radar itself, pinned at one commit | Owner choice; the owner can check the explanation against code they know |
| 2026-12-09 | The template is tested on a separate public repository, Nextoz/repo-radar-trial | Proves that a copy runs by following only the README |
| 2026-12-09 | The judge runs in its own job: it alone gets the model key, can only read the repository, and hands its output to a separate job that writes the data branch | Second review round; a leaked key or a manipulated model answer cannot push to the repository, and a failed judge never stops the site |
| 2026-12-09 | A keyless job grants each judge run an allowance and commits it before the judge starts; the grant stays charged in full until the run's real cost is saved | GPT-6.2-Astra review: a ledger kept only in the judge job is lost if that job crashes. A run stops when the UTC day changes, so its spend stays on the day it was granted |
| 2026-12-28 | Coordinated groups never become current candidates: 30 or more repos with one birthday, one language, star counts within 20% and at most one fork per 100 stars; a repo returns when it is forked more or reaches Trending, and every alert is still logged | On 24 Dec one wave of 869 repos competed for the 300 candidate places that feed the home page and the paid judge. Replayed since 8 Dec, the rule found all 869 no later than their alert and none of the repos it found had been on Trending. The alert rule is unchanged, so the live record continues |
| 2026-12-28 | The site adopts karpov.dk's navy, sky-blue and monospace look; owner branding lives in the optional `profile/site.json` | Owner's request after disliking the green look; six independent design reviews (three Claude Opus, three GPT-6.3-Astra) agreed on the direction. Templates stay free of owner names |
| 2026-12-28 | Cards show the measured gain beside the usual pace in words, never "N times usual pace" | The score divides by the baseline plus five, with falling baselines counted as zero, so the multiple was wrong for repos that were losing stars (6 of the 12 cards shown) |
| 2026-12-28 | The home page lists every breakout and separates repos still below an earlier peak | The old page showed 12 of 52, and 14 of the 52 were recoveries, not new highs |
| 2026-12-28 | At least 100 alerts from one run with nearly equal stars and gain are labelled, still counted, and not linked | 869 of 1,904 alerts came from one run on 24 Dec. The pattern looks coordinated but is not proven. The detector is unchanged, so the live record continues |
| 2026-12-28 | An alert alone never earns a GitHub link; repos created minutes apart with nearly equal stars are grouped and not linked | Five reviews before the public showcase. Alert pages linked to repositories whose names look like scams or pirated software, and six current breakouts were created within 109 seconds of each other |
| 2026-12-28 | The 14-day result names the alert dates it covers, and days without alerts stay visible | "0 of 108" only covered 9-10 Dec and read as total failure; gaps over 12 hours between readings left the radar blind on 11-15 Dec |
