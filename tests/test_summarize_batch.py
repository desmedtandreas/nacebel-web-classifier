import json
import sqlite3
import time
from pathlib import Path

from nacebel_classifier.config import SummarizeConfig
from nacebel_classifier.summarize.batch import (
    done_numbers,
    export_inputs,
    import_results,
    summarize_file,
)
from nacebel_classifier.summarize.prompt import SYSTEM_PROMPT, user_prompt
from nacebel_classifier.summarize.runner import summarize_enterprises

CFG = SummarizeConfig()
SUMMARY = ("Bakes and sells bread, pastries and cakes to private customers and catering businesses. "
           "Operates an artisanal bakery with a retail shop.")


class RecordingModel:
    """Fake LLM: remembers every prompt, answers with a fixed valid summary."""

    def __init__(self) -> None:
        self.prompts: list[tuple[str, str]] = []

    def generate(self, system: str, user: str) -> str:
        self.prompts.append((system, user))
        return SUMMARY


def _db(tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "kbo.db")
    conn.execute("CREATE TABLE page_content (enterprise_number TEXT, text TEXT, title TEXT, "
                 "meta_description TEXT)")
    conn.executemany("INSERT INTO page_content VALUES (?, ?, ?, ?)", [
        ("0001", "woord " * 2000, "Bakkerij", "Brood en gebak"),
        ("0002", "Wij  bakken\nbrood.", None, None),
        ("0003", None, None, None),
    ])
    conn.commit()
    return conn


def test_export_then_summarize_gives_the_same_prompts_and_rows(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    inputs, output = tmp_path / "in.jsonl.gz", tmp_path / "out.jsonl"
    assert export_inputs(conn, inputs, CFG) == 2

    remote = RecordingModel()
    assert summarize_file(inputs, output, [remote], CFG, workers_per_model=2) == 2

    local = RecordingModel()
    summarize_enterprises(conn, ["0001", "0002"], local, CFG)
    assert sorted(remote.prompts) == sorted(local.prompts)
    assert remote.prompts[0][0] == SYSTEM_PROMPT
    assert user_prompt("Wij  bakken\nbrood.", None, None, CFG.max_input_words, CFG.max_meta_chars) in {
        p for _, p in remote.prompts}

    import_results(conn, [output], "summary_import")
    cols = "enterprise_number, model, outcome, reason, summary, attempts, source_words, summary_lang"
    assert (conn.execute(f"SELECT {cols} FROM summary_import ORDER BY 1").fetchall()
            == conn.execute(f"SELECT {cols} FROM summary ORDER BY 1").fetchall())


def test_resume_skips_done_and_stops_at_deadline(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    inputs, first, second = tmp_path / "in.jsonl", tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    export_inputs(conn, inputs, CFG)

    assert summarize_file(inputs, first, [RecordingModel()], CFG, deadline=time.time() - 1) == 0
    assert summarize_file(inputs, first, [RecordingModel()], CFG, limit=1) == 1
    with first.open("a") as fh:
        fh.write('{"enterprise_number": "00')            # session killed mid-line
    assert done_numbers([first]) == {"0001"}

    model = RecordingModel()
    assert summarize_file(inputs, second, [model], CFG, earlier_outputs=[first]) == 1
    assert len(model.prompts) == 1
    assert [json.loads(line)["enterprise_number"] for line in second.open()] == ["0002"]


def test_export_only_pending(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    summarize_enterprises(conn, ["0001"], RecordingModel(), CFG)
    assert export_inputs(conn, tmp_path / "in.jsonl", CFG, only_pending=True) == 1
