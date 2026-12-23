#!/usr/bin/env python3
"""Regressões do arranque 2.0.0 sob Python isolado (-I).

Os testes só usam as fixtures públicas do repositório. O relatório produzido ao
executar este módulo não inclui caminhos absolutos nem conteúdo de documentos.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "backend" / "engine.py"
BOOTSTRAP = ROOT / "backend" / "bootstrap.py"
FIXTURE = ROOT / "tests" / "fixtures-v2" / "sintetico.pdf"
REPORT = ROOT / "build" / "test-results" / "v2" / "startup-isolated.json"
BEFORE_FIX_EVIDENCE = [
    "ImportError: attempted relative import with no known parent package",
    "ModuleNotFoundError: No module named 'store'",
]


def _run(*args: str | Path, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    """Execute a child with isolated Python and return captured text."""
    return subprocess.run(
        [sys.executable, "-I", *[str(value) for value in args]],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _last_json(stdout: str) -> dict[str, Any] | None:
    for line in reversed(stdout.splitlines()):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


class StartupV2Tests(unittest.TestCase):
    results: dict[str, Any] = {}
    temp: tempfile.TemporaryDirectory[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = tempfile.TemporaryDirectory(prefix="pdfmd-startup-v2-")
        cls.results = {
            "status": "running",
            "platform": sys.platform,
            "architecture": os.uname().machine if hasattr(os, "uname") else os.name,
            "python_isolated": True,
            "fixture": "tests/fixtures-v2/sintetico.pdf",
            "before_fix_evidence": BEFORE_FIX_EVIDENCE,
            "checks": {},
        }

    @classmethod
    def tearDownClass(cls) -> None:
        cls.results["status"] = "passed" if all(
            item.get("status") == "passed" for item in cls.results["checks"].values()
        ) else "failed"
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(cls.results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(REPORT, 0o600)
        cls.temp.cleanup()

    def _record(
        self,
        name: str,
        process: subprocess.CompletedProcess[str],
        *,
        expected_returncode: int = 0,
        **extra: Any,
    ) -> None:
        self.results["checks"][name] = {
            "status": "passed" if process.returncode == expected_returncode else "failed",
            "returncode": process.returncode,
            **extra,
        }

    def test_help_direct_engine_under_isolated_python(self) -> None:
        process = _run(ENGINE, "--help")
        self._record("help_engine", process, usage_visible="usage:" in process.stdout.lower())
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn("usage:", process.stdout.lower())
        self.assertIn("convert", process.stdout)

    def test_help_bootstrap_under_isolated_python(self) -> None:
        process = _run(BOOTSTRAP, "--help")
        self._record("help_bootstrap", process, usage_visible="usage:" in process.stdout.lower())
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn("usage:", process.stdout.lower())
        self.assertIn("inspect", process.stdout)

    def test_inspect_fixture_through_engine_and_bootstrap(self) -> None:
        direct = _run(ENGINE, "inspect", "--pdf", FIXTURE)
        direct_value = _last_json(direct.stdout)
        self._record(
            "inspect_engine",
            direct,
            pagecount=direct_value.get("pagecount") if direct_value else None,
            erro=direct_value.get("erro") if direct_value else None,
        )
        self.assertEqual(direct.returncode, 0, direct.stderr)
        self.assertEqual(direct_value, {"pagecount": 4, "title": "untitled", "erro": None})

        bootstrap = _run(BOOTSTRAP, "inspect", "--pdf", FIXTURE)
        bootstrap_value = _last_json(bootstrap.stdout)
        self._record(
            "inspect_bootstrap",
            bootstrap,
            pagecount=bootstrap_value.get("pagecount") if bootstrap_value else None,
            erro=bootstrap_value.get("erro") if bootstrap_value else None,
        )
        self.assertEqual(bootstrap.returncode, 0, bootstrap.stderr)
        self.assertEqual(bootstrap_value, {"pagecount": 4, "title": "untitled", "erro": None})

    @unittest.skipUnless(
        shutil.which("tesseract") and FIXTURE.is_file(),
        "OCR real requer Tesseract e a fixture sintética",
    )
    def test_convert_fixture_with_real_ocr_through_bootstrap(self) -> None:
        folder = Path(self.temp.name)
        output = folder / "sintetico.md"
        work_dir = folder / "work"
        config = folder / "config.json"
        config.write_text(
            json.dumps(
                {
                    "pdf": str(FIXTURE),
                    "output": str(output),
                    "work_dir": str(work_dir),
                    "dpi": 200,
                    "lang": "por",
                    "psm": 3,
                    "jobs": 1,
                    "password": "",
                    "options": {
                        "enhance": True,
                        "orientation": False,
                        "deskew": False,
                        "structure": False,
                        "events": True,
                    },
                }
            ),
            encoding="utf-8",
        )
        process = _run(
            BOOTSTRAP,
            "--tesseract",
            shutil.which("tesseract") or "/usr/bin/tesseract",
            "convert",
            "--config",
            config,
            timeout=180,
        )
        events = [_last_json(line) for line in process.stdout.splitlines()]
        events = [event for event in events if event is not None]
        complete = next((event for event in events if event.get("type") == "complete"), None)
        self._record(
            "convert_bootstrap_real_ocr",
            process,
            pages=len([event for event in events if event.get("type") == "page_ready"]),
            complete=complete is not None,
            output_created=output.is_file(),
            config_removed=not config.exists(),
        )
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertIsNotNone(complete, process.stdout)
        self.assertTrue(output.is_file())
        self.assertFalse(config.exists(), "configuração que pode conter senha deve ser consumida")
        self.assertEqual(len([event for event in events if event.get("type") == "page_ready"]), 4)
        self.assertIn("## Página 1", output.read_text(encoding="utf-8"))
        report = json.loads((work_dir / "report.json").read_text(encoding="utf-8"))
        self.assertTrue(report["coverage_complete"])

    def test_isolated_bootstrap_without_engine_reports_json_error(self) -> None:
        isolated = Path(self.temp.name) / "bootstrap-isolated"
        isolated.mkdir()
        copied_bootstrap = isolated / "bootstrap.py"
        copied_bootstrap.write_bytes(BOOTSTRAP.read_bytes())
        process = _run(copied_bootstrap, "--help")
        value = _last_json(process.stdout)
        self._record(
            "bootstrap_without_engine",
            process,
            expected_returncode=1,
            json_type=value.get("type") if value else None,
            mentions_missing_engine=bool(value and "No module named 'engine'" in value.get("message", "")),
            traceback_on_stderr="ModuleNotFoundError" in process.stderr,
        )
        self.assertEqual(process.returncode, 1, process.stdout + process.stderr)
        self.assertIsNotNone(value, process.stdout)
        self.assertEqual(value.get("type"), "error")
        self.assertIn("No module named 'engine'", value.get("message", ""))
        self.assertIn("ModuleNotFoundError", process.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
