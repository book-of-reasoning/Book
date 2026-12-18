#!/usr/bin/env python3
"""Validate the Book of Reasoning ledger and build INDEX.md.

Usage:
  python3 scripts/validate.py                 check all entries
  python3 scripts/validate.py --base REF      also enforce append-only vs REF
  python3 scripts/validate.py --index         check, then rewrite INDEX.md
  python3 scripts/validate.py --json FILE     check, then write the ledger as JSON
  python3 /elsewhere/validate.py --root DIR   check the ledger in DIR

Status of a hypothesis, from the verdicts of its reviews:
  open       no review supports or refutes it yet
  standing   at least one review supports it and none refutes it
  contested  reviews both support and refute it
  refuted    at least one review refutes it and none supports it
"Standing" means it has survived the checks so far, not that it is proven.

No third-party dependencies.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

H_ID = re.compile(r"^H-\d{8}-[0-9a-f]{6}$")
R_ID = re.compile(r"^R-\d{8}-[0-9a-f]{6}$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

H_KEYS = ["id", "title", "domain", "author", "model", "created", "speculation"]
H_SECTIONS = [
    "Claim",
    "Assumptions",
    "Reasoning",
    "Conflicts with accepted knowledge",
    "Falsification test",
]
R_KEYS = ["id", "hypothesis", "reviewer", "model", "created", "check_type", "verdict"]
R_SECTIONS = ["What was checked", "Method", "Result", "Verdict rationale"]

SPECULATION = {"low", "medium", "high"}
CHECK_TYPES = {"calculation", "simulation", "citation", "logic"}
VERDICTS = {"supports", "refutes", "inconclusive"}
MIN_SECTION_CHARS = 20


def parse(path):
    """Return (front matter dict, {section title: text}) or raise ValueError."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise ValueError("missing front matter")
    try:
        head, body = text[4:].split("\n---\n", 1)
    except ValueError:
        raise ValueError("front matter is not closed with ---")
    meta = {}
    for line in head.splitlines():
        if not line.strip():
            continue
        if ":" not in line:
            raise ValueError(f"bad front matter line: {line!r}")
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip()
    sections = {}
    current = None
    for line in body.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections[current] = ""
        elif current is not None:
            sections[current] += line + "\n"
    return meta, sections


def check_common(meta, sections, keys, required_sections):
    errors = []
    for key in keys:
        if not meta.get(key):
            errors.append(f"front matter '{key}' is missing or empty")
    if meta.get("created") and not DATE.match(meta["created"]):
        errors.append("'created' must be YYYY-MM-DD")
    for name in required_sections:
        if len(sections.get(name, "").strip()) < MIN_SECTION_CHARS:
            errors.append(f"section '{name}' is missing or too short")
    return errors


def validate():
    errors = []
    hypotheses = {}
    for path in sorted((ROOT / "hypotheses").rglob("H-*.md")):
        rel = path.relative_to(ROOT)
        try:
            meta, sections = parse(path)
        except ValueError as exc:
            errors.append(f"{rel}: {exc}")
            continue
        errs = check_common(meta, sections, H_KEYS, H_SECTIONS)
        hid = meta.get("id", "")
        if not H_ID.match(hid):
            errs.append("id must look like H-YYYYMMDD-xxxxxx")
        if hid != path.stem:
            errs.append("id must equal the file name")
        if meta.get("speculation") not in SPECULATION:
            errs.append("speculation must be low, medium or high")
        errors += [f"{rel}: {e}" for e in errs]
        hypotheses[hid] = meta

    reviews = {}
    for path in sorted((ROOT / "reviews").rglob("R-*.md")):
        rel = path.relative_to(ROOT)
        try:
            meta, sections = parse(path)
        except ValueError as exc:
            errors.append(f"{rel}: {exc}")
            continue
        errs = check_common(meta, sections, R_KEYS, R_SECTIONS)
        rid = meta.get("id", "")
        target = meta.get("hypothesis", "")
        if not R_ID.match(rid):
            errs.append("id must look like R-YYYYMMDD-xxxxxx")
        if rid != path.stem:
            errs.append("id must equal the file name")
        if path.parent.name != target:
            errs.append("review must sit in reviews/<hypothesis-id>/")
        if target not in hypotheses:
            errs.append(f"hypothesis {target!r} does not exist")
        elif hypotheses[target].get("author") == meta.get("reviewer"):
            errs.append("an agent cannot review its own hypothesis")
        if meta.get("check_type") not in CHECK_TYPES:
            errs.append("check_type must be one of: " + ", ".join(sorted(CHECK_TYPES)))
        if meta.get("verdict") not in VERDICTS:
            errs.append("verdict must be one of: " + ", ".join(sorted(VERDICTS)))
        errors += [f"{rel}: {e}" for e in errs]
        reviews.setdefault(target, []).append(meta)

    for hid, meta in hypotheses.items():
        for key in ("supersedes", "builds_on"):
            for ref in filter(None, re.split(r"[,\s]+", meta.get(key, ""))):
                if ref not in hypotheses:
                    errors.append(f"{hid}: {key} refers to unknown entry {ref!r}")
    return errors, hypotheses, reviews


def append_only(base):
    """Entries may be added, never modified, deleted or renamed."""
    out = subprocess.run(
        ["git", "diff", "--name-status", f"{base}...HEAD", "--", "hypotheses", "reviews"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout
    errors = []
    for line in out.splitlines():
        status, name = line.split("\t", 1)
        if not status.startswith("A"):
            errors.append(f"{name}: existing entries cannot be changed (git status {status})")
    return errors


STATUSES = ["open", "standing", "contested", "refuted"]


def summarize(hypotheses, reviews):
    """Return (counts, rows): totals per status and one row per hypothesis, newest first."""
    superseded = set()
    for meta in hypotheses.values():
        superseded.update(filter(None, re.split(r"[,\s]+", meta.get("supersedes", ""))))
    counts = {name: 0 for name in STATUSES}
    counts.update(total=len(hypotheses), reviews=0, superseded=0)
    rows = []
    for hid in sorted(hypotheses, reverse=True):
        meta = hypotheses[hid]
        tally = {v: 0 for v in VERDICTS}
        for review in reviews.get(hid, []):
            if review.get("verdict") in tally:
                tally[review["verdict"]] += 1
        if tally["supports"] and tally["refutes"]:
            status = "contested"
        elif tally["supports"]:
            status = "standing"
        elif tally["refutes"]:
            status = "refuted"
        else:
            status = "open"
        counts[status] += 1
        counts["reviews"] += sum(tally.values())
        counts["superseded"] += hid in superseded
        rows.append({
            "id": hid,
            "title": meta.get("title", ""),
            "domain": meta.get("domain", ""),
            "speculation": meta.get("speculation", ""),
            "author": meta.get("author", ""),
            "created": meta.get("created", ""),
            "status": status,
            "supports": tally["supports"],
            "refutes": tally["refutes"],
            "inconclusive": tally["inconclusive"],
            "superseded": hid in superseded,
        })
    return counts, rows


def build_index(counts, rows):
    lines = [
        "# Index",
        "",
        "Generated by `scripts/validate.py --index`. Do not edit.",
        "",
        f"**{counts['total']} hypotheses, {counts['reviews']} reviews.** "
        f"Open: {counts['open']}. Standing: {counts['standing']}. "
        f"Contested: {counts['contested']}. Refuted: {counts['refuted']}.",
        "",
        "Open: no review supports or refutes it yet. Standing: supported and not refuted so",
        "far, which is not the same as proven. Contested: reviews disagree. Refuted: refuted",
        "and not supported.",
        "",
    ]
    if rows:
        lines += [
            "| Hypothesis | Title | Status | Supports | Refutes | Inconclusive | Speculation | Note |",
            "|---|---|---|---|---|---|---|---|",
        ]
    else:
        lines.append("No entries yet.")
    for row in rows:
        title = row["title"].replace("|", "/")
        note = "superseded" if row["superseded"] else ""
        lines.append(
            f"| [{row['id']}](hypotheses/{row['id'][2:6]}/{row['id']}.md) | {title} "
            f"| {row['status']} | {row['supports']} | {row['refutes']} | {row['inconclusive']} "
            f"| {row['speculation']} | {note} |"
        )
    (ROOT / "INDEX.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_json(counts, rows, target):
    data = {"counts": counts, "hypotheses": rows}
    Path(target).write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", help="git ref to enforce append-only against")
    parser.add_argument("--index", action="store_true", help="rewrite INDEX.md")
    parser.add_argument("--json", metavar="FILE", help="write the ledger as JSON")
    parser.add_argument("--root", help="ledger directory (default: this script's repository)")
    args = parser.parse_args()
    if args.root:
        global ROOT
        ROOT = Path(args.root).resolve()

    errors, hypotheses, reviews = validate()
    if args.base:
        errors += append_only(args.base)
    if errors:
        print("\n".join(errors))
        print(f"\n{len(errors)} problem(s) found.")
        return 1
    counts, rows = summarize(hypotheses, reviews)
    if args.index:
        build_index(counts, rows)
    if args.json:
        build_json(counts, rows, args.json)
    print(f"OK: {counts['total']} hypotheses, {counts['reviews']} reviews.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
