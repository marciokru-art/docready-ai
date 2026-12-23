#!/usr/bin/env python3
"""Mede estado/exportação em 1k/3k/5k checkpoints sintéticos. NÃO é OCR dessas páginas."""
import hashlib
import json
import re
import resource
import tempfile
import time
import tracemalloc
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from backend.engine import export_markdown
from backend.store import Store
results=[]
for total in [1000,3000,5000]:
    folder=Path(tempfile.mkdtemp(prefix=f'pdfmd-volume-{total}-'));work=folder/'work';work.mkdir();output=folder/'volume.md'
    metadata={'pages':total,'title':'Ensaio sintético de volume','source_filename':'sintetico.pdf','language':'por','source_pdf_sha256':'synthetic-test-not-a-pdf','config_sha256':'fixture','engine_version':3,'product_version':'2.0.0'}
    (work/'run.json').write_text(json.dumps(metadata));text=('Página de ensaio com texto sintético. '*120)+'\n'
    with Store(work) as store:
        store.initialize(total)
        for page in range(1,total+1):
            directory=work/f'page_{page:04d}';directory.mkdir();(directory/'recognized.txt').write_text(text)
            (directory/'result.json').write_text(json.dumps({'page':page,'ocr_executed':True,'version':1,'source_pdf_sha256':metadata['source_pdf_sha256'],'config_sha256':metadata['config_sha256'],'statistics':{'mean_confidence':None},'review_reasons':[]}))
            store.set_ready(page,review_needed=False)
        assert len(store.list_pages(offset=total-50,limit=50))==50
    tracemalloc.start();started=time.perf_counter();result=export_markdown(work,output);elapsed=time.perf_counter()-started;current,peak=tracemalloc.get_traced_memory();tracemalloc.stop()
    with output.open() as f: headings=[int(m.group(1)) for line in f if (m:=re.match(r'^## Página (\d+)$',line.strip()))]
    assert headings==list(range(1,total+1));assert result['report']['coverage_complete'];assert peak<5*1024*1024
    record={'pages':total,'test_kind':'synthetic_checkpoints_and_export_not_ocr','output_bytes':output.stat().st_size,'export_seconds':round(elapsed,3),'python_traced_peak_bytes':peak,'process_peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,'physical_headings_verified':len(headings),'coverage_complete':True}
    results.append(record);print(json.dumps(record),flush=True)
(ROOT/'build/test-results/v2/volume.json').write_text(json.dumps({'platform':sys.platform,'results':results,'limitation':'Não mede OCR integral nem desempenho Windows.'},indent=2)+'\n')
