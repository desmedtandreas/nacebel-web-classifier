"""Kaggle script kernel: run the summarisation step (thesis 5.4.3) on free Kaggle GPUs.

Not part of the thesis method; see `nacebel_classifier.summarize.batch`. Same model file
(Ollama `qwen2.5:7b-instruct`, Q4_K_M), prompt, settings and validation as on a local
machine, with one Ollama server per GPU and several requests per server at once.

Input: a private Kaggle dataset with `summarize_input.jsonl(.gz)` (from
`nacebel summarize-export`). Earlier result files (`summaries_*.jsonl`) attached as
input are skipped, so a run that hit the session limit can be continued.
Output: `/kaggle/working/summaries_<time>.jsonl`, loaded with `nacebel summarize-import`.

Settings come from the constants below; `scripts/kaggle_push.sh` fills them in.
"""

import glob
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = "https://github.com/desmedtandreas/nacebel-web-classifier.git"
COMMIT = "main"                    # code version whose prompt and validation are used
LIMIT = None                       # None = everything; a number for a trial run
WORKERS_PER_GPU = 4                # parallel requests per Ollama server
MAX_HOURS = 11.0                   # Kaggle stops a session after 12 h; finish before that
OLLAMA_VERSION = "0.40.22"         # same server version as the local run
MODEL = "qwen2.5:7b-instruct"
MODEL_DIGEST = "845dbda0ea48"      # the exact model file used locally

started = time.time()


def sh(cmd: str, **kw) -> str:
    print(f"$ {cmd}", flush=True)
    done = subprocess.run(cmd, check=False, shell=True, text=True, capture_output=True, **kw)
    if done.returncode != 0:
        raise SystemExit(f"failed ({done.returncode}): {cmd}\n{done.stdout[-3000:]}\n{done.stderr[-3000:]}")
    return done.stdout


# 1. Code and libraries, pinned to the versions in uv.lock.
sh(f"git clone -q {REPO} /tmp/repo && git -C /tmp/repo checkout -q {COMMIT}")
sh("pip install -q --no-deps /tmp/repo langdetect==1.0.9 ollama==0.6.5")
sys.path.insert(0, "/tmp/repo/src")

# 2. One Ollama server per GPU.
gpus = [line for line in sh("nvidia-smi -L").splitlines() if line.startswith("GPU")]
print("\n".join(gpus), flush=True)
# The Ollama installer needs zstd to unpack its archive; the Kaggle image lacks it.
sh("command -v zstd || (apt-get update -qq && apt-get install -y -qq zstd)")
sh(f"curl -fsSL https://ollama.com/install.sh | OLLAMA_VERSION={OLLAMA_VERSION} sh")
hosts = []
for i in range(len(gpus)):
    port = 11434 + i
    env = dict(os.environ, CUDA_VISIBLE_DEVICES=str(i), OLLAMA_HOST=f"127.0.0.1:{port}",
               OLLAMA_NUM_PARALLEL=str(WORKERS_PER_GPU), OLLAMA_KEEP_ALIVE="-1",
               OLLAMA_MODELS="/tmp/ollama")
    log = Path(f"/kaggle/working/ollama_{i}.log").open("w")  # noqa: SIM115 (open while the server runs)
    subprocess.Popen(["ollama", "serve"], env=env, stdout=log, stderr=subprocess.STDOUT)
    hosts.append(f"http://127.0.0.1:{port}")
for host in hosts:
    for _ in range(60):
        try:
            urllib.request.urlopen(host, timeout=2)
            break
        except OSError:
            time.sleep(1)

pull_env = dict(os.environ, OLLAMA_HOST=hosts[0].removeprefix("http://"))
sh(f"ollama pull {MODEL}", env=pull_env)
listing = sh("ollama list", env=pull_env)
print(listing, flush=True)
if MODEL_DIGEST not in listing:
    raise SystemExit(f"model digest differs from {MODEL_DIGEST}: not the same model file")
print(sh("ollama --version", env=pull_env), flush=True)

# 3. Summarise.
from nacebel_classifier.config import CONFIG
from nacebel_classifier.summarize.batch import summarize_file
from nacebel_classifier.summarize.runner import OllamaModel

inputs = glob.glob("/kaggle/input/**/summarize_input.jsonl*", recursive=True)   # Kaggle may unpack .gz
if len(inputs) != 1:
    raise SystemExit(f"expected one summarize_input.jsonl(.gz), found {inputs}")
earlier = [Path(p) for p in glob.glob("/kaggle/input/**/summaries_*.jsonl", recursive=True)]
output = Path(f"/kaggle/working/summaries_{time.strftime('%Y%m%d_%H%M')}.jsonl")
models = [OllamaModel(CONFIG.summarize, host) for host in hosts]

summarize_file(Path(inputs[0]), output, models, CONFIG.summarize,
               workers_per_model=WORKERS_PER_GPU, earlier_outputs=earlier,
               deadline=started + MAX_HOURS * 3600, limit=LIMIT)
print(f"done in {(time.time() - started) / 3600:.2f} h, results in {output}", flush=True)
