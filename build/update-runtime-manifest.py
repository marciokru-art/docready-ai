#!/usr/bin/env python3
"""Atualizar o inventário efetivamente distribuído, preservando a proveniência upstream."""
from pathlib import Path
from datetime import datetime, timezone
import hashlib
import json
import shutil

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / 'build'
PAYLOAD = BUILD / 'payload'
manifest_path = BUILD / 'runtime-manifest.json'
original = BUILD / 'upstream-runtime-manifest.json'
if not original.exists():
    shutil.copy2(manifest_path, original)
manifest = json.loads(original.read_text(encoding='utf-8'))


def relative_values(value):
    if isinstance(value, dict):
        return {key: relative_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [relative_values(item) for item in value]
    if isinstance(value, str):
        prefix = str(ROOT) + '/'
        if value.startswith(prefix):
            return value[len(prefix):]
        if value == str(ROOT):
            return '.'
    return value


manifest = relative_values(manifest)
upstream_project = manifest.get('project')
manifest['generated_at_utc'] = datetime.now(timezone.utc).isoformat()
manifest['manifest_version'] = 2
manifest['name'] = 'DocReady AI'
manifest['project'] = 'DocReady AI'
manifest['product_name'] = 'DocReady AI'
manifest['product_version'] = '2.1.1'
manifest['executable'] = 'DocReadyAI.exe'
manifest['public_branding'] = {'product_name': 'DocReady AI', 'executable': 'DocReadyAI.exe', 'upstream_project': upstream_project}
manifest['note'] = 'Inventário final dos runtimes efetivamente distribuídos; a proveniência upstream integral foi preservada em upstream-runtime-manifest.json.'
manifest['paths'] = {'root': '.', 'downloads': 'build/downloads', 'payload': 'build/payload', 'manifest': 'build/runtime-manifest.json', 'models': 'models'}
electron_payload = manifest.get('components', {}).get('electron', {}).get('payload', {})
if electron_payload:
    electron_payload['renamed'] = {'electron.exe': 'DocReadyAI.exe'}
    electron_payload['files'] = [
        value.replace('PDFMarkdownOCR.exe', 'DocReadyAI.exe')
        if isinstance(value, str) else value
        for value in electron_payload.get('files', [])
    ]
ocr = PAYLOAD / 'runtime' / 'tesseract'
ocr_relative = sorted(file.relative_to(ocr).as_posix() for file in ocr.rglob('*') if file.is_file())
manifest['components']['tesseract']['payload']['files'] = ocr_relative
manifest['components']['tesseract']['payload']['dlls'] = sorted(file.name for file in ocr.glob('*.dll'))
manifest['components']['tesseract']['payload']['trimmed_to_import_graph'] = True
manifest['components']['tesseract']['payload']['required_pe_count'] = len(list(ocr.glob('*.dll'))) + len(list(ocr.glob('*.exe')))
best = ocr / 'tessdata_best'
best_source_manifest_path = ROOT / 'models' / 'tessdata_best' / 'model-manifest.json'
if not best.is_dir() or not best_source_manifest_path.is_file():
    raise SystemExit('tessdata_best ausente no payload ou na árvore models/')
best_source_manifest = json.loads(best_source_manifest_path.read_text(encoding='utf-8'))
best_relative = sorted(file.relative_to(best).as_posix() for file in best.rglob('*') if file.is_file())
manifest['components']['tessdata_best'] = {
    'source': best_source_manifest,
    'payload': {
        'payload_path': 'build/payload/runtime/tesseract/tessdata_best',
        'files': best_relative,
        'models': ['eng.traineddata', 'por.traineddata'],
        'configs': ['configs/txt', 'configs/tsv'],
        'license': 'LICENSE',
        'model_manifest': 'model-manifest.json',
        'tesseract_option': '--tessdata-dir <tree>',
    },
}
license_files = manifest.setdefault('licenses', {}).setdefault('files', [])
if 'tessdata_best/LICENSE' not in license_files:
    license_files.append('tessdata_best/LICENSE')
manifest['licenses']['files'] = sorted(license_files)
manifest['supplemental_licenses'] = {'directory': 'third-party-licenses/tesseract-dependencies', 'upstream_text_files_collected': 19, 'sources_directory': 'third-party-sources', 'redistribution_note': 'Conferir termos, versões e patches antes de redistribuição pública ou comercial.'}
entries = []
for file in sorted(PAYLOAD.rglob('*')):
    if file.is_file() and file.name not in {'runtime-manifest.json', 'payload-sha256.json'}:
        entries.append({'path': file.relative_to(PAYLOAD).as_posix(), 'size': file.stat().st_size, 'sha256': hashlib.sha256(file.read_bytes()).hexdigest()})
# Preserve original acquisition details, but replace the stale full payload list.
for key in ['payload_files', 'payload_inventory', 'files']:
    if key in manifest:
        manifest.pop(key)
manifest['final_runtime_inventory'] = entries
manifest['final_runtime_bytes'] = sum(entry['size'] for entry in entries)
manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(f'Manifesto atualizado: {manifest_path}; arquivos inventariados: {len(entries)}.')
