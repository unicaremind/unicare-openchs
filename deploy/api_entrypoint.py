"""Container configuration; package selection is controlled by the operator."""
import os

from openchs_http import serve


if __name__ == '__main__':
    providers = tuple(value.strip() for value in
                      os.environ.get('OPENCHS_FACT_PROVIDERS', '').split(',')
                      if value.strip())
    serve('/rules', host='0.0.0.0', port=8080,
          registered_fact_providers=providers,
          evidence_dir=os.environ.get('OPENCHS_EVIDENCE_DIR') or None)
