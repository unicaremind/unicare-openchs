# Contributing to OpenCHS

Thank you for contributing to `unicare-openchs`.

## Development

1. Install development dependencies:
   ```bash
   python -m pip install -r requirements-runtime.txt -r requirements-dev.txt
   ```
2. Run the test suite:
   ```bash
   PYTHONPATH=scripts:tests python -m pytest -q
   ```
3. Never commit restricted or third-party licensed `.xlsx` workbooks, real
   patient data, credentials, or host-specific absolute paths.
