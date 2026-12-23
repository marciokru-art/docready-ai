from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from backend.quality import _detect_tables, extract_events, recognize_page, transform_for_preview


TSV_HEADER = "page_num\tlevel\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"


def tsv_for(*rows: tuple[int, int, int, int, int, int, float, str]) -> str:
    """Rows are block, paragraph, line, word, left, top, confidence, text."""
    data = [TSV_HEADER]
    for block, paragraph, line, word, left, top, confidence, text in rows:
        data.append(f"1\t5\t{block}\t{paragraph}\t{line}\t{word}\t{left}\t{top}\t80\t20\t{confidence}\t{text}\n")
    return "".join(data)


class FakeTesseract:
    def __init__(self, outputs: list[str], *, osd: str = "") -> None:
        self.outputs = outputs
        self.osd = osd
        self.commands: list[list[str]] = []

    def __call__(self, command, timeout=None, label=None):
        self.commands.append(list(command))
        base = Path(command[2])
        if "osd" in command:
            if self.osd:
                base.with_suffix(".osd").write_text(self.osd, encoding="utf-8")
            return None
        index = sum(1 for command_item in self.commands if "osd" not in command_item)
        tsv = self.outputs[min(index - 1, len(self.outputs) - 1)]
        base.with_suffix(".tsv").write_text(tsv, encoding="utf-8")
        base.with_suffix(".txt").write_text("\n".join(row.split("\t")[-1] for row in tsv.splitlines()[1:]) + "\n", encoding="utf-8")
        return None


class QualityV2Tests(unittest.TestCase):
    def test_contract_always_ocr_original_first_and_persists_selected_artifacts(self):
        original_tsv = tsv_for((1, 1, 1, 1, 20, 20, 35, "base"))
        enhanced_tsv = tsv_for((1, 1, 1, 1, 20, 20, 98, "melhor"), (1, 1, 1, 2, 150, 20, 98, "texto"))
        fake = FakeTesseract([original_tsv, enhanced_tsv])
        image = Image.new("RGB", (240, 100), "white")
        with tempfile.TemporaryDirectory() as folder:
            result = recognize_page(
                image,
                page=1,
                tesseract="/absolute/fake-tesseract",
                lang="por",
                psm=3,
                output_dir=folder,
                options={"enhance": True, "_run_checked": fake},
            )
            ocr_commands = [command for command in fake.commands if "osd" not in command]
            self.assertGreaterEqual(len(ocr_commands), 1)
            first_input = Path(ocr_commands[0][1])
            self.assertIn("attempt_01_original", first_input.name)
            self.assertEqual(result["chosen_psm"], 3)
            self.assertEqual(result["dimensions"], {"width": 240, "height": 100})
            self.assertIn("weighted_characters", result["statistics"])
            self.assertIn("confidence", result["words"][0])
            self.assertLessEqual(result["attempts"], 4)
            self.assertTrue((Path(folder) / "quality_page_0001.tsv").is_file())
            self.assertTrue((Path(folder) / "quality_page_0001.json").is_file())
            self.assertIn("texto", result["text"])

    def test_orientation_osd_is_conservative_and_preview_uses_same_cardinal_rotation(self):
        image = Image.new("RGB", (30, 10), "white")
        image.putpixel((2, 3), (0, 0, 0))
        baseline_tsv = tsv_for((1, 1, 1, 1, 1, 1, 40, "base"))
        rotated_tsv = tsv_for(
            (1, 1, 1, 1, 1, 1, 96, "rotacionado"),
            (1, 1, 1, 2, 80, 1, 96, "melhor"),
        )
        fake = FakeTesseract([baseline_tsv, rotated_tsv], osd="Rotate: 90\nOrientation confidence: 32.0\n")
        with tempfile.TemporaryDirectory() as folder:
            result = recognize_page(
                image,
                page=2,
                tesseract="/absolute/fake-tesseract",
                lang="por",
                psm=3,
                output_dir=folder,
                options={"orientation": True, "_run_checked": fake},
            )
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(result["dimensions"], {"width": 10, "height": 30})
        self.assertEqual(result["transformations"][0]["type"], "rotation")
        preview = transform_for_preview(image, result["transformations"])
        self.assertEqual(preview.size, (10, 30))
        preview.close()

    def test_events_keep_physical_number_and_only_unambiguous_dates(self):
        lines = [
            {"text": "Evento 007 - 31/01/2026 - Juntada de petição", "bbox": {"left": 10, "top": 100, "width": 300, "height": 20}, "word_indices": []},
            {"text": "Movimentação 12 - 1/2/26 - data ambígua", "bbox": {"left": 10, "top": 130, "width": 300, "height": 20}, "word_indices": []},
            {"text": "SENTENÇA", "bbox": {"left": 10, "top": 160, "width": 200, "height": 20}, "word_indices": []},
        ]
        events = extract_events("", page=9, lines=lines, words=[])
        identified = [event for event in events if event["status"] == "identificado_no_documento"]
        suggested = [event for event in events if event["status"] == "sugerido"]
        self.assertEqual(identified[0]["id"], "007")
        self.assertEqual(identified[0]["date"], "2026-01-31")
        self.assertIsNone(identified[1]["date"])
        self.assertEqual(suggested[0]["status"], "sugerido")
        self.assertEqual(identified[0]["page"], 9)
        self.assertEqual(identified[0]["evidence"], "Evento 007 - 31/01/2026 - Juntada de petição")

    def test_pillow_grid_detector_returns_cells_and_markdown_without_replacing_linear_text(self):
        image = Image.new("RGB", (420, 260), "white")
        draw = ImageDraw.Draw(image)
        for x in (20, 180, 400):
            draw.line((x, 20, x, 230), fill="black", width=3)
        for y in (20, 110, 230):
            draw.line((20, y, 400, y), fill="black", width=3)
        words = [
            {"text": "A", "confidence": 96, "left": 45, "top": 45, "width": 20, "height": 20},
            {"text": "B", "confidence": 95, "left": 210, "top": 45, "width": 20, "height": 20},
            {"text": "C", "confidence": 94, "left": 45, "top": 140, "width": 20, "height": 20},
            {"text": "D", "confidence": 93, "left": 210, "top": 140, "width": 20, "height": 20},
        ]
        tables = _detect_tables(image, words)
        self.assertTrue(tables)
        self.assertEqual(tables[0]["rows"], 2)
        self.assertEqual(tables[0]["columns"], 2)
        self.assertIn("|", tables[0]["table"])
        self.assertEqual(len(tables[0]["cells"]), 4)

    @unittest.skipUnless(shutil.which("tesseract"), "Tesseract não instalado")
    def test_real_tesseract_fixture_when_language_is_available(self):
        languages = subprocess.run([shutil.which("tesseract"), "--list-langs"], capture_output=True, text=True, check=False).stdout
        language = "por" if "por" in languages.split() else "eng" if "eng" in languages.split() else None
        if language is None:
            self.skipTest("modelo por/eng não instalado")
        with tempfile.TemporaryDirectory() as folder:
            image = Image.new("RGB", (800, 180), "white")
            draw = ImageDraw.Draw(image)
            draw.text((30, 60), "Texto de teste 2026", fill="black", font=ImageFont.load_default())
            executable = shutil.which("tesseract")
            self.assertIsNotNone(executable)
            result = recognize_page(
                image,
                page=1,
                tesseract=os.path.abspath(executable),
                lang=language,
                psm=6,
                output_dir=folder,
                options={},
            )
            self.assertIsInstance(result["text"], str)
            self.assertGreaterEqual(result["statistics"]["word_count"], 1)
            self.assertTrue((Path(folder) / "quality_page_0001.tsv").is_file())


if __name__ == "__main__":
    unittest.main()
