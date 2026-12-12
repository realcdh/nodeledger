"""Render results/*.json into one static HTML page with inline SVG (no scripts, works from file://)."""
import html
import json
import os

INK = "#1f2328"
MUTED = "#6e7781"
GRID = "#d0d7de"
ACCENT = "#0969da"
WARM = "#bc4c00"
NAMES = {"node_score": "node score (job-type controlled)", "job_baseline": "job-type baseline (no node info)",
         "market_avg": "baseline 1: market average", "node_prev": "baseline 2: node's last outcome before split",
         "node_prev_online": "node's latest outcome (online)",
         "node_rate_raw": "node rate, no job-type control", "random": "random"}
STRATA = {"all": "all jobs", "fah": "Folding@home image", "non_fah": "everything else",
          "non_fah_visible": "everything else, public image", "non_fah_private": "everything else, private definition"}
SK = ("all", "non_fah", "non_fah_visible", "non_fah_private", "fah")


def esc(x):
    return html.escape(str(x))


def f3(x):
    return "–" if x is None else f"{x:.3f}"


def pct(x, d=1):
    return "–" if x is None else f"{100 * x:.{d}f} %"


def money(x):
    return "–" if x is None else f"${x:.4f}"


def table(head, rows, cls=""):
    h = "".join(f"<th>{esc(c)}</th>" for c in head)
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<table class="{cls}"><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table>'


def auc_chart(block, title):
    """Dot + 95 % CI whisker per scorer on an AUC axis 0.4-1.0."""
    order = ["node_score", "job_baseline", "node_rate_raw", "market_avg", "node_prev", "node_prev_online", "random"]
    auc = block.get("auc") or {}
    ci = block.get("auc_ci95") or {}
    W, L, R, rowh, top = 640, 250, 30, 26, 34
    H = top + rowh * len(order) + 30
    lo, hi = 0.4, 1.0
    x = lambda v: L + (W - L - R) * (min(hi, max(lo, v)) - lo) / (hi - lo)
    s = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="{esc(title)}">',
         f'<text x="0" y="16" font-weight="600" fill="{INK}">{esc(title)}</text>',
         f'<text x="0" y="30" font-size="11" fill="{MUTED}">n = {block.get("n")} jobs, {block.get("failed")} failed; whiskers = node-cluster bootstrap 95 % CI</text>']
    for t in (0.5, 0.6, 0.7, 0.8, 0.9, 1.0):
        s.append(f'<line x1="{x(t):.1f}" x2="{x(t):.1f}" y1="{top}" y2="{H - 24}" stroke="{GRID}" stroke-width="1"/>')
        s.append(f'<text x="{x(t):.1f}" y="{H - 8}" font-size="11" text-anchor="middle" fill="{MUTED}">{t:.1f}</text>')
    for i, k in enumerate(order):
        if auc.get(k) is None:
            continue
        y = top + rowh * i + rowh / 2
        col = ACCENT if k == "node_score" else (WARM if k in ("market_avg", "node_prev") else MUTED)
        s.append(f'<text x="{L - 8}" y="{y + 4:.1f}" font-size="12" text-anchor="end" fill="{INK}">{esc(NAMES[k])}</text>')
        if ci.get(k):
            s.append(f'<line x1="{x(ci[k][0]):.1f}" x2="{x(ci[k][1]):.1f}" y1="{y:.1f}" y2="{y:.1f}" stroke="{col}" stroke-width="2"/>')
        s.append(f'<circle cx="{x(auc[k]):.1f}" cy="{y:.1f}" r="4.5" fill="{col}"/>')
        s.append(f'<text x="{min(W - 2, x(auc[k]) + 8):.1f}" y="{y - 6:.1f}" font-size="11" fill="{col}">{auc[k]:.3f}</text>')
    s.append("</svg>")
    return "".join(s)


def calib_chart(block, title):
    cal = block.get("calibration") or {}
    W, H, P = 320, 300, 40
    pts = [p for k in cal for p in cal[k]]
    if not pts:
        return ""
    mx = max(0.05, max(max(p["pred"], p["obs"]) for p in pts))
    mx = min(1.0, mx * 1.05)
    sx = lambda v: P + (W - P - 10) * v / mx
    sy = lambda v: H - P - (H - P - 20) * v / mx
    s = [f'<svg viewBox="0 0 {W} {H}" width="100%" style="max-width:360px" role="img" aria-label="{esc(title)}">',
         f'<text x="0" y="14" font-weight="600" font-size="13" fill="{INK}">{esc(title)}</text>',
         f'<line x1="{sx(0)}" y1="{sy(0)}" x2="{sx(mx)}" y2="{sy(mx)}" stroke="{GRID}" stroke-dasharray="4 3"/>',
         f'<line x1="{sx(0)}" y1="{sy(0)}" x2="{sx(mx)}" y2="{sy(0)}" stroke="{MUTED}"/>',
         f'<line x1="{sx(0)}" y1="{sy(0)}" x2="{sx(0)}" y2="{sy(mx)}" stroke="{MUTED}"/>',
         f'<text x="{(W + P) / 2}" y="{H - 8}" font-size="11" text-anchor="middle" fill="{MUTED}">predicted failure probability (decile mean)</text>',
         f'<text x="12" y="{(H - P) / 2}" font-size="11" text-anchor="middle" fill="{MUTED}" transform="rotate(-90 12 {(H - P) / 2})">observed failure rate</text>',
         f'<text x="{sx(mx)}" y="{sy(0) + 14}" font-size="10" text-anchor="end" fill="{MUTED}">{mx:.2f}</text>',
         f'<text x="{sx(0) - 4}" y="{sy(mx) + 4}" font-size="10" text-anchor="end" fill="{MUTED}">{mx:.2f}</text>']
    for k, col in (("market_avg", WARM), ("node_score", ACCENT)):
        ps = cal.get(k) or []
        if ps:
            s.append(f'<polyline fill="none" stroke="{col}" stroke-width="1.5" points="' +
                     " ".join(f"{sx(p['pred']):.1f},{sy(p['obs']):.1f}" for p in ps) + '"/>')
            s += [f'<circle cx="{sx(p["pred"]):.1f}" cy="{sy(p["obs"]):.1f}" r="3" fill="{col}"/>' for p in ps]
    s.append(f'<text x="{P + 6}" y="34" font-size="11" fill="{ACCENT}">node score</text>')
    s.append(f'<text x="{P + 6}" y="48" font-size="11" fill="{WARM}">market average</text>')
    s.append("</svg>")
    return "".join(s)


def lorenz_chart(conc, title):
    pts = conc.get("lorenz_failures") or []
    if not pts:
        return ""
    W, H, P = 360, 260, 40
    n = max(p["nodes"] for p in pts)
    sx = lambda v: P + (W - P - 10) * v
    sy = lambda v: H - P - (H - P - 24) * v
    s = [f'<svg viewBox="0 0 {W} {H}" width="100%" style="max-width:380px" role="img" aria-label="{esc(title)}">',
         f'<text x="0" y="14" font-weight="600" font-size="13" fill="{INK}">{esc(title)}</text>',
         f'<line x1="{sx(0)}" y1="{sy(0)}" x2="{sx(1)}" y2="{sy(1)}" stroke="{GRID}" stroke-dasharray="4 3"/>',
         f'<line x1="{sx(0)}" y1="{sy(0)}" x2="{sx(1)}" y2="{sy(0)}" stroke="{MUTED}"/>',
         f'<line x1="{sx(0)}" y1="{sy(0)}" x2="{sx(0)}" y2="{sy(1)}" stroke="{MUTED}"/>',
         f'<text x="{(W + P) / 2}" y="{H - 8}" font-size="11" text-anchor="middle" fill="{MUTED}">share of the {n} nodes (most failures first)</text>',
         f'<text x="12" y="{(H - P) / 2}" font-size="11" text-anchor="middle" fill="{MUTED}" transform="rotate(-90 12 {(H - P) / 2})">share of failures</text>']
    line = [(0.0, 0.0)] + [(p["node_share"], p["failure_share"]) for p in pts]
    s.append(f'<polyline fill="none" stroke="{ACCENT}" stroke-width="2" points="' +
             " ".join(f"{sx(a):.1f},{sy(b):.1f}" for a, b in line) + '"/>')
    for p in pts:
        if p["nodes"] in (1, 5, 20):
            s.append(f'<circle cx="{sx(p["node_share"]):.1f}" cy="{sy(p["failure_share"]):.1f}" r="3" fill="{ACCENT}"/>')
            s.append(f'<text x="{sx(p["node_share"]) + 6:.1f}" y="{sy(p["failure_share"]) + 12:.1f}" font-size="10" fill="{INK}">'
                     f'{p["nodes"]} node{"s" if p["nodes"] > 1 else ""}: {100 * p["failure_share"]:.0f} %</text>')
    s.append("</svg>")
    return "".join(s)


def variance_bar(ml, title):
    sh = (ml or {}).get("latent_variance_share")
    if not sh:
        return ""
    W, H = 640, 70
    parts = [("node", ACCENT), ("workload", WARM), ("market", "#8250df"), ("residual(pi^2/3)", GRID)]
    s = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="{esc(title)}">',
         f'<text x="0" y="14" font-weight="600" font-size="13" fill="{INK}">{esc(title)}</text>']
    x0 = 0.0
    for k, col in parts:
        w = W * sh.get(k, 0)
        s.append(f'<rect x="{x0:.1f}" y="22" width="{w:.1f}" height="22" fill="{col}"/>')
        if w > 60:
            lab = "residual" if k.startswith("residual") else ("job type" if k == "workload" else k)
            s.append(f'<text x="{x0 + 4:.1f}" y="60" font-size="11" fill="{INK}">{lab} {100 * sh[k]:.0f} %</text>')
        x0 += w
    s.append("</svg>")
    return "".join(s)


def render(res_dir, out_path):
    def J(n):
        p = os.path.join(res_dir, n)
        if not os.path.exists(p):
            return {}
        with open(p) as f:
            return json.load(f)

    cs, bt, at, qs, fah, rt = (J("collect_summary.json"), J("backtest.json"), J("attribution.json"), J("quotes.json"),
                              J("fah_throughput.json"), J("retries.json"))
    parts = []
    parts.append(f"""<h1>NodeLedger — node history and retry-aware quotes from Nosana's public job ledger</h1>
<p class="lede">Nosana publishes every job it runs: market, host node, start and end time, and outcome. Centralized clouds do not publish
per-provider history, so this kind of placement tool is possible here and not there. Everything below is computed by the code in this
repository from the public dashboard API, without a login or a wallet.</p>""")
    if cs:
        parts.append("<h2>Data</h2>")
        parts.append(table(["item", "value"], [
            ["window (UTC, by job start)", f"{esc(cs['window_utc'][0])} → {esc(cs['window_utc'][1])} ({cs['days']} days)"],
            ["jobs the API lists under state=COMPLETED (all jobStatus values)", f"{cs['jobs_in_window_all_statuses']:,}"],
            ["jobs with outcome success / failed", f"{cs['jobs_decided']:,} ({cs['failed']:,} failed)"],
            ["Folding@home image / everything else", f"{cs['fah_jobs']:,} ({cs['fah_failed']} failed) / {cs['non_fah_jobs']:,} ({cs['non_fah_failed']} failed)"],
            ["nodes · markets seen · projects · workloads (project | image)", f"{cs['nodes']} · {cs['markets_seen']} · {cs['projects']} · {cs['workloads']}"],
            ["API pages fetched", f"{cs['chunks']['pages']:,} in {cs['chunks']['done']} day-chunks"],
        ]))
        if cs.get("non_fah_private_jobs") is not None:
            parts.append(f'<p class="note">Outside Folding@home, {cs["non_fah_private_jobs"]:,} of {cs["non_fah_jobs"]:,} jobs '
                         f'({cs["non_fah_private_failed"]:,} of {cs["non_fah_failed"]:,} failures) have a private definition: their job type '
                         f'is (project, private), i.e. the project, not a container image. {cs["non_fah_visible_jobs"]:,} jobs '
                         f'({cs["non_fah_visible_failed"]:,} failed) show their image; they form the "public image" stratum.</p>')
        parts.append(f'<p class="note">Status counts in window: {esc(json.dumps(cs["status_counts"]))}. Only success and failed are scored.</p>')
    if bt:
        parts.append("<h2>1 · Does yesterday's ledger predict today's failures?</h2>")
        d = bt.get("design", {})
        parts.append(f"<p>Time-split backtest: each split fits on jobs that <em>ended</em> before it and scores jobs that start in the next "
                     f"{d.get('step_days')} days ({len(d.get('splits_utc', []))} non-overlapping test windows, pooled). "
                     "AUC = probability that a failed job is ranked above a successful one.</p>")
        for k in ("all", "non_fah", "non_fah_visible", "fah"):
            if bt.get(k, {}).get("auc"):
                parts.append(auc_chart(bt[k], f"AUC — {STRATA[k]}"))
        rows = []
        for k in SK:
            b = bt.get(k, {})
            if not b.get("auc"):
                continue
            dci = b.get("auc_diff_ci95", {})
            fmt = lambda c: "–" if not c else f"[{c[0]:+.3f}, {c[1]:+.3f}]"
            rows.append([STRATA[k], f"{b['n']:,} / {b['failed']}",
                         fmt(dci.get("node_score - market_avg")), fmt(dci.get("node_score - node_prev")),
                         fmt(dci.get("node_score - node_prev_online")),
                         fmt(dci.get("node_score - job_baseline")), fmt(dci.get("node_score - node_rate_raw")),
                         f"{f3(b['brier']['node_score'])} / {f3(b['brier']['market_avg'])}"])
        parts.append(table(["stratum", "test jobs / failed", "Δ AUC vs market avg (95 % CI)", "Δ vs last outcome before split",
                            "Δ vs latest outcome (online)", "Δ vs job-type baseline", "Δ vs naive node rate", "Brier node / market"], rows))
        parts.append('<p class="note">All scores except the online baseline are frozen at the split for the 4-day window.</p>')
        sx = bt.get("fah_without_top_failure_node")
        if sx and sx.get("auc"):
            parts.append(f"<p>Folding@home without its single most-failing node ({sx['dropped_fah_failed']} failures in "
                         f"{sx['dropped_fah_jobs']} jobs): {sx['n']:,} test jobs, {sx['failed']} failed; AUC node score "
                         f"{f3(sx['auc']['node_score'])}, job-type baseline {f3(sx['auc']['job_baseline'])}, market average {f3(sx['auc']['market_avg'])}.</p>")
        lw = bt.get("last_window_sensitivity")
        if lw:
            parts.append(f"<p class=\"note\">Last-window sensitivity (drop its last day, where unfinished long jobs are missing): all-jobs AUC "
                         f"node score {f3(lw['full_all']['auc']['node_score'])} → {f3(lw['cut_all']['auc']['node_score'])}, "
                         f"failure rate {pct(lw['full_all']['rate'], 2)} → {pct(lw['cut_all']['rate'], 2)}; pooled AUC with the cut "
                         f"{f3(lw['pooled_with_cut_all']['auc']['node_score'])}.</p>")
        cal = [calib_chart(bt[k], f"Calibration — {STRATA[k]}") for k in ("all", "non_fah") if bt.get(k, {}).get("calibration")]
        parts.append('<div class="row">' + "".join(cal) + "</div>")
        rows = []
        for k in SK:
            a = bt.get(k, {}).get("avoid_rule")
            if a:
                ci = (a.get("bootstrap") or {}).get("rate_diff_ci95")
                rows.append([STRATA[k], f"{a['jobs_on_flagged']} / {a['failed_on_flagged']}", pct(a["rate_flagged"]),
                             pct(a["rate_unflagged"], 2), "–" if not ci else f"[{100 * ci[0]:+.1f}, {100 * ci[1]:+.1f}] pp",
                             pct(a["share_of_failures_on_flagged"])])
        if rows:
            parts.append("<h3>Avoid list, out of sample</h3><p>At each split, nodes with ≥ 20 jobs, ≥ 3 failures and a one-sided Poisson "
                         "p &lt; 0.01 for excess failures over their job types are flagged; the table shows what happened to the next window's jobs on them.</p>")
            parts.append(table(["stratum", "test jobs / failed on flagged nodes", "failure rate on flagged", "on the rest",
                                "difference, node-bootstrap 95 % CI", "share of test failures on flagged nodes"], rows))
    if rt:
        parts.append("<h2>Are retries independent?</h2>")
        parts.append(f"<p>{esc(rt.get('definition', ''))}.</p>")
        rows = []
        for k in SK:
            r = rt.get(k) or {}
            g = lambda key: r.get(key) or {}
            cell = lambda key: "–" if not g(key).get("n") else f"{pct(g(key)['rate'])} ({g(key)['failed']:,}/{g(key)['n']:,})"
            rows.append([STRATA[k], cell("after_failure"), cell("after_failure_same_node"), cell("after_failure_other_node"),
                         cell("after_success")])
        parts.append(table(["stratum", "after a failure", "… on the same node", "… on another node", "after a success"], rows))
    sr = J("stop_rule.json")
    if sr:
        rows = []
        for k in ("non_fah", "non_fah_visible", "non_fah_private", "fah"):
            x = sr.get(k)
            if not x:
                continue
            fb, rf, s = x["failed_billed"], x["repeat_failures"], x["stop_rule"]
            fa, top = s["failed_avoided"], s.get("top1_job_type") or {}
            rows.append([STRATA[k], f"{x['failed']:,} ({fb['billed_hours']:,.0f} h, ${fb['usd']:,.0f})",
                         f"{rf['jobs']:,} = {pct(rf['share_of_failures'])} ({rf['billed_hours']:,.0f} h, ${rf['usd']:,.0f})",
                         f"{fa['jobs']:,} ({fa['billed_hours']:,.0f} h, ${fa['usd']:,.0f} = {pct(s['share_of_failed_usd_avoided'])})",
                         f"{s['successes_forgone']['jobs']:,}", pct(top.get("share_of_usd")) if k != "fah" else "–"])
        parts.append("<h3>What repeat failures cost</h3><p>Repeat failure = a failed job whose previous job of the same type "
                     "also failed. Billed = min(run time, timeout) × listed $/h. Stop rule = hold a job type once a failure is "
                     "visible, resume after a visible success (past data only).</p>")
        parts.append(table(["stratum", "failures (billed)", "repeat failures (billed)", "stop rule: failures avoided",
                            "successes held back", "largest job type's share of avoided $"], rows))
    if at:
        parts.append("<h2>2 · Node or job?</h2>")
        parts.append("<p>A job type is the pair (project, container image) inside a market; jobs whose definition is private count as "
                     "(project, private). Node effects are only meaningful where the same job type ran on several nodes.</p>")
        for k in SK:
            b = at.get(k, {})
            ml = b.get("mixed_logit") or {}
            if ml.get("latent_variance_share"):
                lv = ml.get("levels", {})
                parts.append(variance_bar(ml, f"Mixed logistic, latent variance — {STRATA[k]} (n = {b['n']:,}, {b['failed']} failed; "
                                              f"levels: {lv.get('node')} nodes, {lv.get('workload')} job types, {lv.get('market')} markets)"))
                if ml.get("note"):
                    parts.append(f'<p class="note">{esc(ml["note"])}.</p>')
        rows = []
        for k in SK:
            b = at.get(k, {})
            cv, pm, cc = b.get("cv_logistic"), b.get("permutation"), b.get("concentration")
            pd_ = b.get("permutation_by_day") or {}
            if not cv:
                continue
            r2 = cv["heldout_pseudo_r2"]
            rows.append([STRATA[k], f3(r2["market"]), f3(r2["market+workload"]), f3(r2["market+node"]), f3(r2["market+workload+node"]),
                         f3(cv["unique_node"]), f3(cv["unique_workload"]),
                         f"{pm.get('strata')} strata, p = {pm.get('p_value'):.3g}" if pm.get("p_value") is not None else "–",
                         f"{pd_.get('strata')} strata, p = {pd_.get('p_value'):.3g}" if pd_.get("p_value") is not None else "–",
                         f"{cc['significant_nodes']['count']} ({cc['significant_nodes']['count_bonferroni']} after Bonferroni): "
                         f"{cc['significant_nodes']['failed']} failed vs {cc['significant_nodes']['expected']:.1f} expected"])
        parts.append(table(["stratum", "R² market", "+ job type", "+ node", "+ both", "unique node", "unique job type",
                            "permutation in job type × market", "… × UTC day", "nodes with excess failures (p &lt; 0.01)"], rows))
        rows = []
        for k in ("non_fah", "non_fah_visible", "fah"):
            lo = (at.get(k) or {}).get("without_top_failure_node")
            if lo:
                sh = (lo.get("mixed_logit") or {}).get("latent_variance_share") or {}
                rows.append([STRATA[k], f"{lo['dropped_failed']} / {lo['dropped_jobs']}", f"{lo['n']:,} / {lo['failed']:,}",
                             f"p = {lo['permutation']['p_value']:.3g}" if lo["permutation"].get("p_value") is not None else "–",
                             f"p = {lo['permutation_by_day']['p_value']:.3g}" if lo["permutation_by_day"].get("p_value") is not None else "–",
                             pct(sh.get("node")), pct(sh.get("workload"))])
        if rows:
            parts.append("<h3>Without the node with the largest excess failures</h3>")
            parts.append(table(["stratum", "dropped node: failed / jobs", "remaining jobs / failed", "permutation (job type × market)",
                                "… × day", "node variance share", "job-type variance share"], rows))
        ov = at.get("significant_set_overlap")
        if ov:
            parts.append(f'<p class="note">Nodes with excess failures: {ov["all"]} in all jobs, {ov["fah"]} in Folding@home alone, '
                         f'{ov["both"]} in both.</p>')
        parts.append('<p class="note">R² = held-out McFadden pseudo-R² from 5-fold cross-validated L2 logistic regression on one-hot market, '
                     'job type and node. Permutation: failures shuffled within each multi-node (job type × market) stratum, or (job type × market × UTC day), 999 times; Bonferroni threshold = 0.01 / nodes tested.</p>')
        cc = at.get("all", {}).get("concentration")
        if cc:
            parts.append('<div class="row">' + lorenz_chart(cc, "Failures over nodes (multi-node job types)") + "</div>")
    if (qs.get("markets") or {}).get("rows"):
        parts.append("<h2>3 · Quote: what does a completed job cost?</h2>")
        parts.append(f"<p>One-hour job, budget ${qs['budget_usd']:.0f} (the organizer's credit), workload class "
                     f"<code>{esc(qs['class'])}</code>, markets with at least {qs['min_jobs']} comparable jobs. "
                     "On-chain, a finished job pays the node for its run time whatever the result, so each failed attempt is billed for the "
                     "median observed failed-job duration (mid); upper bills the full hour. The correlated column uses the rate without the "
                     "market's largest job type for the first attempt and the measured after-failure rate for retries. "
                     "A market's rate here reflects the job types that happened to run there; section 2 shows that outside Folding@home most of the "
                     "variation follows the job type, so read the rate as the retry budget for comparable jobs, not as a grade of the market.</p>")
        rows = [[esc(r["market"]), money(r["listed_usd_per_hour"]), f"{r['evidence_jobs']} / {r['evidence_failed']}",
                 r["job_types"], pct(r["largest_job_type_share_of_failures"], 0), pct(r["failure_rate"]),
                 pct(r["p_first_correlated"]) + ("" if r.get("p_first_source") != "pooled" else " (pooled)"), money(r["cost_mid"]), money(r["cost_mid_correlated"]),
                 r["completed_jobs_in_budget_mid"], r["avoid_hosts"]]
                for r in qs["markets"]["rows"] if r["cost_mid"] is not None]
        parts.append(table(["market", "listed $/h", "jobs / failed", "job types", "largest job type's share of failures",
                            "pooled failure rate", "first attempt, correlated model", "per completed job, independent (mid)",
                            "… correlated (mid)", "completed jobs in $70", "hosts to avoid (same class)"], rows))
        ex = qs.get("example")
        if ex:
            from .quote import render as qrender
            parts.append(f"<h3>CLI example</h3><pre>$ python3 -m nodeledger quote --market {esc(ex['market']['slug'])} --hours 1 --budget 70 --short\n"
                         f"{esc(qrender(ex, short=True))}</pre>")
    if fah.get("rows"):
        parts.append("<h2>Folding@home throughput per dollar (separate table)</h2>")
        parts.append(f"<p>{esc(fah.get('method', ''))}</p>")
        parts.append(table(["project", "market", "work units", "nodes", "median steps/s", "listed $/h", "steps per $ (millions)"],
                           [[r["fah_project"], esc(r["market"]), r["units"], r["nodes"], f"{r['steps_per_s']:.0f}",
                             money(r["usd_h"]), f"{r['msteps_per_usd']:.2f}"] for r in fah["rows"]]))
    parts.append("<h2>Limits</h2><ul>" + "".join(f"<li>{esc(x)}</li>" for x in [
        "Outcome = the ledger's jobStatus. Failed jobs with a private definition carry no exit code or error text, so causes are not separated.",
        "The job baseline is fitted on data that include the node's own jobs; a node that dominates a job type partly sets its own baseline.",
        "Billing follows the on-chain finish/end rule (run time); how the credit (API key) path settles was not inspected beyond it.",
        "A pinned host must be idle in the market queue when the job is posted; the CLI has no exclude list.",
        "Mixed-logistic variance components are variational point estimates without intervals.",
        "Prices are the market list at collection time; they change.",
    ]) + "</ul>")
    css = f"""body{{font:15px/1.5 -apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;color:{INK};max-width:980px;margin:32px auto;padding:0 16px}}
h1{{font-size:24px}} h2{{font-size:19px;margin-top:36px;border-bottom:1px solid {GRID};padding-bottom:4px}} h3{{font-size:15px}}
table{{border-collapse:collapse;margin:10px 0;font-size:13px;width:100%}} th,td{{border:1px solid {GRID};padding:4px 6px;text-align:left;vertical-align:top}}
th{{background:#f6f8fa}} .note{{color:{MUTED};font-size:12px}} .lede{{font-size:16px}} pre{{background:#f6f8fa;padding:10px;overflow-x:auto;font-size:12px}}
.row{{display:flex;flex-wrap:wrap;gap:24px}} svg{{display:block;margin:10px 0;font-family:inherit;max-width:680px}}"""
    doc = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           f"<title>NodeLedger results</title><style>{css}</style></head><body>{''.join(parts)}"
           f'<p class="note">Generated from results/*.json by <code>python3 -m nodeledger report</code>.</p></body></html>\n')
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w") as f:
        f.write(doc)
