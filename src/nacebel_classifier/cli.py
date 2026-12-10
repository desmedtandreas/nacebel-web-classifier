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


def _cmd_link(args: argparse.Namespace) -> None:
    from nacebel_classifier.linking.runner import run

    run(args.db, args.pass_no, CONFIG.linking, args.limit)


def _cmd_extract(args: argparse.Namespace) -> None:
    from nacebel_classifier.extraction.runner import run

    run(args.db, CONFIG.extraction, CONFIG.linking.user_agent, args.limit, use_browser=not args.no_browser)


def _cmd_summarize(args: argparse.Namespace) -> None:
    from nacebel_classifier.summarize.runner import run

    run(args.db, CONFIG.summarize, args.limit, args.ollama_host)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nacebel", description=__doc__)
    parser.add_argument("--db", default=str(CONFIG.register.db_path), help="KBO SQLite database")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("load-kbo", help="load a KBO Open Data full snapshot (Ch. 4.1)")
    p.add_argument("snapshot_dir", help="folder with the unzipped KBO CSV files")
    p.set_defaults(func=_cmd_load_kbo)

    p = sub.add_parser("population", help="build study population and reference label (Ch. 4.4)")
    p.set_defaults(func=_cmd_population)

    p = sub.add_parser("link", help="link enterprises to their website (Ch. 5.2)")
    p.add_argument("--pass", dest="pass_no", type=int, choices=(1, 2), required=True,
                   help="1 = candidates on fixed paths, 2 = page discovery on unconfirmed hosts")
    p.add_argument("--limit", type=int, help="process at most this many enterprises (for trial runs)")
    p.set_defaults(func=_cmd_link)

    p = sub.add_parser("extract", help="retrieve homepages and extract text (Ch. 5.3)")
    p.add_argument("--limit", type=int, help="process at most this many websites (for trial runs)")
    p.add_argument("--no-browser", action="store_true", help="skip the headless-browser fallback")
    p.set_defaults(func=_cmd_extract)

    p = sub.add_parser("summarize", help="summarise homepage text with a local LLM (Ch. 5.4)")
    p.add_argument("--limit", type=int, help="process at most this many companies")
    p.add_argument("--ollama-host", help="Ollama address, default http://localhost:11434")
    p.set_defaults(func=_cmd_summarize)

    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
