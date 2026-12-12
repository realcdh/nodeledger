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
`limit` is capped at 50. Some job definitions embed commands of ~0.9 MB; strings longer than 256
characters inside a definition are stored as `{sha256, len}`, and container logs are never stored.

## Results (window 2026-11-12 19:00 → 2026-12-12 19:00 UTC)

Data (`results/collect_summary.json`): 66,588 completed jobs in 30 days from 1,345 pages; 65,384 have
outcome success or failed (2,615 failed). 55,431 jobs ran the Folding@home image
(`lscr.io/linuxserver/foldingathome:8.4.9`, 749 failed); 9,953 ran everything else (1,866 failed).
424 nodes, 33 markets, 153 projects, 196 job types (project | image).

### 1. Backtest (`results/backtest.json`)

Five non-overlapping 4-day test windows starting 2026-11-22, -26, -30, 12-04, 12-08. Each split fits on
jobs that *ended* before it and scores jobs that *start* in the next window. AUC with 95 % CI from a
bootstrap that resamples nodes (1,000 reps).

| stratum (test jobs / failed) | node score | job-type baseline | ① market average | ② node's previous job | random |
|---|---|---|---|---|---|
| all (45,800 / 1,417) | **0.931** [0.887, 0.959] | 0.887 [0.843, 0.919] | 0.793 [0.731, 0.840] | 0.716 [0.625, 0.795] | 0.508 |
| Folding@home (40,946 / 501) | **0.859** [0.631, 0.946] | 0.770 [0.535, 0.869] | 0.704 [0.529, 0.800] | 0.760 [0.494, 0.891] | 0.492 |
| everything else (4,854 / 916) | **0.860** [0.822, 0.890] | 0.856 [0.817, 0.887] | 0.762 [0.699, 0.810] | 0.664 [0.615, 0.710] | 0.514 |

Paired differences (node score minus baseline, 95 % CI):

| stratum | vs ① market average | vs ② previous job | vs job-type baseline |
|---|---|---|---|
| all | +0.100 … +0.179 | +0.151 … +0.296 | +0.020 … +0.065 |
| Folding@home | +0.054 … +0.251 | +0.005 … +0.303 | +0.061 … +0.131 |
| everything else | +0.060 … +0.147 | +0.155 … +0.239 | −0.008 … +0.019 |

Brier score, node score vs market average: 0.0181 vs 0.0236 (all), 0.0071 vs 0.0128 (Folding@home),
0.1105 vs 0.1143 (everything else).

What this says: the node score beats both required baselines in every stratum. Outside Folding@home it
is no better than knowing the job type, so for a builder's own container the useful signal is the job
type's own history; inside Folding@home the node record adds clearly over the job type.

Avoid list out of sample (nodes flagged at each split with ≥ 20 jobs, ≥ 3 failures and one-sided Poisson
p < 0.01 for excess failures): next-window failure rate on flagged nodes 20.0 % vs 2.44 % on the rest
(all jobs; the flagged nodes carried 23.9 % of test failures). Folding@home: 20.4 % vs 0.49 % (61.1 % of
failures). Everything else: 16.5 % vs 18.97 % — the avoid list does not help there.

### 2. Node or job? (`results/attribution.json`)

| stratum | latent variance share, mixed logistic: node / job type / market / residual | held-out pseudo-R², unique to node / unique to job type | within-job-type permutation (999) |
|---|---|---|---|
| all | 14.8 % / 56.2 % / 1.5 % / 27.5 % | 0.176 / 0.131 | 146 strata, p = 0.001 |
| Folding@home | 56.8 % / 1.8 % / 0.4 % / 41.1 % | 0.442 / −0.001 | 16 strata, p = 0.001 |
| everything else | 10.9 % / 52.7 % / 2.6 % / 33.9 % | 0.039 / 0.140 | 130 strata, p = 0.001 |

Mixed logistic = statsmodels `BinomialBayesMixedGLM` (variational Bayes) with random intercepts for node,
job type and market; residual is π²/3 on the logit scale. Pseudo-R² comes from 5-fold cross-validated L2
logistic regressions on one-hot features. The permutation test shuffles outcomes among the jobs of each
job type × market stratum that ran on at least two nodes; the observed node-heterogeneity statistic was
11,397 against a null mean of 1,303 (all jobs).

Concentration inside multi-node job types: 8 nodes have significant excess failures (≥ 20 jobs, ≥ 3
failures, Poisson p < 0.01): 628 failures where their job types predicted 53.8. In Folding@home those
8 nodes carry 542 failures against 31.4 expected, and the single node with the most failures carries
52.8 % of the 689 Folding@home failures in multi-node job types.

### 3. Quote (`results/quotes.json`)

```
$ python3 -m nodeledger quote --market nvidia-5090 --hours 1 --budget 70
listed      $0.5000/h  -> $0.5000 per attempt
evidence    900 comparable jobs, 219 failed (min 30)
failure     0.2439  -> expected attempts 1.323
median failed-attempt duration 0.259 h
per completed job  lower $0.5000  mid $0.5417  upper $0.6612
completed jobs in budget (mid)  129
```

The listed price is `usd_reward_per_hour × (1 + network_fee_percentage/100)` from `/api/markets`. The
failure rate is for comparable jobs in that market (default class: not Folding@home), smoothed, and the
quote is shown only with ≥ 30 comparable jobs (20 of 48 markets qualify). Whether a failed attempt is
billed is not modelled: *lower* bills nothing, *mid* bills the median observed failed-job duration,
*upper* bills the full length. The quote also lists hosts to avoid with their job counts, failures and
expected failures, and hosts with a clean record in that market (≥ 20 jobs there, shrunk failure rate
below the market's) — both in-sample.

**Pinning.** Nosana supports assigning a job to one host, not excluding hosts:
`nosana job post --market <slug> --host <address>` (nosana-cli `src/cli/job/post/command.ts`,
"Assign job to host within the market queue"; nosana-kit `jobs.assign({market, node, …})`; the on-chain
`Assign` instruction removes that node from the market queue, so the host must be idle and queued).
NodeLedger therefore prints `--host` commands for the clean hosts, and the market price plus retry budget
as the fallback when none of them is queued.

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
