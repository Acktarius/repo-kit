#!/usr/bin/env python3
"""Validate docs/af.md and docs/av.md; optionally refresh derived AF fields.

Usage:
  af_av_check.py [--af docs/af.md] [--av docs/av.md] [--write] [--functions FP1,FC3]

Exit 1 on errors. Without --write nothing is modified. Stdlib only.

Edge direction: A --> B means A depends on B.
--functions walks transitive dependencies and transitive dependents separately.
Critical-gate marks structural exposure to a weight 4-5 function; it is not a
finding that a solution hurts that function.
"""
from __future__ import annotations

import argparse
import math
import re
import sys
from collections import deque
from pathlib import Path

START, END = "<!-- af-av:mermaid:start -->", "<!-- af-av:mermaid:end -->"
AF_COLS = [
    "id",
    "type",
    "definition",
    "ai weight",
    "human weight",
    "effective weight",
    "depends on",
]
FUNC_ID = re.compile(r"^(FP|FC)[1-9][0-9]*$")
CRIT_ID = re.compile(r"^C[1-9][0-9]*$")
SCORE_RE = re.compile(r"^(?P<n>[1-5])(?:\s*\(proposed\))?$", re.I)
UNKNOWN_SCORE = {"", "?", "unknown", "tbd", "-", "—", "n/a"}
INCOMPLETE_TOTAL = {"", "?", "unknown", "incomplete", "tbd", "-", "—", "n/a"}


def split_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def is_separator(cells: list[str]) -> bool:
    return bool(cells) and set("".join(cells)) <= set("-: ")


def parse_tables(text: str) -> list[tuple[list[str], list[dict[str, str]], list[int]]]:
    """Return (header, rows, line numbers) for every markdown table."""
    tables: list[tuple[list[str], list[dict[str, str]], list[int]]] = []
    header: list[str] | None = None
    rows: list[dict[str, str]] = []
    lines: list[int] = []
    raw_rows: list[list[str]] = []

    def flush() -> None:
        nonlocal header, rows, lines, raw_rows
        if header is not None:
            tables.append((header, rows, lines))
        header, rows, lines, raw_rows = None, [], [], []

    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.lstrip().startswith("|"):
            flush()
            continue
        cells = split_row(line)
        if header is None:
            header = [c.lower() for c in cells]
            continue
        if is_separator(cells):
            continue
        raw_rows.append(cells)
        row = {h: "" for h in header}
        for i, h in enumerate(header):
            if i < len(cells):
                row[h] = cells[i]
        row["_ncells"] = str(len(cells))
        row["_line"] = str(lineno)
        rows.append(row)
        lines.append(lineno)
    flush()
    return tables


def find_table(
    tables: list[tuple[list[str], list[dict[str, str]], list[int]]], first_col: str
) -> tuple[list[str], list[dict[str, str]], list[int]] | None:
    for header, rows, lines in tables:
        if header and header[0] == first_col:
            return header, rows, lines
    return None


def ext_node(name: str) -> str:
    return "EXT_" + re.sub(r"\W", "_", name.strip())


def parse_weight(value: str) -> int | None | str:
    value = value.strip()
    if not value:
        return None
    try:
        n = int(value)
    except ValueError:
        return "bad"
    return n if 1 <= n <= 5 else "bad"


def parse_score(value: str) -> int | None | str:
    raw = value.strip()
    if raw.lower() in UNKNOWN_SCORE:
        return None
    m = SCORE_RE.match(raw)
    if not m:
        return "bad"
    return int(m.group("n"))


def parse_total(value: str) -> int | None | str:
    raw = value.strip()
    if raw.lower() in INCOMPLETE_TOTAL:
        return None
    cleaned = re.sub(r"\s*\(proposed\)\s*$", "", raw, flags=re.I)
    try:
        n = int(cleaned)
    except ValueError:
        return "bad"
    return n if n >= 0 else "bad"


def find_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    color: dict[str, int] = {}
    stack: list[str] = []

    def dfs(n: str) -> list[str] | None:
        color[n] = 1
        stack.append(n)
        for m in graph.get(n, []):
            if color.get(m) == 1:
                return stack[stack.index(m) :] + [m]
            if m not in color:
                found = dfs(m)
                if found:
                    return found
        stack.pop()
        color[n] = 2
        return None

    for n in sorted(graph):
        if n not in color:
            found = dfs(n)
            if found:
                return found
    return None


def walk(
    starts: list[str], adj: dict[str, list[str]]
) -> dict[str, tuple[int, list[str]]]:
    """Cycle-safe BFS. Returns node -> (distance, path from a start). Starts omitted."""
    startset = set(starts)
    best: dict[str, tuple[int, list[str]]] = {}
    queue: deque[tuple[str, int, list[str]]] = deque()
    for start in sorted(startset):
        queue.append((start, 0, [start]))
    while queue:
        node, dist, path = queue.popleft()
        for nxt in sorted(adj.get(node, [])):
            if nxt in startset:
                continue
            cand = (dist + 1, path + [nxt])
            prev = best.get(nxt)
            if prev is not None and (
                prev[0] < cand[0] or (prev[0] == cand[0] and prev[1] <= cand[1])
            ):
                continue
            best[nxt] = cand
            queue.append((nxt, cand[0], cand[1]))
    return best


def reverse_graph(graph: dict[str, list[str]]) -> dict[str, list[str]]:
    rev: dict[str, list[str]] = {i: [] for i in graph}
    for src, deps in graph.items():
        for dst in deps:
            rev.setdefault(dst, []).append(src)
    for i in rev:
        rev[i] = sorted(set(rev[i]))
    return rev


def format_path(path: list[str]) -> str:
    return " --> ".join(path)


def critical_exposure(
    func_id: str, eff: dict[str, int], rev: dict[str, list[str]]
) -> tuple[bool, str, str]:
    """Return (gate, via_id, path). Path is via --> ... --> func_id."""
    if eff.get(func_id, 0) >= 4:
        return True, func_id, func_id
    reached = walk([func_id], rev)
    candidates: list[tuple[int, str, list[str]]] = []
    for dep_id, (_dist, path_from_func) in reached.items():
        weight = eff.get(dep_id, 0)
        if weight >= 4:
            # path_from_func is func_id -> ... wait: reverse walk from func_id
            # follows dependents, so path is [func_id, dependent, ...].
            # Dependency path for display is dependent --> ... --> func_id.
            display = list(reversed(path_from_func))
            candidates.append((-weight, dep_id, display))
    if not candidates:
        return False, "", ""
    candidates.sort()
    _neg_w, via, path = candidates[0]
    return True, via, format_path(path)


def criterion_functions(raw: str) -> list[str]:
    return [x.strip() for x in raw.split(",") if x.strip()]


def expected_criterion_weight(func_ids: list[str], eff: dict[str, int]) -> int | None:
    weights = [eff[f] for f in func_ids if f in eff]
    if not weights or len(weights) != len(func_ids):
        return None
    return max(weights)


def load_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def validate_af(
    text: str,
) -> tuple[list[str], list[str], dict[str, object]]:
    errs: list[str] = []
    warns: list[str] = []
    tables = parse_tables(text)
    found = find_table(tables, "id")
    ctx: dict[str, object] = {
        "rows": [],
        "header": [],
        "eff": {},
        "graph": {},
        "ext": set(),
        "stored_eff": {},
        "line_of": {},
        "kind": {},
        "stale": [],
    }
    if not found:
        errs.append("no function table found")
        return errs, warns, ctx
    header, rows, _lines = found
    missing = [c for c in AF_COLS if c not in header]
    if missing:
        errs.append("missing columns: " + ", ".join(missing))
        return errs, warns, ctx
    if not rows:
        errs.append("function table has no rows")
        return errs, warns, ctx

    ids = [r.get("id", "") for r in rows]
    seen: dict[str, int] = {}
    for r in rows:
        i = r.get("id", "")
        ncells = int(r.get("_ncells", "0"))
        if ncells != len(header):
            errs.append(
                f"line {r.get('_line')}: malformed row ({ncells} cells, expected {len(header)})"
            )
        if not i:
            errs.append(f"line {r.get('_line')}: empty function ID")
            continue
        if not FUNC_ID.match(i):
            errs.append(f"{i}: invalid function ID (expected FP1 or FC1 style)")
        seen[i] = seen.get(i, 0) + 1
    for i, n in seen.items():
        if n > 1:
            errs.append(f"duplicate ID {i}")

    idset = {i for i in ids if i}
    graph: dict[str, list[str]] = {}
    ext: set[str] = set()
    eff: dict[str, int] = {}
    stored_eff: dict[str, str] = {}
    kind: dict[str, str] = {}
    line_of: dict[str, str] = {}
    stale: list[str] = []

    for r in rows:
        i = r.get("id", "")
        if not i:
            continue
        line_of[i] = r.get("_line", "")
        typ = r.get("type", "").strip()
        kind[i] = typ
        if typ not in {"FP", "FC"}:
            errs.append(f"{i}: type must be FP or FC")
        elif FUNC_ID.match(i) and not i.startswith(typ):
            errs.append(f"{i}: type {typ} does not match ID")
        if not r.get("definition", "").strip():
            errs.append(f"{i}: empty definition")

        deps_raw = [d.strip() for d in r.get("depends on", "").split(",") if d.strip()]
        graph[i] = []
        seen_dep: set[str] = set()
        for d in deps_raw:
            key = d.upper()
            if key in seen_dep:
                warns.append(f"{i}: duplicate Depends on entry {d}")
                continue
            seen_dep.add(key)
            if d.upper().startswith("EXT:"):
                name = d[4:].strip()
                if not name:
                    errs.append(f"{i}: empty external element")
                else:
                    ext.add(name)
            elif d in idset:
                graph[i].append(d)
            else:
                errs.append(f"{i}: depends on unknown ID {d}")
        graph[i] = sorted(set(graph[i]))

        ai, hu = parse_weight(r.get("ai weight", "")), parse_weight(r.get("human weight", ""))
        stored = r.get("effective weight", "").strip()
        stored_eff[i] = stored
        if ai == "bad" or hu == "bad":
            errs.append(f"{i}: weight must be an integer 1-5")
            continue
        if ai is None and hu is None:
            errs.append(f"{i}: no weight")
            continue
        effective = hu if hu is not None else ai
        assert isinstance(effective, int)
        eff[i] = effective
        stored_n = parse_weight(stored) if stored else None
        if stored_n != effective:
            stale.append(i)

        if effective == 5 and hu is None and not r.get("rationale", "").strip():
            errs.append(f"{i}: AI weight 5 needs a rationale")

    for i in idset:
        graph.setdefault(i, [])

    fives = sorted(i for i, w in eff.items() if w == 5)
    cap = max(1, math.ceil(0.2 * len(rows)))
    if len(fives) > cap:
        warns.append(f"{len(fives)} functions weighted 5 (cap {cap}): {', '.join(fives)}")

    cyc = find_cycle(graph)
    if cyc:
        errs.append("dependency cycle: " + " -> ".join(cyc))

    used = {d for v in graph.values() for d in v}
    for r in rows:
        i = r.get("id", "")
        if i and not r.get("depends on", "").strip() and i not in used:
            warns.append(f"{i}: isolated (no dependencies, nobody depends on it)")

    ctx.update(
        {
            "rows": rows,
            "header": header,
            "eff": eff,
            "graph": graph,
            "ext": ext,
            "stored_eff": stored_eff,
            "line_of": line_of,
            "kind": kind,
            "stale": stale,
            "fives": fives,
        }
    )
    return errs, warns, ctx


def validate_av(
    text: str, idset: set[str], eff: dict[str, int]
) -> tuple[list[str], list[str]]:
    errs: list[str] = []
    warns: list[str] = []
    tables = parse_tables(text)
    criteria_tbl = find_table(tables, "id")
    if not criteria_tbl:
        errs.append("av: no criteria table found")
        return errs, warns
    header, rows, _ = criteria_tbl
    for col in ("id", "criterion", "from function", "weight"):
        if col not in header:
            errs.append(f"av: criteria table missing column {col}")
            return errs, warns

    crit_weight: dict[str, int] = {}
    mapped: dict[str, str] = {}
    criteria_rows = [r for r in rows if r.get("id", "").startswith("C") or CRIT_ID.match(r.get("id", ""))]
    if not criteria_rows:
        # Also accept any C* even if the alternatives table was parsed first? first "id" table
        # should be Criteria. If Alternatives came first, IDs would be A*.
        if rows and rows[0].get("id", "").startswith("A"):
            errs.append("av: first ID table looks like alternatives; expected Criteria")
            return errs, warns

    for r in rows:
        cid = r.get("id", "")
        if not cid:
            errs.append(f"av line {r.get('_line')}: empty criterion ID")
            continue
        if cid.startswith("A"):
            continue
        if not CRIT_ID.match(cid):
            errs.append(f"av {cid}: invalid criterion ID (expected C1 style)")
            continue
        ncells = int(r.get("_ncells", "0"))
        if ncells != len(header):
            errs.append(
                f"av {cid}: malformed row ({ncells} cells, expected {len(header)})"
            )
        funcs = criterion_functions(r.get("from function", ""))
        if not funcs:
            errs.append(f"{cid}: missing From function")
            continue
        if len(funcs) > 1:
            warns.append(
                f"{cid}: maps to multiple functions ({', '.join(funcs)}); "
                "weight uses the maximum Effective weight"
            )
        unknown = [f for f in funcs if f not in idset]
        for f in unknown:
            errs.append(f"{cid}: unknown function {f}")
        for f in funcs:
            if f in mapped and mapped[f] != cid:
                errs.append(
                    f"{cid}: function {f} already mapped to {mapped[f]} "
                    "(do not double-count a function across criteria)"
                )
            elif f in idset:
                mapped[f] = cid
        expected = expected_criterion_weight(funcs, eff)
        w = parse_weight(r.get("weight", ""))
        if w == "bad" or w is None:
            errs.append(f"{cid}: weight must be an integer 1-5")
        elif expected is not None and w != expected:
            errs.append(
                f"{cid}: weight {w} does not match AF mapping "
                f"(expected {expected} from {', '.join(funcs)})"
            )
        elif isinstance(w, int):
            crit_weight[cid] = w

    scoring = None
    for hdr, srows, _ln in tables:
        if hdr and hdr[0] == "criterion":
            scoring = (hdr, srows)
            break
    computed_totals: dict[str, int] = {}
    incomplete_alts: set[str] = set()
    if scoring:
        hdr, srows = scoring
        alt_cols = [c for c in hdr if c not in {"criterion", "weight"}]
        score_by_crit: dict[str, dict[str, int | None]] = {}
        for r in srows:
            label = r.get("criterion", "").strip()
            key = label.replace("*", "").strip()
            if key.lower() == "total":
                for alt in alt_cols:
                    total = parse_total(r.get(alt, ""))
                    if total == "bad":
                        errs.append(f"av Total {alt}: not an integer total")
                    elif alt in incomplete_alts:
                        if total is not None:
                            errs.append(
                                f"av Total {alt}: numeric total {total} while a score is "
                                "blank or unknown (blanks are not zero)"
                            )
                    elif alt in computed_totals and total is not None and total != computed_totals[alt]:
                        errs.append(
                            f"av Total {alt}: {total} does not match weighted total "
                            f"{computed_totals[alt]}"
                        )
                    elif alt in computed_totals and total is None:
                        warns.append(f"av Total {alt}: missing; computed {computed_totals[alt]}")
                continue
            cid = key.split()[0] if key else ""
            if not CRIT_ID.match(cid):
                if key:
                    warns.append(f"av scoring: skipped row {label!r}")
                continue
            w = parse_weight(r.get("weight", ""))
            if cid in crit_weight and isinstance(w, int) and w != crit_weight[cid]:
                errs.append(
                    f"av scoring {cid}: weight {w} does not match criteria weight {crit_weight[cid]}"
                )
            scores: dict[str, int | None] = {}
            for alt in alt_cols:
                parsed = parse_score(r.get(alt, ""))
                if parsed == "bad":
                    errs.append(f"av scoring {cid} {alt}: score must be 1-5, blank, or unknown")
                    scores[alt] = None
                    incomplete_alts.add(alt)
                elif parsed is None:
                    scores[alt] = None
                    incomplete_alts.add(alt)
                else:
                    scores[alt] = parsed
            score_by_crit[cid] = scores
        if score_by_crit:
            for alt in alt_cols:
                if alt in incomplete_alts:
                    continue
                total = 0
                missing_weight = False
                for cid, scores in score_by_crit.items():
                    weight = crit_weight.get(cid)
                    sc = scores.get(alt)
                    if weight is None or sc is None:
                        missing_weight = True
                        break
                    total += sc * weight
                if not missing_weight:
                    computed_totals[alt] = total
            # Re-scan Total now that computed_totals is filled: the first pass
            # ran as rows were read, so Total may have been seen before scores.
            for r in srows:
                key = r.get("criterion", "").replace("*", "").strip()
                if key.lower() != "total":
                    continue
                for alt in alt_cols:
                    total = parse_total(r.get(alt, ""))
                    if alt in incomplete_alts:
                        continue
                    if (
                        alt in computed_totals
                        and isinstance(total, int)
                        and total != computed_totals[alt]
                    ):
                        msg = (
                            f"av Total {alt}: {total} does not match weighted total "
                            f"{computed_totals[alt]}"
                        )
                        if msg not in errs:
                            errs.append(msg)

    cost = None
    for hdr, crows, _ln in tables:
        if hdr and hdr[0] == "alternative" and "weighted score" in hdr:
            cost = (hdr, crows)
            break
    if cost and computed_totals:
        _hdr, crows = cost
        for r in crows:
            alt = r.get("alternative", "").strip()
            # Match A1 from "A1" or "A1 current"
            alt_id = alt.split()[0] if alt else ""
            col = alt_id.lower()
            if col in computed_totals:
                got = parse_total(r.get("weighted score", ""))
                if got == "bad":
                    errs.append(f"av cost {alt_id}: weighted score is not an integer")
                elif isinstance(got, int) and got != computed_totals[col]:
                    errs.append(
                        f"av cost {alt_id}: weighted score {got} does not match "
                        f"{computed_totals[col]}"
                    )
            elif col in incomplete_alts:
                got = parse_total(r.get("weighted score", ""))
                if isinstance(got, int):
                    errs.append(
                        f"av cost {alt_id}: numeric weighted score while a criterion "
                        "score is blank or unknown"
                    )
    return errs, warns


def mermaid_block(
    rows: list[dict[str, str]],
    graph: dict[str, list[str]],
    ext: set[str],
    eff: dict[str, int],
) -> str:
    lines = ["flowchart LR"]
    for r in rows:
        i = r.get("id", "")
        if not i:
            continue
        label = f"{i}: {r.get('definition', '')}"[:60].replace('"', "'")
        lines.append(f'  {i}["{label} (w{eff.get(i, "?")})"]')
    for e in sorted(ext):
        lines.append(f'  {ext_node(e)}(("{e}"))')
    for r in rows:
        i = r.get("id", "")
        if not i:
            continue
        for d in [x.strip() for x in r.get("depends on", "").split(",") if x.strip()]:
            target = ext_node(d[4:].strip()) if d.upper().startswith("EXT:") else d
            lines.append(f"  {i} --> {target}")
    return f"{START}\n```mermaid\n" + "\n".join(lines) + f"\n```\n{END}"


def refresh_af(
    text: str,
    header: list[str],
    eff: dict[str, int],
    line_of: dict[str, str],
    block: str,
) -> str:
    target_lines = {int(n) for n in line_of.values() if n.isdigit()}
    out: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if lineno in target_lines and line.lstrip().startswith("|"):
            cells = split_row(line)
            if cells and cells[0] in eff and "effective weight" in header:
                idx = header.index("effective weight")
                if idx < len(cells):
                    cells[idx] = str(eff[cells[0]])
                    line = "| " + " | ".join(cells) + " |"
        out.append(line)
    refreshed = "\n".join(out) + ("\n" if text.endswith("\n") else "")
    if START in refreshed and END in refreshed:
        refreshed = re.sub(
            re.escape(START) + r".*?" + re.escape(END),
            lambda _m: block,
            refreshed,
            flags=re.S,
        )
    elif "```mermaid" in refreshed:
        refreshed = re.sub(
            r"```mermaid.*?```", lambda _m: block, refreshed, count=1, flags=re.S
        )
    else:
        refreshed = refreshed.rstrip() + "\n\n## Pieuvre\n\n" + block + "\n"
    if not refreshed.endswith("\n"):
        refreshed += "\n"
    return refreshed


def print_functions(
    want: list[str],
    graph: dict[str, list[str]],
    eff: dict[str, int],
    kind: dict[str, str],
) -> int:
    idset = set(graph)
    unknown = [x for x in want if x not in idset]
    if unknown:
        print("ERROR: unknown function(s):", ", ".join(unknown))
        return 1
    selected = []
    for x in want:
        if x not in selected:
            selected.append(x)
    rev = reverse_graph(graph)
    dep_walk = walk(selected, graph)
    dent_walk = walk(selected, rev)

    print("Selected:", ", ".join(selected))
    print("Direction: A --> B means A depends on B")
    print(
        "Walk: transitive dependencies of the selected IDs, and separately "
        "their transitive dependents. Unrelated neighbours of those nodes are omitted."
    )
    print(
        "Critical-gate: yes if Effective weight is 4-5, or if a transitive "
        "dependent has Effective weight 4-5. This is structural exposure, not "
        "proof that a solution hurts the function."
    )
    print(
        "ID\tType\tWeight\tRelation\tDepends-on\tDependents\t"
        "Critical-gate\tCritical-via\tPath"
    )

    rows_out: list[tuple[int, str, str]] = []
    involved = set(selected) | set(dep_walk) | set(dent_walk)
    for i in involved:
        in_sel = i in selected
        in_dep = i in dep_walk
        in_dent = i in dent_walk
        if in_sel:
            relation = "selected"
            path = i
        elif in_dep and in_dent:
            relation = "depends-on+dependent"
            dpath = format_path(dep_walk[i][1])
            npath = format_path(list(reversed(dent_walk[i][1])))
            path = f"dep:{dpath}; dependent:{npath}"
        elif in_dep:
            dist, p = dep_walk[i]
            relation = "depends-on" if dist == 1 else "depends-on-transitive"
            path = format_path(p)
        else:
            dist, p = dent_walk[i]
            relation = "dependent" if dist == 1 else "dependent-transitive"
            path = format_path(list(reversed(p)))
        gate, via, gate_path = critical_exposure(i, eff, rev)
        via_txt = ""
        if gate:
            via_w = eff.get(via, "?")
            via_txt = f"{via} (w{via_w})"
            if via != i and gate_path:
                via_txt += f" via {gate_path}"
        depends = ",".join(graph.get(i, [])) or "-"
        dependents = ",".join(rev.get(i, [])) or "-"
        line = (
            f"{i}\t{kind.get(i, '')}\t{eff.get(i, '?')}\t{relation}\t{depends}\t"
            f"{dependents}\t{'yes' if gate else 'no'}\t{via_txt or '-'}\t{path}"
        )
        rows_out.append((-int(eff.get(i, 0)), i, line))
    for _w, _i, line in sorted(rows_out):
        print(line)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Validate AF/AV files and optionally refresh derived AF fields."
    )
    ap.add_argument("--af", default="docs/af.md")
    ap.add_argument("--av", default="docs/av.md")
    ap.add_argument("--write", action="store_true")
    ap.add_argument(
        "--functions",
        default="",
        help="comma-separated IDs: print them with transitive dependencies and dependents",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    af_path = Path(args.af)
    av_path = Path(args.av)
    af_text = load_text(af_path)
    av_text = load_text(av_path)

    if af_text is None:
        print("ERROR: missing AF basis:", af_path)
        if av_text is not None:
            print(
                "ERROR: AV is present but AF is absent; "
                "the function-weight gate cannot pass"
            )
        return 1

    errs, warns, ctx = validate_af(af_text)
    rows: list[dict[str, str]] = ctx["rows"]  # type: ignore[assignment]
    header: list[str] = ctx["header"]  # type: ignore[assignment]
    eff: dict[str, int] = ctx["eff"]  # type: ignore[assignment]
    graph: dict[str, list[str]] = ctx["graph"]  # type: ignore[assignment]
    ext: set[str] = ctx["ext"]  # type: ignore[assignment]
    kind: dict[str, str] = ctx["kind"]  # type: ignore[assignment]
    line_of: dict[str, str] = ctx["line_of"]  # type: ignore[assignment]
    stale: list[str] = ctx["stale"]  # type: ignore[assignment]
    fives: list[str] = ctx.get("fives", [])  # type: ignore[assignment]

    idset = {r.get("id", "") for r in rows if r.get("id")}
    if av_text is None:
        warns.append(f"AV file absent ({av_path}); AF checks only, no AV scores invented")
    else:
        av_errs, av_warns = validate_av(av_text, idset, eff)
        errs.extend(av_errs)
        warns.extend(av_warns)

    stored_eff: dict[str, str] = ctx["stored_eff"]  # type: ignore[assignment]
    blocking = list(errs)
    for i in stale:
        stored = stored_eff.get(i, "")
        expected = eff.get(i, "?")
        msg = (
            f"{i}: stale Effective weight {stored or '(empty)'} "
            f"(expected {expected}; Human weight if present, otherwise AI weight)"
        )
        if args.write:
            warns.append(msg + "; --write will refresh derived values")
        else:
            blocking.append(msg)

    for w in warns:
        print("WARN:", w)
    for e in blocking:
        print("ERROR:", e)
    if blocking:
        return 1

    if args.functions:
        want = [x.strip() for x in args.functions.split(",") if x.strip()]
        rc = print_functions(want, graph, eff, kind)
        if rc:
            return rc

    if args.write:
        block = mermaid_block(rows, graph, ext, eff)
        updated = refresh_af(af_text, header, eff, line_of, block)
        af_path.write_text(updated, encoding="utf-8")
        print("updated", af_path)

    print(f"OK: {len(rows)} functions, {len(fives)} weighted 5")
    return 0


if __name__ == "__main__":
    sys.exit(main())
