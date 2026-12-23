from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from backend.quality import _quality_is_low, recognize_page


TSV_HEADER = "page_num\tlevel\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"


def tsv_for(*rows: tuple[int, int, int, int, float, str]) -> str:
    data = [TSV_HEADER]
    for block, paragraph, line, word, confidence, text in rows:
        data.append(f"1\t5\t{block}\t{paragraph}\t{line}\t{word}\t{word * 90}\t20\t80\t20\t{confidence}\t{text}\n")
    return "".join(data)


class SelectiveRunner:
    def __init__(self, outputs: dict[tuple[str, int], str], *, osd: str = "", failures: set[tuple[str, int]] | None = None) -> None:
        self.outputs = outputs
        self.osd = osd
        self.failures = failures or set()
        self.commands: list[list[str]] = []

    def __call__(self, command, timeout=None, label=None):
        command = list(command)
        self.commands.append(command)
        base = Path(command[2])
        if "osd" in command:
            if self.osd:
                base.with_suffix(".osd").write_text(self.osd, encoding="utf-8")
            return None
        model = "tessdata_best" if "--tessdata-dir" in command else "tessdata_fast"
        psm = int(command[command.index("--psm") + 1])
        if (model, psm) in self.failures:
            raise RuntimeError("simulated OCR failure with a path that must not escape")
        key = ("rotation", psm) if "rotation" in Path(command[1]).stem and ("rotation", psm) in self.outputs else (model, psm)
        value = self.outputs.get(key, self.outputs.get((model, -1), tsv_for((1, 1, 1, 1, 80, "fallback"))))
        base.with_suffix(".tsv").write_text(value, encoding="utf-8")
        base.with_suffix(".txt").write_text("\n".join(row.split("\t")[-1] for row in value.splitlines()[1:]) + "\n", encoding="utf-8")
        return None


class SelectiveV2Tests(unittest.TestCase):
    def make_best(self) -> Path:
        folder = Path(tempfile.mkdtemp(prefix="quality-best-"))
        (folder / "por.traineddata").write_bytes(b"por")
        (folder / "eng.traineddata").write_bytes(b"eng")
        return folder

    def test_good_page_does_not_retry_and_missing_options_keep_fast_contract(self):
        runner = SelectiveRunner({("tessdata_fast", 3): tsv_for((1, 1, 1, 1, 96, "Página boa 2026"))})
        with tempfile.TemporaryDirectory() as output:
            result = recognize_page(
                Image.new("RGB", (180, 80), "white"), page=1, tesseract="/absolute/tesseract", lang="por", psm=3,
                output_dir=output, options={"selective_retry": True, "_run_checked": runner},
            )
        self.assertEqual(result["attempts"], 1)
        self.assertFalse(result["second_pass"]["triggered"])
        self.assertEqual(result["chosen_model"], "tessdata_fast")
        self.assertEqual(len(runner.commands), 1)

    def test_quality_thresholds_match_release(self):
        self.assertTrue(_quality_is_low({"word_count": 1, "mean_confidence": 74, "low_confidence_fraction": 0}, "x"))
        self.assertTrue(_quality_is_low({"word_count": 1, "mean_confidence": 75, "low_confidence_fraction": 0.16}, "x"))
        self.assertFalse(_quality_is_low({"word_count": 1, "mean_confidence": 75, "low_confidence_fraction": 0.15}, "x"))

    def test_best_candidates_use_oem1_same_and_alternate_psm(self):
        best = self.make_best()
        baseline = tsv_for((1, 1, 1, 1, 35, "texto base"))
        better = tsv_for((1, 1, 1, 1, 98, "texto base melhor"))
        runner = SelectiveRunner({("tessdata_fast", 3): baseline, ("tessdata_best", 3): better, ("tessdata_best", 11): better})
        with tempfile.TemporaryDirectory() as output:
            result = recognize_page(
                Image.new("RGB", (220, 80), "white"), page=2, tesseract="/absolute/tesseract", lang="por", psm=3,
                output_dir=output, options={"selective_retry": True, "_best_tessdata_dir": str(best), "_run_checked": runner},
            )
        ocr = [command for command in runner.commands if "osd" not in command]
        best_commands = [command for command in ocr if "--tessdata-dir" in command]
        self.assertEqual([int(command[command.index("--psm") + 1]) for command in best_commands], [3, 11])
        for command in best_commands:
            self.assertEqual(command[command.index("--oem") + 1], "1")
            self.assertEqual(command[command.index("--tessdata-dir") + 1], str(best))
        self.assertEqual(result["chosen_model"], "tessdata_best")
        self.assertTrue(result["second_pass"]["selected"])
        self.assertEqual(result["attempts"], 3)

    def test_osd_is_separate_but_total_ocr_is_capped_at_four(self):
        best = self.make_best()
        low = tsv_for((1, 1, 1, 1, 35, "base"))
        high = tsv_for((1, 1, 1, 1, 98, "base recovered"))
        runner = SelectiveRunner({("tessdata_fast", 3): low, ("rotation", 3): high, ("tessdata_fast", 11): high, ("tessdata_best", 3): high, ("tessdata_best", 11): high}, osd="Rotate: 90\nOrientation confidence: 30\n")
        with tempfile.TemporaryDirectory() as output:
            result = recognize_page(
                Image.new("RGB", (80, 180), "white"), page=3, tesseract="/absolute/tesseract", lang="por", psm=3,
                output_dir=output, options={"selective_retry": True, "orientation": True, "_best_tessdata_dir": str(best), "_run_checked": runner},
            )
        self.assertEqual(result["attempts"], 4)
        self.assertEqual(len([command for command in runner.commands if "osd" not in command]), 4)
        self.assertEqual(len(runner.commands), 5)
        self.assertFalse(result["second_pass"]["selected"])
        self.assertEqual(next(candidate["source"] for candidate in result["candidates"] if candidate["selected"]), "osd_rotation")

    def test_missing_best_uses_fast_alternate_with_informative_fallback(self):
        low = tsv_for((1, 1, 1, 1, 35, "base"))
        high = tsv_for((1, 1, 1, 1, 98, "base recuperado"))
        runner = SelectiveRunner({("tessdata_fast", 3): low, ("tessdata_fast", 11): high})
        with tempfile.TemporaryDirectory() as output:
            result = recognize_page(
                Image.new("RGB", (180, 80), "white"), page=4, tesseract="/absolute/tesseract", lang="por", psm=3,
                output_dir=output, options={"selective_retry": True, "_best_tessdata_dir": "/missing/best", "_run_checked": runner},
            )
        self.assertTrue(result["second_pass"]["triggered"])
        self.assertTrue(result["second_pass"]["attempted"])
        self.assertFalse(result["second_pass"]["model_available"])
        self.assertEqual(result["chosen_psm"], 11)
        self.assertTrue(any(message.startswith("Segunda passagem") for message in result["review_reasons_extra"]))
        self.assertNotIn("missing", " ".join(result["review_reasons_extra"]))

    def test_worse_candidate_is_rejected_without_replacing_base(self):
        best = self.make_best()
        baseline = tsv_for((1, 1, 1, 1, 35, "esta é uma referência textual longa"))
        worse = tsv_for((1, 1, 1, 1, 99, "curto"))
        runner = SelectiveRunner({("tessdata_fast", 3): baseline, ("tessdata_best", 3): worse, ("tessdata_best", 11): worse})
        with tempfile.TemporaryDirectory() as output:
            result = recognize_page(
                Image.new("RGB", (280, 80), "white"), page=5, tesseract="/absolute/tesseract", lang="por", psm=3,
                output_dir=output, options={"selective_retry": True, "_best_tessdata_dir": str(best), "_run_checked": runner},
            )
        self.assertEqual(result["chosen_model"], "tessdata_fast")
        self.assertIn("referência", result["text"])
        self.assertTrue(any(item.get("rejected_reason") for item in result["candidates"] if item["model"] == "tessdata_best"))

    def test_numeric_disagreement_is_visible_and_first_pass_is_persisted(self):
        best = self.make_best()
        baseline = tsv_for((1, 1, 1, 1, 92, "Valor"), (1, 1, 1, 2, 92, "1234"))
        changed = tsv_for((1, 1, 1, 1, 96, "Valor"), (1, 1, 1, 2, 96, "9999"))
        runner = SelectiveRunner({("tessdata_fast", 3): baseline, ("tessdata_best", 3): changed, ("tessdata_best", 11): changed})
        image = Image.new("RGB", (180, 80), "white")
        digest = hashlib.sha256(image.tobytes()).hexdigest()
        with tempfile.TemporaryDirectory() as output:
            result = recognize_page(
                image, page=6, tesseract="/absolute/tesseract", lang="por", psm=3,
                output_dir=output, options={"selective_retry": True, "_native_character_count": 500, "_best_tessdata_dir": str(best), "_run_checked": runner},
            )
            self.assertTrue((Path(output) / "quality_page_0006_first.tsv").is_file())
            self.assertIn("1234", (Path(output) / "quality_page_0006_first.txt").read_text(encoding="utf-8"))
        self.assertEqual(hashlib.sha256(image.tobytes()).hexdigest(), digest)
        self.assertIn("1234", result["text"])
        self.assertTrue(any(message.startswith("Divergência numérica entre passagens") for message in result["review_reasons_extra"]))


if __name__ == "__main__":
    unittest.main()
