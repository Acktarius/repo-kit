#!/usr/bin/env python3
"""Validate docs/af.md, recompute Effective weight, regenerate the mermaid pieuvre.

Usage: af_av_check.py [--af docs/af.md] [--av docs/av.md] [--write] [--functions FP1,FC3]
Exit 1 on errors. Without --write nothing is modified. Stdlib only.
"""
import argparse, math, re, sys

START, END = "<!-- af-av:mermaid:start -->", "<!-- af-av:mermaid:end -->"
COLS = ["id", "type", "definition", "ai weight", "human weight", "effective weight", "depends on"]


def split_row(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_table(text, first_col):
    rows, header, inside = [], None, False
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            if inside:
                break
            continue
        cells = split_row(line)
        if header is None:
            if cells and cells[0].lower() == first_col:
                header = [c.lower() for c in cells]
                inside = True
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        rows.append(dict(zip(header, cells + [""] * (len(header) - len(cells)))))
    return header, rows


def ext_id(name):
    return "EXT_" + re.sub(r"\W", "_", name.strip())


def weight(v):
    v = v.strip()
    if not v:
        return None
    try:
        n = int(v)
    except ValueError:
        return "bad"
    return n if 1 <= n <= 5 else "bad"


def find_cycle(graph):
    color, stack = {}, []

    def dfs(n):
        color[n] = 1
        stack.append(n)
        for m in graph.get(n, []):
            if color.get(m) == 1:
                return stack[stack.index(m):] + [m]
            if m not in color:
                r = dfs(m)
                if r:
                    return r
        stack.pop()
        color[n] = 2
        return None

    for n in graph:
        if n not in color:
            r = dfs(n)
            if r:
                return r
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--af", default="docs/af.md")
    ap.add_argument("--av", default="docs/av.md")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--functions", default="", help="comma-separated IDs: print them with dependencies and dependents")
    a = ap.parse_args()
    text = open(a.af, encoding="utf-8").read()
    header, rows = parse_table(text, "id")
    errs, warns = [], []
    if not rows:
        print("ERROR: no function table found in", a.af)
        return 1
    missing = [c for c in COLS if c not in header]
    if missing:
        print("ERROR: missing columns:", ", ".join(missing))
        return 1

    ids = [r["id"] for r in rows]
    for i in set(ids):
        if ids.count(i) > 1:
            errs.append(f"duplicate ID {i}")
    idset = set(ids)
    graph, ext, eff = {}, set(), {}
    for r in rows:
        i = r["id"]
        ai, hu = weight(r["ai weight"]), weight(r["human weight"])
        if ai == "bad" or hu == "bad":
            errs.append(f"{i}: weight must be an integer 1-5")
            continue
        if ai is None and hu is None:
            errs.append(f"{i}: no weight")
            continue
        eff[i] = hu if hu is not None else ai
        r["effective weight"] = str(eff[i])
        if not r["definition"]:
            errs.append(f"{i}: empty definition")
        deps = [d.strip() for d in r["depends on"].split(",") if d.strip()]
        graph[i] = []
        for d in deps:
            if d.upper().startswith("EXT:"):
                ext.add(d[4:].strip())
            elif d in idset:
                graph[i].append(d)
            else:
                errs.append(f"{i}: depends on unknown ID {d}")
        if eff[i] == 5 and hu is None and not r.get("rationale", "").strip():
            errs.append(f"{i}: AI weight 5 needs a rationale")

    fives = [i for i, w in eff.items() if w == 5]
    cap = max(1, math.ceil(0.2 * len(rows)))
    if len(fives) > cap:
        warns.append(f"{len(fives)} functions weighted 5 (cap {cap}): {', '.join(fives)}")
    cyc = find_cycle(graph)
    if cyc:
        errs.append("dependency cycle: " + " -> ".join(cyc))
    used = {d for v in graph.values() for d in v}
    for r in rows:
        i = r["id"]
        if not r["depends on"].strip() and i not in used:
            warns.append(f"{i}: isolated (no dependencies, nobody depends on it)")

    try:
        av = open(a.av, encoding="utf-8").read()
    except FileNotFoundError:
        av = None
    if av:
        _, crit = parse_table(av, "id")
        for c in crit:
            if c["id"].startswith("C"):
                for f in [x.strip() for x in c.get("from function", "").split(",") if x.strip()]:
                    if f not in idset:
                        errs.append(f"{c['id']}: unknown function {f}")

    lines = ["flowchart LR"]
    for r in rows:
        label = f"{r['id']}: {r['definition']}"[:60].replace('"', "'")
        lines.append(f'  {r["id"]}["{label} (w{eff.get(r["id"], "?")})"]')
    for e in sorted(ext):
        lines.append(f'  EXT_{re.sub(r"\W", "_", e)}(("{e}"))')
    for r in rows:
        for d in [x.strip() for x in r["depends on"].split(",") if x.strip()]:
            t = "EXT_" + re.sub(r"\W", "_", d[4:].strip()) if d.upper().startswith("EXT:") else d
            lines.append(f"  {r['id']} --> {t}")
    block = f"{START}\n```mermaid\n" + "\n".join(lines) + f"\n```\n{END}"

    for w in warns:
        print("WARN:", w)
    for e in errs:
        print("ERROR:", e)
    if errs:
        return 1
    if a.functions:
        want = [x.strip() for x in a.functions.split(",") if x.strip()]
        unknown = [x for x in want if x not in idset]
        if unknown:
            print("ERROR: unknown function(s):", ", ".join(unknown))
            return 1
        rev = {i: [] for i in graph}
        for i, ds in graph.items():
            for d in ds:
                rev[d].append(i)
        rel = {x: "selected" for x in want}
        for x in want:
            for d in graph[x]:
                rel.setdefault(d, "depends-on")
            for d in rev[x]:
                rel.setdefault(d, "dependent")
        kind = {r["id"]: r["type"] for r in rows}
        print("ID\tType\tWeight\tRelation\tBlocks-on-conflict")
        for i in sorted(rel, key=lambda k: (-eff[k], k)):
            print(f"{i}\t{kind[i]}\t{eff[i]}\t{rel[i]}\t{'yes' if eff[i] >= 4 else 'no'}")

    if a.write:
        new = text
        if START in new and END in new:
            new = re.sub(re.escape(START) + r".*?" + re.escape(END), lambda m: block, new, flags=re.S)
        else:
            new = re.sub(r"```mermaid.*?```", lambda m: block, new, count=1, flags=re.S)
        lines_out = []
        for line in new.splitlines():
            if line.lstrip().startswith("|") and split_row(line)[0] in eff:
                cells = split_row(line)
                cells[header.index("effective weight")] = str(eff[cells[0]])
                line = "| " + " | ".join(cells) + " |"
            lines_out.append(line)
        open(a.af, "w", encoding="utf-8").write("\n".join(lines_out) + "\n")
        print("updated", a.af)
    print(f"OK: {len(rows)} functions, {len(fives)} weighted 5")
    return 0


if __name__ == "__main__":
    sys.exit(main())
