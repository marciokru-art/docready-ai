import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch, Mock
from types import SimpleNamespace

from backend.alerts import build_alerts, review_messages, alert_flags
from backend.engine import (ConversionConfig, EngineError, _page_markdown, cache_key_material,
                            pages_command, process_page, review_command, validate_config)
from backend.store import Store, StoreError
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
GOOD = {'word_count': 10, 'mean_confidence': 95, 'low_confidence_fraction': 0, 'weighted_characters': 70}


class AlertsV2Tests(unittest.TestCase):
    def test_osd_is_information_not_textual_review(self):
        alerts = build_alerts('Texto legível', GOOD, extra=['OSD indisponível; OCR original preservado', 'Orientação OSD cardinal zero mantida, mas com confiança baixa.'])
        self.assertEqual(review_messages(alerts), [])
        self.assertEqual({a['category'] for a in alerts}, {'information'})
        self.assertTrue(alert_flags(alerts)['information_alert'])

    def test_real_text_risk_survives_diagnostics(self):
        alerts = build_alerts('Texto', {**GOOD, 'mean_confidence': 74.99}, extra=['Segunda passagem: modelo indisponível.'])
        self.assertEqual([a['category'] for a in alerts], ['text', 'information'])
        self.assertEqual(len(review_messages(alerts)), 1)

    def test_exact_boundaries_and_native_omission(self):
        self.assertFalse(build_alerts('Texto', {**GOOD, 'mean_confidence': 75, 'low_confidence_fraction': .15}))
        self.assertEqual(build_alerts('Texto', {**GOOD, 'low_confidence_fraction': .1501})[0]['code'], 'low_confidence')
        self.assertEqual(build_alerts('Texto', GOOD, 300)[0]['code'], 'possible_omission')
        self.assertEqual(build_alerts('', GOOD)[0]['code'], 'empty_ocr')

    def test_table_structure_and_unknown_warning_conservative(self):
        alerts = build_alerts('Texto', GOOD, extra=['Tabela obtida por OCR auxiliar de recorte; conferir associação das células.', 'Divergência numérica entre passagens: conferir valores.', 'Aviso ainda desconhecido.'])
        self.assertEqual([a['category'] for a in alerts], ['structure', 'text', 'text'])
        self.assertTrue(all(a['requires_review'] for a in alerts))

    def test_markdown_retains_all_categories_without_fake_review(self):
        alerts = build_alerts('Texto', GOOD, extra=['OSD indisponível; OCR original preservado', 'Grade detectada sem texto reconhecido nas células; conferir tabela na imagem.'])
        result = {'alerts': alerts, 'review_reasons': review_messages(alerts), 'reviewed': False}
        md = _page_markdown(page=1, label=None, text='Texto', result=result)
        self.assertIn('Informação', md)
        self.assertIn('Estrutura', md)
        self.assertNotIn('Revisado manualmente', md)

    def test_additive_legacy_migration_keeps_text_and_review(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder)/'index.sqlite3'
            connection = sqlite3.connect(file)
            connection.execute('CREATE TABLE pages(page INTEGER PRIMARY KEY,status TEXT NOT NULL,review_needed INTEGER NOT NULL DEFAULT 0,reviewed INTEGER NOT NULL DEFAULT 0,version INTEGER NOT NULL DEFAULT 1,label TEXT,error TEXT)')
            connection.execute("INSERT INTO pages VALUES(1,'ready',1,0,3,'i',NULL)")
            connection.commit(); connection.close()
            with Store(folder) as store:
                row = store.get(1)
                self.assertEqual(row.version, 3); self.assertTrue(row.text_alert)
                self.assertFalse(row.reviewed); self.assertEqual(row.label, 'i')

    def test_categories_counts_filters_and_manual_review_preserve_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            (work/'run.json').write_text(json.dumps({'pages':3}))
            with Store(work) as store:
                store.initialize(3)
                store.set_ready(1, review_needed=False, information_alert=True)
                store.set_ready(2, review_needed=True, text_alert=False, structure_alert=True)
                store.set_ready(3, review_needed=True, text_alert=True)
                report = store.compact_report()
                self.assertEqual(report['review_pages'], [2,3])
                self.assertEqual(report['alert_pages'], {'text':[3], 'structure':[2], 'information':[1]})
                store.mark_reviewed(2, review_needed=False)
                self.assertEqual(store.compact_report()['review_pages'], [3])
                self.assertTrue(store.get(2).structure_alert)
            self.assertEqual(pages_command(work,0,50,False,True,'information')['total'],1)
            self.assertEqual(pages_command(work,0,50,True,True,'information')['total'],0)
            self.assertEqual(pages_command(work,0,50,False,True,'structure')['pages'][0]['page'],2)
            with self.assertRaises(StoreError): pages_command(work,0,50,False,False,'invalid')

    def test_model_content_and_option_invalidate_cache_identity(self):
        cfg = ConversionConfig(ROOT/'tests/fixtures-v2/rotulos.pdf', Path('/tmp/out.md'), Path('/tmp/work'), 300, 'por',3,1,'',{})
        with patch('backend.engine.model_identity', return_value={'por':'a'}): first = cache_key_material('source', cfg)
        with patch('backend.engine.model_identity', return_value={'por':'b'}): second = cache_key_material('source', cfg)
        self.assertNotEqual(first, second)
        with patch('backend.engine.model_identity', return_value={'por':'a'}): third = cache_key_material('source', replace(cfg, options={'selective_retry':False}))
        self.assertNotEqual(first, third)
        self.assertTrue(first['options']['selective_retry'])

    def test_selective_option_validation(self):
        raw = {'pdf':str(ROOT/'tests/fixtures-v2/rotulos.pdf'), 'output':'/tmp/out.md', 'work_dir':'/tmp/work', 'options':{'selective_retry':'true'}}
        with self.assertRaises(EngineError):validate_config(raw)
        raw['options']['selective_retry'] = False
        self.assertFalse(validate_config(raw).options['selective_retry'])

    def test_information_only_process_and_cache_are_not_reviewed(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            cfg = ConversionConfig(ROOT/'tests/fixtures-v2/rotulos.pdf', work/'out.md',work,300,'por',3,1,'',{'selective_retry':True})
            mock_result = {'text':'Texto legível', 'statistics':GOOD, 'review_reasons_extra':['OSD indisponível; OCR original preservado'], 'chosen_model':'tessdata_best', 'chosen_psm':11, 'second_pass':{'triggered':True}, 'candidates':[]}
            with Store(work) as store:
                store.initialize(1)
                recognize = Mock(return_value=mock_result)
                with patch('backend.engine.render_page', return_value=Image.new('RGB',(40,40),'white')), patch('backend.engine.native_character_count',return_value=0), patch('backend.engine._quality_module', return_value=SimpleNamespace(recognize_page=recognize)):
                    result = process_page(None,page=1,total=1,cfg=cfg,source_sha='a',config_sha='b',tesseract='/usr/bin/tesseract',store=store,progress=lambda *args:None)
                self.assertTrue(recognize.call_args.kwargs['options']['selective_retry'])
                self.assertEqual(result['chosen_model'],'tessdata_best')
                self.assertFalse(store.get(1).review_needed); self.assertFalse(store.get(1).reviewed)
                self.assertTrue(store.get(1).information_alert)
                cached = process_page(None,page=1,total=1,cfg=cfg,source_sha='a',config_sha='b',tesseract='/usr/bin/tesseract',store=store,progress=lambda *args:None)
                self.assertEqual(cached['alerts'],result['alerts'])
                self.assertFalse(store.get(1).reviewed)
                self.assertFalse(store.get(1).review_needed)
            self.assertFalse((work/'page_0001/render.png').exists())


if __name__ == '__main__': unittest.main()
