# Contributing to DecoDash

Open a pull request against `main` with the problem, the change and how
you checked it. For changes to installation, DNS or device controls,
include the effect on existing installations and how to recover if the
change fails.

## Local checks

From the repository root with Python 3.11 or later:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install 'pytest>=9,<10' -r requirements.txt
python -m pytest tests/ -q
sh -n install.sh
node --check src/web/dashboard.js
node --check src/web/coverage.js
```

Use synthetic data in tests, screenshots and issues. Publish security
findings through the private channel in [SECURITY.md](SECURITY.md).
