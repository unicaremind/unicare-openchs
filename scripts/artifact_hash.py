"""Deterministic content hash for an OpenCHS package directory."""
import hashlib, json
from pathlib import Path
from package_io import read_package_files
from bounded_json import bounded_json_loads

EXCLUDED = {'artifact_hash'}
def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()
def content_manifest_from_files(files):
    entries=[]
    for rel, data in sorted(files.items()):
        if rel == 'manifest.json':
            obj=bounded_json_loads(data, source=rel)
            obj={k:v for k,v in obj.items() if k not in EXCLUDED}
            digest=hashlib.sha256(canonical_json(obj)).hexdigest()
        else: digest=hashlib.sha256(data).hexdigest()
        entries.append({'path':rel,'sha256':digest})
    return entries
def content_manifest(package_dir):
    return content_manifest_from_files(read_package_files(package_dir))
def artifact_hash_from_files(files):
    return hashlib.sha256(canonical_json(content_manifest_from_files(files))).hexdigest()
def artifact_hash(package_dir):
    return artifact_hash_from_files(read_package_files(package_dir))
