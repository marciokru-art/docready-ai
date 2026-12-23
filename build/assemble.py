#!/usr/bin/env python3
"""Montar o pacote Windows antes de compilar installer.nsi com NSIS."""
from pathlib import Path
import hashlib
import json
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = ROOT / 'build' / 'payload'


def copy_tree(source, destination):
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store'))


def nsis_escape(value):
    return value.replace('$', '$$').replace('"', '$\\"').replace('/', '\\')


def main():
    required = [
        'DocReadyAI.exe', 'runtime/python/python.exe',
        'runtime/tesseract/tesseract.exe', 'runtime/tesseract/tessdata/por.traineddata',
        'runtime/tesseract/tessdata/eng.traineddata',
        'runtime/tesseract/tessdata/osd.traineddata',
        'runtime/tesseract/tessdata_best/por.traineddata',
        'runtime/tesseract/tessdata_best/eng.traineddata',
        'runtime/tesseract/tessdata_best/configs/txt',
        'runtime/tesseract/tessdata_best/configs/tsv',
        'runtime/tesseract/tessdata_best/LICENSE',
        'runtime/tesseract/tessdata_best/model-manifest.json',
        'runtime/python/_sqlite3.pyd', 'runtime/python/sqlite3.dll',
        'runtime/python/Lib/site-packages/pypdf/__init__.py',
        'runtime/python/Lib/site-packages/pypdfium2/__init__.py',
        'runtime/python/Lib/site-packages/PIL/__init__.py',
    ]
    for relative in required:
        if not (PAYLOAD / relative).is_file():
            raise SystemExit(f'Componente obrigatório ausente: {relative}. Executar fetch-runtimes.py primeiro.')
    copy_tree(ROOT / 'app', PAYLOAD / 'resources' / 'app')
    copy_tree(ROOT / 'backend', PAYLOAD / 'backend')
    copy_tree(ROOT / 'docs', PAYLOAD / 'docs')
    for relative in ['backend/bootstrap.py', 'backend/engine.py', 'backend/store.py']:
        if not (PAYLOAD / relative).is_file():
            raise SystemExit('Módulo local obrigatório ausente: ' + relative)
    shutil.copy2(ROOT / 'LICENSE', PAYLOAD / 'LICENSE.txt')
    shutil.copy2(ROOT / 'THIRD_PARTY_NOTICES.md', PAYLOAD / 'THIRD_PARTY_NOTICES.md')
    runtime_manifest = ROOT / 'build' / 'runtime-manifest.json'
    if runtime_manifest.exists():
        shutil.copy2(runtime_manifest, PAYLOAD / 'runtime-manifest.json')
    entries = []
    for file in sorted(PAYLOAD.rglob('*')):
        if file.is_file() and file.name != 'payload-sha256.json':
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            entries.append({'path': file.relative_to(PAYLOAD).as_posix(), 'sha256': digest, 'size': file.stat().st_size})
    manifest = PAYLOAD / 'payload-sha256.json'
    manifest.write_text(json.dumps({'version': '2.1.1', 'files': entries}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    lines = ['; Gerado por assemble.py. Remover somente arquivos conhecidos do aplicativo.']
    for file in sorted(PAYLOAD.rglob('*')):
        if file.is_file():
            relative = nsis_escape(file.relative_to(PAYLOAD).as_posix())
            lines.append(f'  Delete "$INSTDIR\\{relative}"')
    directories = [directory for directory in PAYLOAD.rglob('*') if directory.is_dir()]
    for directory in sorted(directories, key=lambda item: len(item.parts), reverse=True):
        relative = nsis_escape(directory.relative_to(PAYLOAD).as_posix())
        lines.append(f'  RMDir "$INSTDIR\\{relative}"')
    (ROOT / 'build' / 'uninstall-files.nsh').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    total = sum(item['size'] for item in entries)
    print(f'Pacote montado: {PAYLOAD}; {len(entries)} arquivos; {total / 1024 / 1024:.1f} MiB.')


if __name__ == '__main__':
    main()
