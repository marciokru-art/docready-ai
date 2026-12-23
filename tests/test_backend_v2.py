import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
ENGINE=ROOT/'backend/engine.py'
class BackendV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder=Path(tempfile.mkdtemp(prefix='pdfmd-backend-v2-'))
    def run_cli(self,*args,timeout=120):
        return subprocess.run([sys.executable,str(ENGINE),'--tesseract',shutil.which('tesseract') or '/usr/bin/tesseract',*map(str,args)],capture_output=True,text=True,timeout=timeout)
    def make_config(self,name,source=None,password=''):
        output=self.folder/(name+'.md');work=self.folder/name;file=self.folder/(name+'.json')
        raw={'pdf':str(source or ROOT/'tests/fixtures-v2/rotulos.pdf'),'output':str(output),'work_dir':str(work),'dpi':200,'lang':'por','psm':3,'jobs':1,'password':password,'options':{'enhance':True,'orientation':False,'deskew':False,'structure':False,'events':True}}
        file.write_text(json.dumps(raw));return file,output,work,raw
    @unittest.skipUnless(shutil.which('tesseract'),'Tesseract necessário')
    def test_cancel_resume_review_partial_chunks_labels(self):
        file,output,work,raw=self.make_config('retomada')
        process=subprocess.Popen([sys.executable,str(ENGINE),'--tesseract',shutil.which('tesseract'),'convert','--config',str(file)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        for line in process.stdout:
            event=json.loads(line)
            if event.get('type')=='page_ready':
                if os.name != 'nt': process.send_signal(signal.SIGSTOP)
                break
            self.assertNotEqual(event.get('type'),'error',event)
        self.assertEqual(event['type'],'page_ready')
        self.assertFalse(output.exists());self.assertTrue(Path(str(output)+'.part').exists());self.assertFalse((work/'page_0001/preview.png').exists())
        process.terminate()
        if os.name != 'nt': process.send_signal(signal.SIGCONT)
        process.wait(timeout=20);process.stdout.close();process.stderr.close()
        text=self.folder/'revisao.txt';text.write_text('Texto conferido com ação e número 123.\n')
        reviewed=self.run_cli('review','--work-dir',work,'--page','1','--text-file',text);self.assertEqual(reviewed.returncode,0,reviewed.stdout)
        before=(work/'page_0001/result.json').read_bytes(); self.assertEqual(json.loads(before)['version'],2)
        profile=self.folder/'perfil.json';profile.write_text(json.dumps({'max_bytes':1200,'max_pages':2,'overlap_bytes':40,'tokenizer':'bytes_only','publish_partial':True}))
        generated=self.run_cli('chunks','--work-dir',work,'--output-dir',self.folder/'lotes','--profile-file',profile);self.assertEqual(generated.returncode,0,generated.stdout)
        manifest=self.folder/'lotes/manifest.json';m=json.loads(manifest.read_text());self.assertTrue(m['published']);self.assertFalse(m['coverage_complete'])
        text.write_text('Nova revisão da página um.\n');reviewed=self.run_cli('review','--work-dir',work,'--page','1','--text-file',text);self.assertEqual(reviewed.returncode,0,reviewed.stdout)
        self.assertTrue(json.loads(manifest.read_text())['invalidated'])
        from backend.chunking import reassemble_to_file,ChunkingError
        with self.assertRaises(ChunkingError):reassemble_to_file(manifest,self.folder/'reconstituido.txt')
        file.write_text(json.dumps(raw));resumed=self.run_cli('convert','--config',file);self.assertEqual(resumed.returncode,0,resumed.stdout+resumed.stderr)
        self.assertIn('retomado do cache',resumed.stdout);self.assertIn('Nova revisão',output.read_text());self.assertFalse(Path(str(output)+'.part').exists())
        self.assertEqual(re.findall(r'^## Página (\d+)$',output.read_text(),re.M),['1','2','3','4'])
        report=json.loads((work/'report.json').read_text());self.assertTrue(report['coverage_complete']);self.assertNotIn('page_results',report)
        pages=self.run_cli('pages','--work-dir',work,'--offset','0','--limit','2');value=json.loads(pages.stdout);self.assertEqual(len(value['pages']),2);self.assertEqual(value['pages'][0]['label'],'i')
        generated=self.run_cli('chunks','--work-dir',work,'--output-dir',self.folder/'lotes','--profile-file',profile);self.assertEqual(generated.returncode,0,generated.stdout)
        reconstructed=self.folder/'reconstituido.txt';reassemble_to_file(manifest,reconstructed);self.assertEqual(reconstructed.read_bytes(),(self.folder/'lotes/canonical.txt').read_bytes())
        preview_config=self.folder/'preview.json';preview_path=self.folder/'preview.png';preview_config.write_text(json.dumps({'pdf':raw['pdf'],'work_dir':str(work),'page':1,'output':str(preview_path),'password':''}));preview=self.run_cli('preview','--config',preview_config);self.assertEqual(preview.returncode,0,preview.stdout);self.assertTrue(preview_path.exists());self.assertFalse(preview_config.exists())
    @unittest.skipUnless(shutil.which('tesseract'),'Tesseract necessário')
    def test_password_not_persisted(self):
        file,output,work,raw=self.make_config('senha',ROOT/'tests/fixtures-v2/senha.pdf','Senha-OCR-Teste!')
        wrong=self.run_cli('inspect','--pdf',raw['pdf']);self.assertNotEqual(wrong.returncode,0)
        result=self.run_cli('convert','--config',file);self.assertEqual(result.returncode,0,result.stdout+result.stderr);self.assertTrue(output.exists());self.assertFalse(file.exists())
        for artifact in ['run.json','report.json']:self.assertNotIn(raw['password'],(work/artifact).read_text())
    def test_no_text_label_honest(self):
        from backend.engine import _page_markdown
        self.assertIn('Nenhum texto reconhecido',_page_markdown(page=1,label=None,text='',result={}))
if __name__=='__main__':unittest.main()
