# nacebel-web-classifier

Classifies Belgian companies into the NACEBEL 2025 industry taxonomy using their own website.

The pipeline starts from KBO Open Data (the Crossroads Bank for Enterprises). It links each company to its website, extracts the homepage text, condenses it into an English activity summary with a local LLM (Qwen2.5-7B via Ollama), embeds summaries and NACEBEL descriptions with bge-m3, and assigns the nearest code at every level of the hierarchy.

It is the artefact of the master's thesis *LLM-Driven System to Classify Belgian Companies into a Fine-Grained Industry Taxonomy Using Digital Footprints* (Desmedt & Gebruers, University of Antwerp, 2026).

> **Status:** being rebuilt from the thesis specification. Not yet runnable.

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

All parameters are kept in `src/nacebel_classifier/config.py`, each one annotated with the thesis section that motivates it.

## Data

No data is included. Place under `data/`:

- the full **KBO Open Data** snapshot (FOD Economie);
- the **NACE Rev. 2.1 explanatory notes** as Excel, exported from ShowVoc (Publications Office of the EU), for sections to classes;
- the **NACEBEL 2025 explanatory notes** in Dutch (Statbel, PDF), for the Belgian subclasses.

## Usage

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
