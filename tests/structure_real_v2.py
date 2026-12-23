#!/usr/bin/env python3
"""Verifica OCR de uma tabela sintética; não valida tabelas judiciais gerais."""
from pathlib import Path
import hashlib,json,sys,tempfile
import pypdfium2 as pdfium
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from backend.quality import recognize_page
pdf=ROOT/'tests/fixtures-v2/rotulos.pdf';before=hashlib.sha256(pdf.read_bytes()).hexdigest()
with pdfium.PdfDocument(pdf) as doc:
    page=doc[0];bitmap=page.render(scale=200/72);image=bitmap.to_pil()
    with tempfile.TemporaryDirectory() as folder:
        baseline=recognize_page(image,page=1,tesseract='/usr/bin/tesseract',lang='por',psm=3,output_dir=Path(folder)/'baseline',options={})
        result=recognize_page(image,page=1,tesseract='/usr/bin/tesseract',lang='por',psm=3,output_dir=Path(folder)/'structure',options={'structure':True,'events':True})
    tables=[{'rows':table['rows'],'columns':table['columns'],'cells':len(table['cells']),'nonempty_cells':sum(bool(cell['text']) for cell in table['cells']),'cell_texts':[cell['text'] for cell in table['cells']],'source':table.get('source')} for table in result['tables']]
    expected=['Nome','Data','Valor','João','10/12/2026','100,00','Maria','11/12/2026','250,00','Total','12/12/2026','350,00']
    report={'platform':sys.platform,'fixture':'rotulos.pdf, página física 1','real_ocr':True,'attempts':result['attempts'],'chosen_psm':result['chosen_psm'],'tables':tables,'canonical_linear_text_preserved':result['text']==baseline['text'],'source_pdf_unchanged':hashlib.sha256(pdf.read_bytes()).hexdigest()==before,'reference_matches':[table['cell_texts']==expected for table in tables],'review_reasons_extra':result['review_reasons_extra']}
    destination=ROOT/'build/test-results/v2/structure-real.json';destination.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
    assert len(tables)==1 and tables[0]['rows']==4 and tables[0]['columns']==3 and tables[0]['cells']==12
    assert report['canonical_linear_text_preserved'] and report['source_pdf_unchanged']
    # Correspondência exata é registrada como resultado, não como pressuposto.
    image.close();bitmap.close();page.close()
