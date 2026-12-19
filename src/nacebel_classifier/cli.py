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
    from nacebel_classifier.register.load import snapshot_info

    with sqlite3.connect(args.db) as conn:
        pop.build_population(conn, CONFIG.register)
        pop.build_reference_label(conn, CONFIG.register)
        summary = pop.summarize(conn)
        info = snapshot_info(conn)

    print(f"population   {summary.population:>10,}")
    for form, n in sorted(summary.by_legal_form.items()):
        print(f"  form {form}  {n:>10,}")
    print(f"labelled     {summary.labelled:>10,}")
    extract = info.get("ExtractNumber")
    print(f"snapshot     extract {extract or '?'}, {info.get('SnapshotDate', 'date unknown')}")
    if extract == "424":
        expected = pop.EXPECTED_EXTRACT_424
        ok = (summary.population, summary.labelled) == (expected["population"], expected["labelled"])
        print("matches the thesis figures for extract 424" if ok else
              f"differs from the thesis figures for extract 424 {expected}")
    else:
        print("the thesis used extract 424 (17 July 2026): figures will differ")


def _cmd_link(args: argparse.Namespace) -> None:
    from nacebel_classifier.linking.runner import run

    run(args.db, args.pass_no, CONFIG.linking, args.limit)


def _cmd_extract(args: argparse.Namespace) -> None:
    from nacebel_classifier.extraction.runner import run

    run(args.db, CONFIG.extraction, CONFIG.linking.user_agent, args.limit, use_browser=not args.no_browser)


def _cmd_summarize(args: argparse.Namespace) -> None:
    from nacebel_classifier.summarize.runner import run

    run(args.db, CONFIG.summarize, args.limit, args.ollama_host)


def _cmd_summarize_export(args: argparse.Namespace) -> None:
    from nacebel_classifier.summarize.batch import export_inputs

    with sqlite3.connect(args.db) as conn:
        n = export_inputs(conn, Path(args.file), CONFIG.summarize, args.only_pending)
    print(f"{n:,} companies written to {args.file}")


def _cmd_summarize_import(args: argparse.Namespace) -> None:
    from nacebel_classifier.summarize.batch import import_results

    with sqlite3.connect(args.db) as conn:
        n = import_results(conn, [Path(f) for f in args.files], args.table)
    print(f"{n:,} results imported into {args.table}")


def _cmd_anchors(args: argparse.Namespace) -> None:
    from nacebel_classifier.embed.anchors import build_anchors, store_anchors

    with sqlite3.connect(args.db) as conn:
        counts = store_anchors(conn, build_anchors(Path(args.showvoc), Path(args.statbel)))
    for level, n in counts.items():
        print(f"{level:<10}{n:>6}")


def _cmd_embed(args: argparse.Namespace) -> None:
    from nacebel_classifier.embed.encode import (
        BgeM3Encoder,
        embed_anchors,
        embed_summaries,
    )

    encoder = BgeM3Encoder(CONFIG.embed.model)
    with sqlite3.connect(args.db) as conn:
        if not args.summaries_only:
            print("anchors:", embed_anchors(conn, encoder))
        print("summaries embedded:", embed_summaries(conn, encoder))


def _cmd_classify(args: argparse.Namespace) -> None:
    from nacebel_classifier.classify.nearest import classify_all

    with sqlite3.connect(args.db) as conn:
        n = classify_all(conn, max(CONFIG.classify.top_k))
    print(f"classified {n:,} companies at {len(CONFIG.embed.levels)} levels")


def _cmd_eval(args: argparse.Namespace) -> None:
    """Chapter 6. Not part of the default pipeline: reproduces the academic evaluation."""
    from nacebel_classifier.evaluate import annotate, sample
    from nacebel_classifier.evaluate.report import build_report

    cfg = CONFIG.evaluate
    with sqlite3.connect(args.db) as conn:
        if args.action == "sample":
            frame = sample.build_frame(conn)
            sizes = sample.draw(conn, cfg)
            print(f"frame {sum(frame.values()):,} enterprises in {len(frame)} sections; "
                  f"sample target {sum(sizes.values())}")
        elif args.action == "summarize":
            from nacebel_classifier.summarize.runner import (
                OllamaModel,
                summarize_enterprises,
            )

            model = OllamaModel(CONFIG.summarize, args.ollama_host)
            sizes = sample.fill_sample(conn, lambda c, numbers: summarize_enterprises(c, numbers, model, CONFIG.summarize))
            print(f"sample filled: {sum(sizes.values())} enterprises; next: nacebel embed --summaries-only, "
                  "nacebel classify, nacebel eval candidates")
        elif args.action == "candidates":
            print(f"candidate lists for {annotate.build_candidates(conn, cfg)} enterprises")
        elif args.action == "export":
            print(f"sheet with {annotate.export_sheet(conn, Path(args.file))} enterprises written to {args.file}")
        elif args.action == "import":
            print(f"{annotate.import_sheet(conn, Path(args.file), args.assessor)} judgements imported")
        elif args.action == "report":
            report = build_report(conn)
            Path(args.file).write_text(report, encoding="utf-8")
            print(report)


def _cmd_cc_domains(args: argparse.Namespace) -> None:
    from nacebel_classifier.commoncrawl.domains import build

    with sqlite3.connect(args.db) as conn:
        n = build(conn, CONFIG.commoncrawl)
    print(f"{n:,} .{CONFIG.commoncrawl.tld} domains from {', '.join(CONFIG.commoncrawl.crawls)}")


def _cmd_cc_crawl(args: argparse.Namespace) -> None:
    from nacebel_classifier.commoncrawl.crawl import run

    run(args.db, CONFIG.commoncrawl, CONFIG.linking.user_agent, fallback=args.fallback, limit=args.limit)


def _cmd_cc_match(args: argparse.Namespace) -> None:
    from nacebel_classifier.commoncrawl.match import run

    stats = run(args.db, CONFIG.commoncrawl, use_kbo_contact=not args.eval)
    for (status, tier), n in sorted(stats.items(), key=lambda kv: -kv[1]):
        print(f"  {status:<18} {tier or '-':<2} {n:>8,}")


def _cmd_cc_link(args: argparse.Namespace) -> None:
    from nacebel_classifier.commoncrawl.link import promote

    with sqlite3.connect(args.db) as conn:
        counts = promote(conn, CONFIG.commoncrawl, CONFIG.register)
    print(f"new links (pass 3): {sum(counts.values()):,}  " + "  ".join(f"{t}: {n:,}" for t, n in sorted(counts.items())))


def _cmd_cc_evaluate(args: argparse.Namespace) -> None:
    from nacebel_classifier.commoncrawl.evaluate import evaluate, report

    with sqlite3.connect(args.db) as conn:
        print(report(evaluate(conn)))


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

    p = sub.add_parser("summarize-export", help="write the summarisation input to a file (other machine)")
    p.add_argument("file", help="output, e.g. data/summarize_input.jsonl.gz")
    p.add_argument("--only-pending", action="store_true", help="skip companies that already have a summary")
    p.set_defaults(func=_cmd_summarize_export)

    p = sub.add_parser("summarize-import", help="load summaries made on another machine")
    p.add_argument("files", nargs="+", help="result files (.jsonl or .jsonl.gz)")
    p.add_argument("--table", default="summary_import", help="target table, default summary_import")
    p.set_defaults(func=_cmd_summarize_import)

    p = sub.add_parser("anchors", help="build NACEBEL 2025 anchor texts at five levels (Ch. 5.5)")
    p.add_argument("--showvoc", required=True, help="NACE Rev. 2.1 explanatory notes, Excel export from ShowVoc")
    p.add_argument("--statbel", required=True, help="Statbel NACEBEL 2025 explanatory notes (Dutch PDF)")
    p.set_defaults(func=_cmd_anchors)

    p = sub.add_parser("embed", help="embed anchors and summaries with bge-m3 (Ch. 5.5)")
    p.add_argument("--summaries-only", action="store_true", help="anchors are already embedded")
    p.set_defaults(func=_cmd_embed)

    p = sub.add_parser("classify", help="nearest anchor per level, top-k (Ch. 5.6)")
    p.set_defaults(func=_cmd_classify)

    p = sub.add_parser("eval", help="reproduce the evaluation of Ch. 6 (optional)")
    p.add_argument("action", choices=("sample", "summarize", "candidates", "export", "import", "report"))
    p.add_argument("--file", default="data/eval_report.md", help="sheet to export/import, or report path")
    p.add_argument("--assessor", default="assessor_1", help="name for imported judgements")
    p.add_argument("--ollama-host", help="Ollama address for 'summarize'")
    p.set_defaults(func=_cmd_eval)

    # optional extension, not part of the thesis; needs the 'cc' extra
    p = sub.add_parser("cc-domains", help="extension: .be domains seen by CommonCrawl")
    p.set_defaults(func=_cmd_cc_domains)

    p = sub.add_parser("cc-crawl", help="extension: crawl the CommonCrawl domains live (resumable)")
    p.add_argument("--fallback", action="store_true", help="retry failed or thin sites from the CommonCrawl archive")
    p.add_argument("--limit", type=int, help="crawl at most this many domains (for trial runs)")
    p.set_defaults(func=_cmd_cc_crawl)

    p = sub.add_parser("cc-match", help="extension: match crawled sites to enterprises (tiers A/B)")
    p.add_argument("--eval", action="store_true",
                   help="without the KBO contact fields as a signal, into cc_eval_* (for cc-evaluate)")
    p.set_defaults(func=_cmd_cc_match)

    p = sub.add_parser("cc-link", help="extension: add new links for legal persons as pass 3")
    p.set_defaults(func=_cmd_cc_link)

    p = sub.add_parser("cc-evaluate", help="extension: precision against the KBO WEB field")
    p.set_defaults(func=_cmd_cc_evaluate)

    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
