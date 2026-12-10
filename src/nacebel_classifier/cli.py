"""Command-line entry point: ``nacebel <step> [options]``."""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from nacebel_classifier.config import CONFIG


def _cmd_load_kbo(args: argparse.Namespace) -> None:
    from nacebel_classifier.register.load import load_snapshot

    counts = load_snapshot(Path(args.snapshot_dir), Path(args.db))
    for table, n in counts.items():
        print(f"{table:<15}{n:>12,}")


def _cmd_population(args: argparse.Namespace) -> None:
    from nacebel_classifier.register import population as pop

    with sqlite3.connect(args.db) as conn:
        pop.build_population(conn, CONFIG.register)
        pop.build_reference_label(conn, CONFIG.register)
        summary = pop.summarize(conn)

    print(f"population   {summary.population:>10,}")
    for form, n in sorted(summary.by_legal_form.items()):
        print(f"  form {form}  {n:>10,}")
    print(f"labelled     {summary.labelled:>10,}")
    if CONFIG.register.extract_number == 424:
        expected = pop.EXPECTED_EXTRACT_424
        ok = (summary.population, summary.labelled) == (expected["population"], expected["labelled"])
        print("matches thesis (extract 424)" if ok else f"differs from thesis: expected {expected}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nacebel", description=__doc__)
    parser.add_argument("--db", default=str(CONFIG.register.db_path), help="KBO SQLite database")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("load-kbo", help="load a KBO Open Data full snapshot (Ch. 4.1)")
    p.add_argument("snapshot_dir", help="folder with the unzipped KBO CSV files")
    p.set_defaults(func=_cmd_load_kbo)

    p = sub.add_parser("population", help="build study population and reference label (Ch. 4.4)")
    p.set_defaults(func=_cmd_population)

    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
