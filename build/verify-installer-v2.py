#!/usr/bin/env python3
"""Extrai o NSIS e verifica seu payload; não executa o instalador Windows."""
import argparse,hashlib,json,subprocess,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('installer',type=Path)
    parser.add_argument('--report',type=Path,default=ROOT/'build/test-results/v2/installer-integrity.json')
    args=parser.parse_args();installer=args.installer.resolve()
    if not installer.is_file():parser.error('Instalador ausente.')
    destination=Path(tempfile.mkdtemp(prefix='pdfmd-verify-v2-'))
    subprocess.run(['7z','x','-y',str(installer),'-o'+str(destination)],check=True,stdout=subprocess.DEVNULL)
    manifest=json.loads((destination/'payload-sha256.json').read_text(encoding='utf-8'))
    if manifest.get('version')!='2.1.1':raise RuntimeError('Versão incorreta no manifesto.')
    failures=[];total=0
    for record in manifest['files']:
        file=(destination/record['path']).resolve()
        if destination not in file.parents or not file.is_file():failures.append(record['path']+': ausente ou caminho inválido');continue
        total+=file.stat().st_size
        if file.stat().st_size!=record['size'] or digest(file)!=record['sha256']:failures.append(record['path']+': tamanho ou hash divergente')
    package=json.loads((destination/'resources/app/package.json').read_text(encoding='utf-8'))
    if package.get('version')!='2.1.1':failures.append('Versão incorreta do aplicativo.')
    if package.get('productName')!='DocReady AI':failures.append('productName incorreto do aplicativo.')
    for relative in ['DocReadyAI.exe','runtime/python/python.exe','runtime/tesseract/tesseract.exe','runtime/python/_sqlite3.pyd']:
        file=destination/relative
        with file.open('rb') as stream:
            if stream.read(2)!=b'MZ':failures.append(relative+': cabeçalho PE ausente')
    if (destination/'PDFMarkdownOCR.exe').exists():failures.append('Executável legado PDFMarkdownOCR.exe ainda está no payload.')
    best_root=destination/'runtime'/'tesseract'/'tessdata_best'
    for relative in ['por.traineddata','eng.traineddata','configs/txt','configs/tsv','LICENSE','model-manifest.json']:
        if not (best_root/relative).is_file():failures.append('tessdata_best ausente: '+relative)
    try:
        best_manifest=json.loads((best_root/'model-manifest.json').read_text(encoding='utf-8'))
        if best_manifest.get('commit')!='e12c65a915945e4c28e237a9b52bc4a8f39a0cec':failures.append('Commit tessdata_best inesperado.')
        records=best_manifest.get('models',[])+best_manifest.get('configs',[])+[best_manifest.get('license',{})]
        for record in records:
            relative=record.get('path')
            file=best_root/relative if relative else None
            if file is None or not file.is_file() or digest(file)!=record.get('sha256'):
                failures.append('Hash interno tessdata_best divergente: '+str(relative))
    except (OSError,ValueError,TypeError) as exc:
        failures.append('Manifesto tessdata_best inválido: '+str(exc))
    report={'status':'passed' if not failures else 'failed','version':manifest['version'],'files_verified':len(manifest['files']),'payload_bytes':total,'installer_bytes':installer.stat().st_size,'installer_sha256':digest(installer),'failures':failures,'extraction_directory':str(destination),'windows_execution_tested':False,'method':'NSIS extraído por 7-Zip; tamanho e SHA-256 de todos os arquivos do manifesto'}
    args.report.parent.mkdir(parents=True,exist_ok=True);args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
    if failures:raise SystemExit(1)
if __name__=='__main__':main()
