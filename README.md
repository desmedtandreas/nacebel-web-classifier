# nacebel-web-classifier

Classifies Belgian companies into the NACEBEL 2025 industry taxonomy using their own website.

The pipeline starts from KBO Open Data (the Crossroads Bank for Enterprises). It links each company to its website, extracts the homepage text, condenses it into an English activity summary with a local LLM (Qwen2.5-7B via Ollama), embeds summaries and NACEBEL descriptions with bge-m3, and assigns the nearest code at every level of the hierarchy.

It is the artefact of the master's thesis *LLM-Driven System to Classify Belgian Companies into a Fine-Grained Industry Taxonomy Using Digital Footprints* (Desmedt & Gebruers, University of Antwerp, 2026).

> **Status:** rebuilt from the thesis specification (December 2026). Every step is covered by tests; full runs on live data are still to be done.

## Pipeline

| Step | Package | Thesis |
|---|---|---|
| KBO import and study population | `register` | Ch. 4 |
| Enterprise-to-website linking | `linking` | 5.2 |
| Homepage retrieval and text extraction | `extraction` | 5.3 |
| LLM summarisation | `summarize` | 5.4 |
| Embeddings of summaries and NACEBEL anchors | `embed` | 5.5 |
| Classification (top-k per level) | `classify` | 5.6 |
| Evaluation (optional, reproduces Ch. 6) | `evaluate` | Ch. 6 |
| Extension: links via CommonCrawl (optional) | `commoncrawl` | not in the thesis |

All parameters are kept in `src/nacebel_classifier/config.py`, each one annotated with the thesis section that motivates it.

## Data

No data is included. Place under `data/`:

- the full **KBO Open Data** snapshot (FOD Economie);
- the **NACE Rev. 2.1 explanatory notes** as Excel, exported from ShowVoc (Publications Office of the EU), for sections to classes;
- the **NACEBEL 2025 explanatory notes** in Dutch (Statbel, PDF), for the Belgian subclasses.

## Installation

Python 3.11 or newer, managed with [uv](https://docs.astral.sh/uv/). `uv.lock` pins every dependency, so all machines run the same versions.

```
uv sync --frozen --extra all --extra dev
source .venv/bin/activate
playwright install chromium          # browser fallback of the extraction step
ollama pull qwen2.5:7b-instruct      # summarisation; install Ollama from ollama.com first
```

bge-m3 is downloaded from Hugging Face on the first `nacebel embed` (about 2 GB).

A plain `uv sync --frozen` installs only what the network steps need (no Ollama client, no PyTorch); add `--extra llm` for `summarize` and `--extra embed` for `embed`. After changing dependencies in `pyproject.toml`, run `uv lock` and commit `uv.lock`.

## Usage

Every command reads and writes one SQLite database, `data/kbo.db` by default (`--db` to change it). All steps are resumable: an interrupted command continues where it stopped.

```
nacebel load-kbo data/<KboOpenData folder>
nacebel population
nacebel link --pass 1
nacebel link --pass 2
nacebel extract
nacebel summarize            # needs Ollama with qwen2.5:7b-instruct
nacebel anchors --showvoc data/<notes>.xlsx --statbel data/<nacebel>.pdf
nacebel embed
nacebel classify
```

### Trial run

`link`, `extract` and `summarize` accept `--limit N`, so the whole chain can be tried on a few hundred companies first:

```
nacebel link --pass 1 --limit 200
nacebel link --pass 2
nacebel extract
nacebel summarize --limit 20
nacebel anchors --showvoc data/<notes>.xlsx --statbel data/<nacebel>.pdf
nacebel embed
nacebel classify
```

Summarisation is the slow step: about 8 seconds per company on an Apple M1, so roughly six days for all ~62,000 confirmed websites.

### Running on a laptop

- **Linking and extraction** are network-bound and run on one asyncio event loop; the CPU work per page (verification, link parsing, trafilatura) runs in a process pool using half of the cores, so the machine stays responsive and cool. Tune `cpu_workers`, `request_concurrency` and `browser_concurrency` in `config.py`.
- The open-file limit (256 by default on macOS) is raised automatically, and concurrency is capped to what the limit allows.
- On a home connection the router's DNS can be the bottleneck. Pass 1 logs the share of temporary DNS failures per chunk (the thesis run had 1.16 %); if it climbs above a few per cent, lower `dns_concurrency` or set `dns_nameservers = ("1.1.1.1", "8.8.8.8")`.
- **Summarisation** keeps the GPU busy for days. Run it on mains power and keep the Mac awake with `caffeinate -i nacebel summarize`. It can be stopped with Ctrl+C at any moment and resumes from the last company.

### Running the network steps on a VM

Linking and extraction are long, network-bound runs (pass 1 took 21.5 hours over the cohort in the thesis). A small cloud VM suits them better than a laptop: a stable connection, a data-centre DNS resolver, and a run that continues when the laptop is closed. Summarisation needs a GPU and is best done on an Apple-silicon Mac afterwards.

1. Create an **Ubuntu 24.04** VM (2-4 vCPU, 4-8 GB RAM, 40 GB disk) with SSH access.
2. Set it up with one command:
   ```
   curl -fsSL https://raw.githubusercontent.com/desmedtandreas/nacebel-web-classifier/main/scripts/vm_setup.sh | bash
   ```
3. Copy the KBO Open Data zip from your own machine:
   ```
   scp KboOpenData_<...>_Full.zip <user>@<vm-ip>:~/nacebel-web-classifier/data/
   ```
4. Start the run inside tmux, so it survives a dropped SSH connection:
   ```
   tmux new -s nacebel
   cd ~/nacebel-web-classifier
   bash scripts/vm_run.sh data/KboOpenData_<...>_Full.zip
   ```
   Detach with `Ctrl+B`, then `D`; reattach later with `tmux attach -t nacebel`. Add `LIMIT=200` in front for a trial. After a reboot, `bash scripts/vm_run.sh` without arguments resumes.
5. Copy the database back and continue on the Mac with `summarize`, `anchors`, `embed` and `classify`:
   ```
   scp <user>@<vm-ip>:~/nacebel-web-classifier/data/kbo.db data/
   ```

### Summarising on a free Kaggle GPU

Not part of the thesis method, only faster hardware for the same step: the kernel (`kaggle/summarize_kernel.py`) uses the same Ollama model file, prompt, settings and validation, with one Ollama server per GPU and several requests per server at once. Outputs are therefore not guaranteed to be bit-identical to a run on another machine. Needs a Kaggle account with a verified phone number and an API token in `~/.kaggle/`; the kernel checks out the commit you have checked out, so push first.

```
bash scripts/kaggle.sh dataset       # export companies without a summary and upload them (private; NACEBEL_DB=... for another database)
bash scripts/kaggle.sh run 300       # trial on 300 companies; without a number: everything
bash scripts/kaggle.sh status
bash scripts/kaggle.sh output        # download results to data/kaggle/output/
nacebel summarize-import data/kaggle/output/summaries_*.jsonl --table summary_import
```

A session stops after 11 hours and keeps what it finished; run `dataset` and `run` again to continue with the rest.

### Evaluation (optional)

Reproduces Chapter 6 and is not part of a normal run. It needs two people to annotate the sample.

```
nacebel eval sample                      # frame and stratified draw, min(15, N_h) per section
nacebel eval summarize                   # summarise the sample, replace fallbacks from the reserve
nacebel embed --summaries-only && nacebel classify
nacebel eval candidates                  # pooled candidate lists (origin hidden)
nacebel eval export --file data/sheet.xlsx
nacebel eval import --file data/sheet_assessor_1.xlsx --assessor assessor_1
nacebel eval import --file data/sheet_assessor_2.xlsx --assessor assessor_2
nacebel eval report --file data/eval_report.md
```

### Extension: more links via CommonCrawl (optional)

Not part of the thesis method; the thesis run is tagged `ua-thesis-original`. This extension starts from the other side: the `.be` domains that recent CommonCrawl crawls have seen. Each site is crawled live (homepage plus up to five legal, contact and about pages linked from it, robots.txt respected), with the CommonCrawl archive as fallback for sites that fail or are nearly empty. A site is linked to an enterprise through the enterprise number it shows, which Belgian business websites must publish, and corroborated by name, domain name, address, phone, e-mail or the KBO contact fields:

| Tier | Rule |
|---|---|
| A | labelled valid number + at least one corroboration (two after a redirect to another domain); or the domain in one enterprise's KBO contact fields + two corroborations |
| B | labelled number without corroboration, unlabelled number with corroboration, or the KBO contact field + one corroboration |

Numbers found on many domains (web designers, hosters) and sites with many numbers (directories) are set aside. Natural persons are recognised so that a site is not misattributed, but their identity is not stored. `cc-link` adds tier A and B links for legal persons that have no link yet as pass 3 of `link_confirmation`, so `extract` and the summarisation pick them up unchanged.

```
uv sync --frozen --extra all --extra dev --extra cc
cp data/kbo.db data/kbo_v2.db            # keep the thesis database as it is
nacebel --db data/kbo_v2.db cc-domains   # domains from the crawls in config.py
nacebel --db data/kbo_v2.db cc-crawl     # live, resumable (a few hours for ~290,000 domains)
nacebel --db data/kbo_v2.db cc-crawl --fallback
nacebel --db data/kbo_v2.db cc-match
nacebel --db data/kbo_v2.db cc-match --eval && nacebel --db data/kbo_v2.db cc-evaluate
nacebel --db data/kbo_v2.db cc-link
nacebel --db data/kbo_v2.db extract
```

`cc-evaluate` measures precision against the domains the KBO WEB field gives for exactly one legal person, with that field switched off as a signal.

A run in December 2026 (KBO extract 533; crawls CC-MAIN-2026-39, -43 and -47) covered 291,467 domains and added 55,604 links for legal persons without one, in addition to the 71,996 from the thesis method. Precision against the WEB field: tier A 94.9 % (7,739 domains), tier B 78.3 % (203 domains).

## Tests

```
pytest
```

The tests need no network, no Ollama and no model download: the linking and extraction tests run against a small local web server, and the LLM and embedding model are replaced by stand-ins.
