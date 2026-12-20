# Pocket MainNet latency

[Paper](release/PocketReport.pdf) · [Explorer](release/PocketExplorer.html) · [Data](data/README.md) · [Citation](CITATION.cff) · [Collect new measurements](collection/README.md)

Two campaigns measured 8,913 Ethereum balance replies and 86,335 TCP connections across 31 AWS regions. Download the HTML and open it locally. **Model** walks through a prediction from Mexico Central.

| Supplier | Fastest probe in all six warm sessions | Pooled median | One reference | Two references |
|---|---|---:|---:|---:|
| Easy2Stake | Frankfurt | 7.32 ms | 9.01% | 11.30% |
| Kalorius | Frankfurt | 8.13 ms | 9.01% | 11.29% |
| NodeFleet | Frankfurt | 13.78 ms | 8.23% | 10.00% |
| QSpider | N. Virginia | 33.26 ms | 8.94% | 8.27% |

Errors are held-session MAPE with inverse-mean fitting and that session’s TCP paths. Reference labels describe latency patterns. Physical backend locations remain unknown.

## Reproduce offline

From the repository root, using Python 3.12 on Linux. Only installation needs network access.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python reproduce.py
python tests/verify.py build/results.json
```

This checks 1,656 archived fits and 11,124 predictions and writes the HTML, CSV tables and JSON to a new directory. Use `--numbers-only` to skip HTML or `--out NAME` to repeat. No collection code runs.

For the LaTeX paper and 1,080 synthetic trials, install pdfLaTeX, TeX Gyre Heros and Liberation Sans. On Ubuntu 24.04 use `sudo apt install texlive-latex-extra texlive-fonts-recommended tex-gyre lmodern fonts-liberation`. The Node.js check is optional.

```bash
python -m pip install -r report/requirements.txt
python reproduce.py --report --out full
node tests/views.cjs full/PocketExplorer.html
sha256sum -c release/SHA256SUMS
```

The checksums cover the shipped files. PDF bytes can vary by TeX distribution. For another reviewed six-session export, run `python reproduce.py --warm /path/to/Warm_Results.zip --out replication`. Only the fixed archives generate the paper and explorer.

See [provenance and licence status](NOTICE.md) before publishing.
