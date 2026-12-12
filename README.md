# NodeLedger

Node history and retry-aware quotes from Nosana's public job ledger.

Nosana publishes every job it runs: the market, the host node, start and end time, and whether the job
succeeded. Centralized clouds do not publish per-provider history, so a builder there cannot check a
provider's record before placing work. On Nosana you can. NodeLedger reads the public dashboard API
(no login, no wallet), keeps a local SQLite ledger, and answers three questions before you spend credits:

1. Does a node's recent record predict whether the next job on it fails, beyond what the market and the
   job type already tell you?
2. How much of the failure variation belongs to the node and how much to the job?
3. For a market, a job length and a budget (default $70, the hackathon's Nosana credit): what does a
   *completed* job cost once retries are counted, and which hosts should you pin or avoid?

The static report is in [`docs/index.html`](docs/index.html) (opens from disk and on GitHub Pages).

## Run it

Python 3.10+ with `numpy`, `scikit-learn`, `scipy` and `statsmodels` (only the attribution step needs the
last three). No API key.

```bash
python3 -m nodeledger collect --days 30 --end 2026-12-12T19:00 --workers 8   # ~14 min, ~15 MB of slimmed pages
python3 -m nodeledger build                                                  # data/raw -> data/ledger.sqlite
python3 -m nodeledger analyze --reps 1000                                    # results/*.json, ~3 min
python3 -m nodeledger fah --limit 700                                        # optional F@h table, ~1.5 min
python3 -m nodeledger report                                                 # docs/index.html
python3 -m nodeledger quote --market nvidia-5090 --hours 1 --budget 70       # the CLI
python3 -m unittest discover -s tests                                        # offline tests
```

`collect` is resumable (one state file per day-chunk). Raw pages, the ledger and parsed gateway documents
live in `data/` and are not committed; `results/*.json` are.

### How the collector pages past 10,000

`/api/jobs?offset=` is capped at 10,000 (HTTP 422 `'offset' must be between 0 and 10000; use 'cursor' to page further`).
Responses carry `nextCursor`, which is `base64url("<timeStart>:<id>")` without padding, and jobs come
sorted by `(timeStart, id)` descending. The collector cuts the window into day-long chunks, starts each
chunk from a synthesised cursor `"<chunk_end>:2147483647"` (an id above 2^31 returns HTTP 500), follows
`nextCursor` until `timeStart` falls below the chunk start, and runs chunks in parallel (8 at most).
`limit` above 50 is rejected with HTTP 422 ("Expected number to be less or equal to 50"). Some job definitions embed commands of ~0.9 MB; strings longer than 256
characters inside a definition are stored as `{sha256, len}`, and container logs are never stored.

## Results (window 2026-11-12 19:00 → 2026-12-12 19:00 UTC)

Data (`results/collect_summary.json`): 66,588 jobs the API lists under `state=COMPLETED` in 30 days, from
1,345 pages; 65,384 of them have jobStatus success or failed (2,615 failed), the rest are running, init,
null and similar. 55,431 jobs ran the Folding@home image (`lscr.io/linuxserver/foldingathome:8.4.9`,
749 failed); 9,953 ran everything else (1,866 failed). Of those 9,953, 6,275 jobs (1,600 failures) have a
private definition, so their job type is (project, private) — the project, not a container image; 3,678
jobs (266 failed) show their image and form the **public image** stratum. 424 nodes, 33 markets,
153 projects, 196 job types (project | image).

### 1. Backtest (`results/backtest.json`)

Five non-overlapping 4-day test windows starting 2026-11-22, -26, -30, 12-04, 12-08. Each split fits on
jobs that *ended* before it and scores jobs that *start* in the next window; all scores are frozen at the
split for the 4-day window, except the online baseline. AUC with 95 % CI from a bootstrap that resamples
nodes (1,000 reps).

| stratum (test jobs / failed) | node score | job-type baseline | naive node rate | ① market average | ② node's last outcome before the split | latest outcome, online | random |
|---|---|---|---|---|---|---|---|
| all (45,800 / 1,417) | **0.931** [0.887, 0.959] | 0.887 [0.843, 0.919] | 0.868 | 0.793 [0.731, 0.840] | 0.716 [0.625, 0.795] | 0.814 [0.755, 0.863] | 0.508 |
| Folding@home (40,946 / 501) | **0.859** [0.631, 0.946] | 0.770 [0.535, 0.869] | 0.864 | 0.704 [0.529, 0.800] | 0.760 [0.494, 0.891] | 0.885 [0.699, 0.938] | 0.492 |
| everything else (4,854 / 916) | **0.860** [0.822, 0.890] | 0.856 [0.817, 0.887] | 0.772 | 0.762 [0.699, 0.810] | 0.664 [0.615, 0.710] | 0.746 [0.719, 0.770] | 0.514 |
| … public image (1,271 / 146) | **0.808** [0.741, 0.865] | 0.775 [0.689, 0.847] | 0.602 | 0.565 [0.480, 0.658] | 0.537 [0.501, 0.584] | 0.671 [0.623, 0.717] | 0.513 |
| … private definition (3,583 / 770) | **0.863** [0.819, 0.895] | 0.861 [0.816, 0.889] | 0.798 | 0.790 [0.723, 0.835] | 0.683 [0.626, 0.733] | 0.758 [0.729, 0.781] | 0.512 |

Paired differences (node score minus baseline, 95 % CI):

| stratum | vs ① market average | vs ② last outcome before split | vs online latest outcome | vs job-type baseline | vs naive node rate |
|---|---|---|---|---|---|
| all | +0.100 … +0.179 | +0.151 … +0.296 | +0.076 … +0.171 | +0.020 … +0.065 | +0.032 … +0.107 |
| Folding@home | +0.054 … +0.251 | +0.005 … +0.303 | −0.157 … +0.045 | +0.061 … +0.131 | −0.106 … +0.072 |
| everything else | +0.060 … +0.147 | +0.155 … +0.239 | +0.079 … +0.145 | −0.008 … +0.019 | +0.052 … +0.133 |
| … public image | +0.140 … +0.341 | +0.206 … +0.335 | +0.078 … +0.191 | +0.005 … +0.070 | +0.131 … +0.278 |
| … private definition | +0.035 … +0.126 | +0.135 … +0.230 | +0.060 … +0.140 | −0.012 … +0.019 | +0.031 … +0.112 |

Brier score, node score vs market average: 0.0181 vs 0.0236 (all), 0.0071 vs 0.0128 (Folding@home),
0.1105 vs 0.1143 (everything else).

What this says: the node score beats both required baselines in every stratum. Outside Folding@home it
is no better than knowing the job type when the definition is private, and slightly better (+0.005 …
+0.070) where the image is public. Correcting for job type matters outside Folding@home (vs the naive
node rate: +0.052 … +0.133); inside Folding@home, a single image, the naive node rate is as good, and an
online "latest outcome on this node" baseline is as good as the frozen node score.

Folding@home without its most-failing node (`fah_without_top_failure_node`; that node failed 364 of its
375 Folding@home jobs): 40,725 test jobs, 285 failed; AUC node score 0.733, job-type baseline 0.671,
market average 0.600; node score minus job-type baseline +0.033 … +0.100.

Last-window sensitivity (`last_window_sensitivity`; long jobs unfinished at collection time are missing
from the last window, so its last day is dropped): all-jobs AUC of the node score in that window 0.894 →
0.891, failure rate 2.10 % → 2.11 %; pooled AUC with the cut 0.931.

Avoid list out of sample (nodes flagged at each split with ≥ 20 jobs, ≥ 3 failures and one-sided Poisson
p < 0.01 for excess failures; difference CI from a node bootstrap):

| stratum | test jobs / failed on flagged nodes | rate on flagged | rate on the rest | difference, 95 % CI | share of test failures on flagged |
|---|---|---|---|---|---|
| all | 1,697 / 339 | 20.0 % | 2.44 % | −0.2 … +39.3 pp | 23.9 % |
| Folding@home | 1,497 / 306 | 20.4 % | 0.49 % | +1.3 … +46.9 pp | 61.1 % |
| Folding@home without its most-failing node | 1,559 / 97 | 6.2 % | 0.48 % | +0.8 … +12.9 pp | 34.0 % |
| everything else | 200 / 33 | 16.5 % | 18.97 % | −17.2 … +20.0 pp | 3.6 % |

The avoid list helps inside Folding@home, also without its worst node; outside Folding@home it does not.

### 2. Are retries independent? (`results/retries.json`)

"Previous" = the latest job of the same job type that *ended* before this one started (an outcome the
poster could have seen).

| stratum | fails after a failure | … same node | … another node | fails after a success |
|---|---|---|---|---|
| all | 57.5 % (1,310 / 2,278) | 74.4 % (596 / 801) | 48.3 % (714 / 1,477) | 2.0 % (1,235 / 62,619) |
| everything else | 60.7 % (1,308 / 2,156) | 74.6 % (596 / 799) | 52.5 % (712 / 1,357) | 6.7 % (489 / 7,339) |
| … public image | 41.9 % (124 / 296) | 58.8 % (57 / 97) | 33.7 % (67 / 199) | 3.4 % (107 / 3,172) |
| … private definition | 63.7 % (1,184 / 1,860) | 76.8 % (539 / 702) | 55.7 % (645 / 1,158) | 9.2 % (382 / 4,167) |
| Folding@home | 1.6 % (2 / 122) | 0 / 2 | 1.7 % (2 / 120) | 1.3 % (746 / 55,280) |

Outside Folding@home a failure is a property of the job far more than of the attempt: after a failure the
same job type fails again 60.7 % of the time, and still 52.5 % on a different node. Folding@home failures
do not repeat (1.6 % vs 1.3 %).

What repeat failures cost (`results/stop_rule.json`, `python3 -m nodeledger stoprule`). A repeat failure is a
failed job whose previous decided job of the same type (by start time) also failed. Billed = min(run time,
timeout) × the market's listed $/h, the on-chain rule in §4. The stop rule is "hold a job type after a
failure is visible, resume after any success of that type is visible" — it uses only jobs that had ended.

| stratum | failures (billed) | repeat failures (billed) | stop rule: failures avoided (billed) | successes held back | largest job type's share of avoided $ |
|---|---|---|---|---|---|
| builders (not F@h) | 1,866 (4,772 h, $2,685) | 1,216 = 65.2 % (3,505 h, $2,066) | 1,308 (3,101 h, $1,964 = 73.1 %) | 848 | 45.3 % |
| … public image | 266 (2,466 h, $887) | 139 = 52.3 % (2,080 h, $759) | 124 (1,386 h, $487 = 54.9 %) | 172 | 92.7 % |
| … private definition | 1,600 (2,306 h, $1,798) | 1,077 = 67.3 % (1,425 h, $1,307) | 1,184 (1,715 h, $1,477 = 82.2 %) | 676 | 60.3 % |
| Folding@home | 749 (18 h, $4.29) | 7 = 0.9 % (0.2 h, $0.03) | 2 ($0.00) | 120 | — |

Over 30 days, about three quarters of what builders paid for failed attempts went to repeats of a job that
had just failed. The blunt rule would also hold back 848 later successes, so the payoff comes from fixing the
job after the first failure, not from waiting.

### 3. Node or job? (`results/attribution.json`)

| stratum | latent variance share, mixed logistic: node / job type / market / residual | held-out pseudo-R², unique to node / unique to job type | permutation in job type × market (999) | … × UTC day |
|---|---|---|---|---|
| all | 14.8 % / 56.2 % / 1.5 % / 27.5 % | 0.176 / 0.131 | 146 strata, p = 0.001 | 339 strata, p = 0.001 |
| Folding@home | 56.7 % / (1.8 %) / 0.4 % / 41.1 % | 0.442 / −0.001 | 16 strata, p = 0.001 | 108 strata, p = 0.001 |
| everything else | 10.9 % / 52.7 % / 2.6 % / 33.9 % | 0.039 / 0.140 | 130 strata, p = 0.001 | 231 strata, p = 0.030 |
| … public image | 16.8 % / 56.2 % / 0.2 % / 26.7 % | 0.062 / 0.134 | 42 strata, p = 0.001 | 62 strata, p = 1.0 |
| … private definition | 11.5 % / 49.4 % / 3.4 % / 35.6 % | 0.043 / 0.121 | 88 strata, p = 0.009 | 169 strata, p = 0.001 |

Levels per random effect are stored with each fit (all: 424 nodes, 196 job types, 33 markets). Folding@home
has only **2** job-type levels (two projects post the same image), so its job-type share is not
identifiable; compare node against residual there. The components are variational point estimates without
intervals. In the all-jobs stratum the cross-validated R² ranks node above job type while the variance
shares rank job type above node: Folding@home is 85 % of the jobs and its job type is constant, so node and
stratum overlap there.

The day-stratified permutation shuffles outcomes only among jobs of the same job type, market and UTC day,
so a job type that was broken for a few days cannot make the nodes that ran it then look bad.

Without the node with the largest excess failures (`without_top_failure_node`):

| stratum | dropped node: failed / jobs | permutation in job type × market | … × UTC day | node / job-type variance share |
|---|---|---|---|---|
| Folding@home | 364 / 375 | 16 strata, p = 0.001 | 98 strata, p = 0.001 | 51.2 % / (1.9 %) |
| everything else | 43 / 44 | 118 strata, p = 0.001 | 207 strata, p = 0.143 | 7.7 % / 55.3 % |
| … public image | 12 / 26 | 42 strata, p = 0.003 | 61 strata, p = 1.0 | 14.2 % / 58.4 % |

Outside Folding@home, once outcomes are compared within the same job type, market and day, the node
effect rests on one node that failed 43 of its 44 such jobs (p = 0.030 with it, 0.143 without); with a
public image there is none within a day (p = 1.0). In Folding@home the node effect survives the day
stratification and the removal of its worst node.

Concentration inside multi-node job types (`concentration.significant_nodes`): 8 nodes have excess failures
at p < 0.01 (≥ 20 jobs, ≥ 3 failures; 7 of them also below the Bonferroni threshold 0.01 / 409): 628
failures where their job types predicted 53.8. Folding@home tested alone also gives 8 nodes (5 after
Bonferroni) with 542 failures against 31.4 expected; 7 nodes are in both sets
(`significant_set_overlap`). The single most-failing node carries 52.8 % of the 689 Folding@home failures in
multi-node job types.

### 4. Quote (`results/quotes.json`)

```
$ python3 -m nodeledger quote --market nvidia-5090 --hours 1 --budget 70 --short
market      NVIDIA 5090 (nvidia-5090)
job         1.0 h, class non_fah, budget $70.00
listed      $0.5000/h  -> $0.5000 per attempt
evidence    900 comparable jobs, 219 failed (min 30)
job types   33; largest = 506 jobs (56 %), 173 of the failures (79 %)
failure     pooled 0.2439 | without the largest job type 0.1187 | median over 12 job types 0.0476
billing     failed attempts are paid for their run time on-chain; median failed attempt 0.259 h
independent retries   attempts 1.323  per completed job $0.5417 (bounds $0.5000-$0.6612)  129 jobs in budget
correlated retries    first-attempt failure 0.1187, same job fails again 0.607 -> attempts 1.302  per completed job $0.5390  129 jobs in budget
            if the first attempt fails, fix the job before resubmitting; an unchanged retry succeeds with probability 0.393
avoid (0, node evidence from non_fah jobs in all markets):
preferred hosts (2; >= 20 jobs here, shrunk failure rate below the market's):
  4sVesT…6j1m  jobs here 23  failed here 2
  CARwBo…7qYZ  jobs here 24  failed here 3
  $ nosana job post --api $NOSANA_API_KEY --market nvidia-5090 --host 4sVesT…6j1m --file job.json
  $ nosana job post --api $NOSANA_API_KEY --market nvidia-5090 --host CARwBo…7qYZ --file job.json
pinning     assign to one queued host (no exclude list); if none of these hosts is queued, post to the market without --host and budget the retries above
```

- Listed price = `usd_reward_per_hour × (1 + network_fee_percentage/100)` from `/api/markets`. A quote is
  shown only with ≥ 30 comparable jobs (20 of 48 markets).
- **Job types.** A market's record can be one customer's: in the 5090 market one private project made 506
  of the 900 comparable jobs and 173 of the 219 failures (79 %). The quote prints the pooled rate (0.2439),
  the rate without the largest job type (0.1187) and the median over job types with ≥ 10 jobs (0.0476).
- **Retries.** Two models, both labelled. *Independent*: every attempt fails at the pooled rate. *Correlated*:
  the first attempt fails at the rate without the largest job type; a retry of the same job fails at the
  measured after-failure rate (60.7 %, `retries.json` non_fah.after_failure). If fewer than 30 jobs remain
  without the largest job type, the pooled rate is used for the first attempt. A first failure is therefore
  treated as "fix the job", and the quote says so.
- **Billing.** On-chain, `finish` (and `end`) pay the node `get_reimbursement()` =
  `get_deposit(min(time_end − time_start, timeout))` and refund the rest of the deposit; `finish` only
  checks that the result hash is not null, not whether the job succeeded (nosana-programs
  `programs/nosana-jobs/src/state.rs` and `instructions/finish.rs`, `end.rs`, commit 79b6971). A failed
  attempt is therefore paid for its run time: *mid* (median observed failed-attempt duration) is the
  on-chain rule; *lower* (free) and *upper* (full length) remain as bounds. How the credit (API key) path
  settles internally was not inspected beyond this.
- **Hosts.** Avoid and preferred hosts are computed from jobs of the quote's class only (here non-F@h, all
  markets); for the 5090 non-F@h quote no host is flagged.

**Pinning.** Nosana can assign a job to one host, not exclude hosts. nosana-cli `src/cli/job/post/command.ts`
has `-h, --host <host>` ("Assign job to host within the market queue"); `action.ts` (lines 236–254, commit
035f105) passes `options.host` as `node` to `nosana.api.jobs.list` when `--api <api key>` is given (the
credit path, `POST /jobs/list`, whose request type in nosana-kit has `node?: string`) and to
`nosana.jobs.list` otherwise (wallet path). The on-chain `Assign` instruction removes the node from the
market queue, so the host must be idle and queued. The quote prints
`nosana job post --api $NOSANA_API_KEY --market <slug> --host <address> --file job.json` for the clean
hosts, and the market price plus retry budget as the fallback.

### Optional: Folding@home throughput per dollar (`results/fah_throughput.json`)

700 result documents from Nosana's IPFS gateway (`https://nosana.mypinata.cloud/ipfs/<ipfsResult>`),
of which 287 had exactly one GPU work unit with step timings; 238 had no step lines. Steps per second
are compared only within one Folding@home project. Example, project 18264: NVIDIA 4080 2.52 M steps per
dollar, 4070 2.38 M, 5080 2.25 M, 5070 2.12 M, 5090 1.41 M, 4090 1.24 M (median steps/s ÷ listed price). The report
has the full table.

## Limits

- Outcome is the ledger's `jobStatus`. Failed jobs with a private definition carry no exit code or error
  text, so failure causes are not separated.
- A job type is (project, image); private definitions collapse to (project, private).
- The job-type baseline is fitted on data that include each node's own jobs; a node that dominates a job
  type partly sets its own baseline.
- The Folding@home CI is wide because failures there sit on few nodes; the bootstrap resamples nodes.
- Only jobs listed under `state=COMPLETED` are collected, so long jobs still running at collection time
  are missing from the last window (see the last-window sensitivity above).
- Prices are the market list at collection time. Folding@home throughput uses the log's own timestamps.

## Layout

```
nodeledger/collect.py      public API paging (cursor), slimming, resumable chunks
nodeledger/db.py           SQLite ledger; refuses to shrink an existing ledger
nodeledger/score.py        job-type baseline, node observed/expected score, avoid list
nodeledger/backtest.py     time-split backtest, baselines, node-cluster bootstrap, calibration
nodeledger/attribution.py  CV logistic, mixed logistic, permutation test, concentration
nodeledger/quote.py        retry-aware quote, hosts to pin/avoid
nodeledger/fah.py          optional Folding@home throughput table
nodeledger/report.py       results/*.json -> docs/index.html (inline SVG, no scripts)
tests/                     offline tests on synthetic ledgers
```

MIT licensed.
