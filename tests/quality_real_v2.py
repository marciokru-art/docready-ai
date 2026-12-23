#!/usr/bin/env python3
"""Ensaio real de OCR com referência sintética conhecida; não mede corpus judicial."""
import json, re, sys, tempfile
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from backend.quality import recognize_page, _detect_tables

def distance(a,b):
    previous=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        current=[i]
        for j,y in enumerate(b,1):current.append(min(current[-1]+1,previous[j]+1,previous[j-1]+(x!=y)))
        previous=current
    return previous[-1]

def metrics(text,reference):
    a=' '.join(reference.split());b=' '.join(text.split())
    return {'cer':round(distance(a,b)/max(1,len(a)),6),'wer':round(distance(a.split(),b.split())/max(1,len(a.split())),6)}

font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',26)
lines=[f'Linha {i:02d}: Processo judicial. Petição e decisão. Prazo de cinco dias úteis.' for i in range(1,23)]
reference='\n'.join(lines)
image=Image.new('RGB',(1450,1400),'white');d=ImageDraw.Draw(image)
for i,line in enumerate(lines):d.text((55,55+i*55),line,font=font,fill='black')
results=[]
variants=[('nitida',image,{}),('rotacao_90',image.rotate(90,expand=True),{'orientation':True}),('rotacao_180',image.rotate(180,expand=True),{'orientation':True}),('inclinacao_2',image.rotate(2,expand=True,fillcolor='white'),{'deskew':True})]
small=image.resize((435,420),Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(.7))
variants.append(('baixa_resolucao',small,{'enhance':True}))
with tempfile.TemporaryDirectory(prefix='pdfmd-quality-real-') as folder:
    for name,source,options in variants:
        baseline=recognize_page(source,page=1,tesseract='/usr/bin/tesseract',lang='por',psm=6,output_dir=Path(folder)/f'{name}-base',options={})
        chosen=recognize_page(source,page=1,tesseract='/usr/bin/tesseract',lang='por',psm=6,output_dir=Path(folder)/name,options=options)
        record={'case':name,'baseline':metrics(baseline['text'],reference),'chosen':metrics(chosen['text'],reference),'attempts':chosen['attempts'],'transformations':chosen['transformations'],'mean_confidence':chosen['statistics'].get('mean_confidence'),'review_reasons_extra':chosen['review_reasons_extra']}
        results.append(record);print(json.dumps(record,ensure_ascii=False),flush=True)
    grid=Image.new('RGB',(1654,2339),'white');drawing=ImageDraw.Draw(grid)
    xs=[140,584,1028,1472];ys=[861,972,1083,1194,1305]
    for x in xs:drawing.line((x,ys[0],x,ys[-1]),fill='black',width=4)
    for y in ys:drawing.line((xs[0],y,xs[-1],y),fill='black',width=4)
    words=[]
    for row in range(4):
        for col in range(3):words.append({'text':f'C{row}{col}','confidence':95,'left':xs[col]+30,'top':ys[row]+30,'width':65,'height':30})
    tables=_detect_tables(grid,words)
    assert len(tables)==1 and tables[0]['rows']==4 and tables[0]['columns']==3 and len(tables[0]['cells'])==12
    results.append({'case':'grade_a4_4x3','status':'passed','rows':4,'columns':3,'cells':12,'kind':'detector_real_em_pixels_com_tokens_sinteticos'})
    assert results[0]['chosen']['cer']<.03
    # Os resultados de rotação e melhoria são relatados, não convertidos em garantia universal.
    report={'platform':sys.platform,'status':'completed','reference_kind':'22_linhas_sinteticas_conhecidas','normalization':'apenas_espacos_em_branco','results':results,'limitation':'Não é corpus judicial, manuscrito ou benchmark Windows; confiança TSV não é CER/WER.'}
    (ROOT/'build/test-results/v2/quality-real.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
