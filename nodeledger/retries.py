"""Are retries independent? Failure rate of a job given how the previous job of the same job type ended.

"Previous" = the most recent job of the same job type (project | image) that ENDED before this job
started, i.e. an outcome the poster could have seen. Split by whether that previous job ran on the
same node or on a different one.
"""
import bisect
from collections import defaultdict


def conditional_rates(jobs):
    by_w = defaultdict(list)
    for j in jobs:
        if j.get("te") is not None:
            by_w[j["workload"]].append(j)
    cells = defaultdict(lambda: [0, 0])  # key -> [failed, n]
    for js in by_w.values():
        ends = sorted(js, key=lambda j: (j["te"], j["id"]))
        te_list = [j["te"] for j in ends]
        for j in js:
            k = bisect.bisect_right(te_list, j["ts"]) - 1
            # skip a previous job that is this job itself (cannot happen: te > ts) or none
            if k < 0:
                cells["no_previous"][0] += j["y"]
                cells["no_previous"][1] += 1
                continue
            prev = ends[k]
            same = "same_node" if prev["node"] == j["node"] else "other_node"
            for key in (f"after_{'failure' if prev['y'] else 'success'}",
                        f"after_{'failure' if prev['y'] else 'success'}_{same}"):
                cells[key][0] += j["y"]
                cells[key][1] += 1
    out = {k: {"failed": v[0], "n": v[1], "rate": v[0] / v[1] if v[1] else None} for k, v in sorted(cells.items())}
    a, b = out.get("after_failure"), out.get("after_success")
    if a and b and b["rate"]:
        out["ratio_after_failure_vs_after_success"] = a["rate"] / b["rate"]
    return out


STRATA = {
    "all": lambda j: True,
    "fah": lambda j: j["fah"] == 1,
    "non_fah": lambda j: j["fah"] == 0,
    "non_fah_visible": lambda j: j["fah"] == 0 and j["private"] == 0,
    "non_fah_private": lambda j: j["fah"] == 0 and j["private"] == 1,
}


def run(jobs):
    res = {"definition": "previous = latest job of the same job type (project | image) with timeEnd <= this job's "
                         "timeStart; same_node / other_node = where that previous job ran"}
    for name, pick in STRATA.items():
        res[name] = conditional_rates([j for j in jobs if pick(j)])
    return res
