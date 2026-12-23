#!/usr/bin/env python3
"""Reconstrói o instalador DocReady AI sem executar binários Windows ou baixar documentos/modelos.
Uso: python3 build/rebuild-v2.py --base-installer /caminho/DocReady-AI-2.1.1-Setup-x64.exe
Requer Python, NSIS (makensis) e 7-Zip (7z). O pacote-base preserva runtimes/licenças.
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile
ROOT=Path(__file__).resolve().parents[1]
EXPECTED_BASE_INSTALLER_SHA256='ca6d63aebe9b4834921bf0568de69404e54618e7bfe63a15172f2809c0bd2a16'
def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base-installer',type=Path,required=True)
    p.add_argument('--output',type=Path,default=ROOT/'build'/'DocReady-AI-2.1.1-Setup-x64.exe')
    a=p.parse_args(); base=a.base_installer.resolve()
    if not base.is_file(): p.error('Instalador-base ausente.')
    base_digest=digest(base)
    if base_digest != EXPECTED_BASE_INSTALLER_SHA256:
        raise SystemExit('SHA-256 do instalador-base divergente: '+base_digest)
    payload=ROOT/'build'/'payload'
    if payload.exists(): shutil.rmtree(payload)
    subprocess.run(['7z','x','-y',str(base),'-o'+str(payload)],check=True)
    shutil.rmtree(payload/'$PLUGINSDIR',ignore_errors=True)
    (payload/'Desinstalar.exe').unlink(missing_ok=True)
    manifest=json.loads((payload/'payload-sha256.json').read_text(encoding='utf-8'))
    for r in manifest['files']:
        file=(payload/r['path']).resolve()
        if payload.resolve() not in file.parents or not file.is_file() or digest(file)!=r['sha256']:
            raise SystemExit('Instalador-base inválido ou extração divergente: '+r['path'])
    legacy_binary=payload/'PDFMarkdownOCR.exe'
    public_binary=payload/'DocReadyAI.exe'
    if manifest.get('version') == '2.1.0' and not public_binary.is_file() and legacy_binary.is_file():
        legacy_binary.replace(public_binary)
    elif manifest.get('version') == '2.1.0' and public_binary.is_file() and legacy_binary.is_file():
        legacy_binary.unlink()
    wheel=next((ROOT/'build'/'downloads').glob('pypdf-7.3.1-*.whl'),None)
    if wheel:
        with ZipFile(wheel) as z: z.extractall(payload/'runtime'/'python'/'Lib'/'site-packages')
    if not (payload/'runtime/python/Lib/site-packages/pypdf/__init__.py').exists():
        raise SystemExit('Use o instalador 2.0 como base, ou forneça wheel pypdf 7.3.1 em build/downloads.')
    source_best=ROOT/'models'/'tessdata_best'
    manifest_path=source_best/'model-manifest.json'
    if not manifest_path.is_file():
        raise SystemExit('models/tessdata_best/model-manifest.json ausente; a reconstrução offline requer os modelos fonte.')
    model_manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
    records=model_manifest.get('models',[])+model_manifest.get('configs',[])+[model_manifest.get('license',{})]
    for record in records:
        model=source_best/record['path']
        if not model.is_file() or digest(model)!=record['sha256']:
            raise SystemExit('Arquivo tessdata_best ausente ou com SHA-256 divergente: '+record['path'])
    best_payload=payload/'runtime'/'tesseract'/'tessdata_best'
    if best_payload.exists(): shutil.rmtree(best_payload)
    shutil.copytree(source_best,best_payload)
    subprocess.run([sys.executable,str(ROOT/'build'/'assemble.py')],check=True)
    subprocess.run(['makensis','-DOUTPUT='+str(a.output.resolve()),str(ROOT/'build'/'installer.nsi')],check=True,cwd=ROOT/'build')
    print('Instalador:',a.output.resolve(),'SHA256:',digest(a.output.resolve()))
if __name__=='__main__': main()
