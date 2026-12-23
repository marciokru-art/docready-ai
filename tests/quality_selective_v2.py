#!/usr/bin/env python3
"""Avaliação de OCR real sobre fixtures sintéticas, sem documentos privados."""
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.quality import recognize_page, _ocr_candidate, _default_run_checked
from backend.engine import model_identity
from backend.alerts import build_alerts, review_messages


def distance(a, b):
    previous = list(range(len(b)+1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(current[-1]+1, previous[j]+1, previous[j-1]+(x != y)))
        previous = current
    return previous[-1]


def metrics(text, reference):
    a = ' '.join(reference.split()); b = ' '.join(text.split())
    return {'cer': round(distance(a,b)/max(1,len(a)),6), 'wer':round(distance(a.split(),b.split())/max(1,len(a.split())),6)}


def main():
    os.environ['OMP_THREAD_LIMIT'] = '1'
    best = ROOT/'models/tessdata_best'
    assert (best/'por.traineddata').is_file(), 'Modelo best necessário para ensaio.'
    font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',26)
    lines = [f'Linha {i:02d}: Processo judicial. Petição e decisão. Prazo de cinco dias úteis.' for i in range(1,9)]
    reference = '\n'.join(lines)
    image = Image.new('RGB',(1450,560),'white')
    draw = ImageDraw.Draw(image)
    for i,line in enumerate(lines): draw.text((55,55+i*55),line,font=font,fill='black')
    small = image.resize((435,168),Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(.7))
    mild = image.resize((650,251),Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(.4))
    results = []
    identity = model_identity('por')
    with tempfile.TemporaryDirectory(prefix='pdfmd-selective-real-') as folder:
        for name, source in [('nitida',image),('resolucao_intermediaria',mild),('baixa_resolucao',small)]:
            original_hash = hashlib.sha256(source.tobytes()).hexdigest()
            record = {'case':name}
            for mode in ('fast','best','selective'):
                work = Path(folder)/name/mode; work.mkdir(parents=True)
                started = time.perf_counter()
                if mode == 'best':
                    output = _ocr_candidate(source,work_dir=work,name='best_comparison',page=1,tesseract='/usr/bin/tesseract',lang='por',psm=6,runner=_default_run_checked,transformations=[],tessdata_dir=str(best),model='tessdata_best')
                else:
                    output = recognize_page(source,page=1,tesseract='/usr/bin/tesseract',lang='por',psm=6,output_dir=work,options={'selective_retry':mode=='selective','_best_tessdata_dir':str(best),'_model_identity':identity})
                record[mode] = {**metrics(output['text'],reference),'seconds':round(time.perf_counter()-started,3),'mean_confidence':output['statistics'].get('mean_confidence'),'attempts':output.get('attempts',1),'chosen_model':output.get('chosen_model',mode),'chosen_psm':output.get('chosen_psm',6),'second_pass':output.get('second_pass',{}),'review_recommended':bool(review_messages(build_alerts(output['text'],output['statistics'],extra=output.get('review_reasons_extra',[]))))}
            assert hashlib.sha256(source.tobytes()).hexdigest() == original_hash
            record['original_pixels_preserved'] = True
            results.append(record)
            print(json.dumps(record,ensure_ascii=False),flush=True)
    report = {'status':'completed','platform':sys.platform,'windows_execution_tested':False,'reference_kind':'8_linhas_sinteticas_de_transcricao_conhecida','normalization':'apenas_espacos_em_branco','model_identity':identity,'results':results,'retry_pages':sum(bool(row['selective']['second_pass'].get('triggered')) for row in results),'limitation':'Amostra sintética pequena, sem corpus judicial ou garantia de ganho geral. Confiança TSV não mede exatidão.'}
    destination = ROOT/'build/test-results/v2/quality-selective.json'
    destination.parent.mkdir(parents=True,exist_ok=True)
    destination.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')

if __name__ == '__main__': main()
