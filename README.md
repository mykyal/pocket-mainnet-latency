# Pocket MainNet serving-site inference

Code, sanitised timings and results from a December 2026 study of three Pocket Ethereum relay domains across 31 AWS regions and six sessions.

## Findings

- Easy2Stake and Kalorius have closely matching latency profiles. The correlation remains 0.997 after removing the London RTT trend.
- London fits the global timings best under the one-site model. Frankfurt had the fastest observed replies and wins the fit when the Asia-Pacific probes are removed.
- One European-centred reference per domain gives the lowest average held-out error. Physical backend locations remain unverified.

## Explore

Start with the [results and figures](results/README.md). Open the [standalone explorer](visualisation/Pocket_MainNet_Geolocation.html) in your browser after downloading the repository.

## Reproduce locally

Use Linux, Python 3.12 and C++17 g++. From the repository root:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r analysis/requirements.txt
python analysis/analyse_mainnet.py --output replay-results --replay-reference
```

Reference replay checks and renders the retained results. For fresh fits, choose a new output directory and omit `--replay-reference`. Add `--audit` for the independent optimiser check and diagnostic figures. Analysis runs offline after dependency installation.

[Methods](analysis/README.md) · [Data dictionary](data/README.md) · [Code walkthrough](docs/WALKTHROUGH.md) · [Verification](docs/VALIDATION.md) · [Collection setup](collection/OPERATOR_GUIDE.md) · [Citation and licence status](LICENSE-PENDING.md)
