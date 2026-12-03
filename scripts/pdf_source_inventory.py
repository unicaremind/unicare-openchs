"""Inventory a PDF with embedded object streams/CMaps without executing content."""
import argparse, hashlib, json, re, zlib
from pathlib import Path


def inventory(path):
    data = Path(path).read_bytes()
    streams, decoded, cmap_streams, page_markers = 0, 0, [], 0
    for match in re.finditer(rb'stream\r?\n', data):
        start, end = match.end(), data.find(b'endstream', match.end())
        if end < 0:
            continue
        raw = data[start:end].rstrip(b'\r\n')
        streams += 1
        try:
            value = zlib.decompress(raw)
        except zlib.error:
            continue
        decoded += 1
        page_markers += len(re.findall(rb'/Type\s*/Page\b', value))
        if b'begincmap' in value:
            codes = len(re.findall(rb'\bbfchar\b|\bbfrange\b', value))
            cmap_streams.append({'bytes': len(value), 'mapping_sections': codes,
                                 'sha256': hashlib.sha256(value).hexdigest()})
    return {'file': str(path), 'sha256': hashlib.sha256(data).hexdigest(),
            'bytes': len(data), 'compressed_streams': streams, 'decoded_streams': decoded,
            'page_markers_in_decoded_streams': page_markers,
            'cmap_streams': cmap_streams, 'cmap_count': len(cmap_streams),
            'text_extraction': 'not emitted: content streams require font-resource/object-stream binding'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('pdf', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = inventory(args.pdf)
    text = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(text)
    print(text, end='')
