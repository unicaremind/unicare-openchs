"""Reproducibility metadata for offline reports; these hashes are not signatures."""
import hashlib
from importlib.metadata import version
from pathlib import Path
import platform


def execution_identity():
    root = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    paths = sorted([*(root/'scripts').glob('*.py'), *(root/'schemas').glob('*.json')])
    for path in paths:
        digest.update(path.relative_to(root).as_posix().encode('utf-8') + b'\0')
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return {'source_sha256': digest.hexdigest(), 'python_version': platform.python_version(),
            'jsonschema_version': version('jsonschema')}
