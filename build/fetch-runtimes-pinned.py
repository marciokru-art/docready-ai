#!/usr/bin/env python3
"""Prepare/build an UNSIGNED review candidate from hash-pinned upstream archives.

No signing API is called. Upstream executables are copied without re-signing.
License review and native Windows validation remain separate release gates.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / 'build' / 'downloads'
PAYLOAD = ROOT / 'build' / 'payload'


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda: f.read(1024 * 1024), b''):
            h.update(b)
    return h.hexdigest()


def check(path: Path, record: dict) -> None:
    if not path.is_file() or path.stat().st_size != record['size'] or sha256(path) != record['sha256']:
        raise RuntimeError('Missing or mismatched pinned artifact: ' + record['filename'])


def obtain(record: dict, offline: bool = False) -> Path:
    filename = record['filename']
    if Path(filename).name != filename or filename in ('', '.', '..'):
        raise ValueError('Unsafe artifact filename')
    target = CACHE / filename
    if target.is_file():
        check(target, record)
        print('[pinned] verified ' + filename, flush=True)
        return target
    if offline or not record.get('url'):
        raise RuntimeError('Pinned artifact absent from cache: ' + filename)
    url = record['url']
    if not url.startswith('https://'):
        raise ValueError('HTTPS source required')
    CACHE.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + '.part')
    request = urllib.request.Request(url, headers={'User-Agent': 'DocReadyAI-pinned-build/1.0'})
    print('[pinned] downloading ' + filename, flush=True)
    try:
        with urllib.request.urlopen(request, timeout=120) as response, part.open('wb') as out:
            received = 0
            report_at = 0
            while block := response.read(1024 * 1024):
                out.write(block)
                received += len(block)
                if received > record['size']:
                    raise RuntimeError('Artifact exceeds pinned size: ' + filename)
                if received >= report_at:
                    print('[pinned] %s: %s/%s bytes' % (filename, received, record['size']), flush=True)
                    report_at = received + 16 * 1024 * 1024
        check(part, record)
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)
    return target


def helper_module():
    spec = importlib.util.spec_from_file_location('docready_runtime_helpers', ROOT / 'build' / 'fetch-runtimes.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare(records: list[dict], files: dict[str, Path]) -> None:
    if PAYLOAD.exists():
        raise RuntimeError('Payload already exists. Use a clean checkout or remove only its generated build/payload directory.')
    helpers = helper_module()
    PAYLOAD.mkdir(parents=True)
    helpers.extract_electron(files['electron'])
    helpers.extract_python(files['python_embeddable'])
    helpers.extract_wheels([files['Pillow'], files['pypdfium2'], files['pypdf']])
    with tempfile.TemporaryDirectory(prefix='docready-tesseract-') as temp:
        stage = Path(temp)
        subprocess.run(['7z', 'x', '-y', str(files['tesseract']), '-o' + str(stage)], check=True)
        executables = list(stage.rglob('tesseract.exe'))
        if len(executables) != 1:
            raise RuntimeError('Expected exactly one upstream tesseract.exe')
        dest = PAYLOAD / 'runtime' / 'tesseract'
        shutil.copytree(executables[0].parent, dest, ignore=shutil.ignore_patterns('$PLUGINSDIR'))
    for exe in dest.glob('*.exe'):
        if 'uninstall' in exe.name.lower() or exe.name.lower().startswith('unins'):
            exe.unlink()
    for language in ('por', 'eng', 'osd'):
        (dest / 'tessdata').mkdir(exist_ok=True)
        shutil.copy2(files['tessdata_fast:' + language], dest / 'tessdata' / (language + '.traineddata'))
    best = ROOT / 'models' / 'tessdata_best'
    manifest = json.loads((best / 'model-manifest.json').read_text(encoding='utf-8'))
    for record in manifest['models'] + manifest['configs'] + [manifest['license']]:
        check(best / record['path'], {**record, 'filename': record['path']})
    target = dest / 'tessdata_best'
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(best, target)
    for directory in ('third-party-licenses', 'third-party-sources'):
        shutil.copytree(ROOT / directory, PAYLOAD / directory)
    # Only pinned inputs appear in this provenance record; no local credentials or user documents.
    (ROOT / 'build' / 'runtime-manifest.json').write_text(json.dumps({
        'product': 'DocReady AI', 'product_version': '2.1.1',
        'build_mode': 'unsigned-review-candidate', 'upstream_artifacts': records,
        'signing_boundary': 'installer only, subject to Foundation approval; upstream PE files are not re-signed',
        'windows_execution_tested': False,
    }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    subprocess.run([sys.executable, str(ROOT / 'build' / 'assemble.py')], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download-only', action='store_true')
    parser.add_argument('--verify-cache-only', action='store_true')
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--license-review-confirmed', action='store_true',
                        help='Required before producing a distributable candidate; does not imply SignPath approval')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist' / 'DocReady-AI-2.1.1-Unsigned-Review.exe')
    args = parser.parse_args()
    records = json.loads((ROOT / 'build' / 'upstream-pins.json').read_text(encoding='utf-8'))['artifacts']
    files = {}
    for record in records:
        key = record['component'] + (':' + record['language'] if record.get('language') else '')
        if key in files:
            raise RuntimeError('Duplicate component in pin manifest: ' + key)
        files[key] = obtain(record, offline=args.verify_cache_only)
    if args.download_only or args.verify_cache_only:
        return
    if not args.prepare_only and not args.license_review_confirmed:
        parser.error('Complete license/source-correspondence review before compiling; use --prepare-only for private inspection.')
    prepare(records, files)
    if args.prepare_only:
        return
    args.output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(['makensis', '-DOUTPUT=' + str(args.output.resolve()), str(ROOT / 'build' / 'installer.nsi')],
                   cwd=ROOT / 'build', check=True)
    print('[pinned] unsigned candidate SHA256 ' + sha256(args.output), flush=True)


if __name__ == '__main__':
    main()
