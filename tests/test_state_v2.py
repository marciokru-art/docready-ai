import json
import tempfile
import unittest
from pathlib import Path
from backend.store import Store
from backend.engine import EngineError, export_markdown, pages_command
from backend.chunking import generate_chunks
from backend.quality import _parse_osd

class StateV2Tests(unittest.TestCase):
    def prepare(self, work, total=2):
        metadata={'pages':total,'title':'Fixture de estado','language':'por','source_filename':'sintetico.pdf','source_pdf_sha256':'a'*64,'config_sha256':'b'*64,'engine_version':3,'product_version':'2.0.0'}
        work.mkdir();(work/'run.json').write_text(json.dumps(metadata))
        with Store(work) as store:store.initialize(total)
        return metadata
    def page(self, work, metadata, number, ready=True):
        folder=work/f'page_{number:04d}';folder.mkdir()
        (folder/'recognized.txt').write_text('Texto de fixture.\n',encoding='utf-8')
        (folder/'result.json').write_text(json.dumps({'page':number,'ocr_executed':True,'version':1,'source_pdf_sha256':metadata['source_pdf_sha256'],'config_sha256':metadata['config_sha256'],'statistics':{},'review_reasons':[]}))
        if ready:
            with Store(work) as store:store.set_ready(number,review_needed=True)
    def test_filtered_page_counts_are_not_physical_total(self):
        with tempfile.TemporaryDirectory() as folder:
            work=Path(folder)/'work';metadata=self.prepare(work,6)
            for number in [1,2,4]:self.page(work,metadata,number)
            with Store(work) as store:store.mark_reviewed(2,review_needed=False)
            result=pages_command(work,0,1,True,True)
            self.assertEqual(result['total'],2);self.assertEqual(result['physical_total'],6)
            self.assertEqual(result['pages'][0]['page'],1)
            self.assertEqual(pages_command(work,1,1,True,True)['pages'][0]['page'],4)
    def test_export_rejects_wrong_source_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            work=Path(folder)/'work';metadata=self.prepare(work,1);self.page(work,metadata,1)
            file=work/'page_0001'/'result.json';result=json.loads(file.read_text());result['source_pdf_sha256']='wrong';file.write_text(json.dumps(result))
            with self.assertRaises(EngineError):export_markdown(work,Path(folder)/'saida.md')
            self.assertFalse((Path(folder)/'saida.md').exists())
    def test_partial_chunks_ignore_pending_page_artifacts(self):
        with tempfile.TemporaryDirectory() as folder:
            work=Path(folder)/'work';metadata=self.prepare(work);self.page(work,metadata,1);self.page(work,metadata,2,False)
            result=generate_chunks(work_dir=work,output_dir=Path(folder)/'chunks',profile={'max_bytes':2000,'publish_partial':True})
            self.assertFalse(result['coverage_complete']);self.assertEqual([p['page'] for p in result['snapshots']],[1])
    def test_low_osd_confidence_is_not_promoted_to_percentage(self):
        angle,confidence,issue=_parse_osd('Rotate: 180\nOrientation confidence: 0.32\n')
        self.assertEqual(angle,180);self.assertEqual(confidence,.32);self.assertIsNone(issue)

if __name__=='__main__':unittest.main()
