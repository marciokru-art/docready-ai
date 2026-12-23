#!/usr/bin/env python3
"""Testes unitários do chunking v2, sem dependências externas."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from backend.chunking import (
    CANONICAL_PAGE_SEPARATOR_BYTES,
    ChunkingError,
    _read_range,
    generate_chunks,
    reassemble_chunks,
)


class ChunkingV2Tests(unittest.TestCase):
    """Cenários de contrato e integridade do chunker local."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="pdfmd-chunking-v2-")
        self.root = Path(self.temporary.name)
        self.work = self.root / "work"
        self.output = self.root / "chunks"
        self.work.mkdir()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _write_run(self, pages: int = 1) -> None:
        (self.work / "run.json").write_text(
            json.dumps(
                {
                    "pages": pages,
                    "source_pdf_sha256": "source-secret-is-a-hash",
                    "engine_version": 2,
                }
            ),
            encoding="utf-8",
        )

    def _page(self, number: int, text: str, version: str = "v1") -> None:
        folder = self.work / f"page_{number:04d}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "recognized.txt").write_bytes(text.encode("utf-8"))
        (folder / "result.json").write_text(
            json.dumps(
                {
                    "page": number,
                    "ocr_executed": True,
                    "version": version,
                    "statistics": {"word_count": len(text.split())},
                }
            ),
            encoding="utf-8",
        )

    def test_unicode_canonical_and_byte_identical_reassemble(self) -> None:
        """Unicode permanece válido e o reassemble devolve exatamente os bytes."""
        self._write_run(2)
        first = "Olá, ação — café ☕\n\nparágrafo final"
        second = "Página 2: 日本語 e emoji 🧪"
        self._page(1, first)
        self._page(2, second)
        manifest = generate_chunks(
            self.work,
            self.output,
            {"max_bytes": 180, "overlap_bytes": 7, "max_pages": 2},
        )
        canonical = first.encode() + CANONICAL_PAGE_SEPARATOR_BYTES + second.encode()
        self.assertEqual((self.output / "canonical.txt").read_bytes(), canonical)
        self.assertEqual(manifest["canonical_sha256"], hashlib.sha256(canonical).hexdigest())
        self.assertEqual(reassemble_chunks(self.output / "manifest.json"), canonical)
        self.assertEqual(manifest["coverage_complete"], True)
        self.assertEqual(manifest["pages_ready"], [1, 2])

    def test_small_budget_keeps_utf8_boundaries(self) -> None:
        """Orçamento pequeno divide caracteres somente entre code points."""
        self._write_run(1)
        text = "😀" * 32
        self._page(1, text)
        manifest = generate_chunks(self.work, self.output, {"max_bytes": 78})
        self.assertGreater(len(manifest["ranges"]), 1)
        rebuilt = reassemble_chunks(self.output / "manifest.json")
        self.assertEqual(rebuilt, text.encode())
        for entry in manifest["ranges"]:
            data = (self.output / entry["name"]).read_bytes()
            payload = data[entry["payload_start"] : entry["payload_end"]]
            payload[entry["primary_offset"] :].decode("utf-8")
            self.assertLessEqual(entry["budget_used"], manifest["limits"]["budget"])

    def test_overlap_is_metadata_and_not_duplicated(self) -> None:
        """Overlap é repetido no Markdown, mas removido uma única vez no rebuild."""
        self._write_run(1)
        text = "\n\n".join(f"parágrafo {number} — conteúdo longo" for number in range(20))
        self._page(1, text)
        manifest = generate_chunks(self.work, self.output, {"max_bytes": 130, "overlap_bytes": 12})
        self.assertGreater(len(manifest["ranges"]), 1)
        self.assertEqual(manifest["ranges"][0]["overlap_bytes"], 0)
        self.assertTrue(any(item["overlap_bytes"] > 0 for item in manifest["ranges"][1:]))
        self.assertEqual(reassemble_chunks(self.output / "manifest.json"), text.encode())

    def test_oversized_fenced_block_is_explicitly_split(self) -> None:
        """Bloco maior que o orçamento é dividido com metadata explícita."""
        self._write_run(1)
        text = "```text\n" + ("linha com tabela | valor\n" * 60) + "```\n"
        self._page(1, text)
        manifest = generate_chunks(self.work, self.output, {"max_bytes": 110})
        oversized = [item for item in manifest["ranges"] if item["oversized"]]
        self.assertTrue(oversized)
        self.assertTrue(any(item["oversized_block"] for item in oversized))
        self.assertEqual(reassemble_chunks(self.output / "manifest.json"), text.encode())
        for item in oversized:
            self.assertIn("split_reason", item["oversized_block"])

    def test_corrupted_chunk_is_rejected(self) -> None:
        """Hash do arquivo, payload e canonical impedem reconstrução corrompida."""
        self._write_run(1)
        self._page(1, "texto suficiente para produzir mais de um chunk " * 10)
        manifest = generate_chunks(self.work, self.output, {"max_bytes": 100})
        target = self.output / manifest["ranges"][0]["name"]
        data = bytearray(target.read_bytes())
        data[-1] ^= 0x01
        target.write_bytes(data)
        with self.assertRaises(ChunkingError):
            reassemble_chunks(self.output / "manifest.json")

    def test_partial_publication_is_opt_in(self) -> None:
        """Sem publish_partial não há chunks; com a opção, páginas prontas são publicadas."""
        self._write_run(2)
        self._page(1, "página pronta")
        first = generate_chunks(self.work, self.output, {})
        self.assertFalse(first["coverage_complete"])
        self.assertFalse(first["published"])
        self.assertEqual(list(self.output.glob("chunk-*.md")), [])

        second = generate_chunks(self.work, self.output, {"publish_partial": True})
        self.assertFalse(second["coverage_complete"])
        self.assertTrue(second["published"])
        self.assertEqual(second["pages_ready"], [1])
        self.assertTrue(list(self.output.glob("chunk-*.md")))
        self.assertEqual(reassemble_chunks(self.output / "manifest.json"), "página pronta".encode("utf-8"))

    def test_reservation_must_leave_positive_budget(self) -> None:
        """Reservas que consomem todo o contexto são rejeitadas."""
        self._write_run(1)
        self._page(1, "texto")
        with self.assertRaises(ChunkingError):
            generate_chunks(
                self.work,
                self.output,
                {
                    "max_bytes": 20,
                    "reserve_prompt": 8,
                    "reserve_response": 7,
                    "overhead": 3,
                    "safety_margin": 2,
                },
            )

    def test_revision_writes_invalidation_marker(self) -> None:
        """Mudança de versão/texto cria marker sem vazar conteúdo privado."""
        self._write_run(1)
        self._page(1, "versão original", "v1")
        generate_chunks(self.work, self.output, {})
        self._page(1, "versão revisada", "v2")
        manifest = generate_chunks(self.work, self.output, {})
        marker = self.output / "invalidated.marker"
        self.assertTrue(marker.is_file())
        marker_value = json.loads(marker.read_text(encoding="utf-8"))
        self.assertEqual(marker_value["changed_pages"], [1])
        self.assertEqual(manifest["invalidated_marker"], marker.name)
        self.assertNotIn("versão revisada", marker.read_text(encoding="utf-8"))

    def test_hash_revision_invalidates_even_with_same_version(self) -> None:
        """Hash reconhecido detecta revisão quando o motor repete a versão."""
        self._write_run(1)
        self._page(1, "primeiro texto", "stable-version")
        generate_chunks(self.work, self.output, {})
        self._page(1, "texto editado", "stable-version")
        generate_chunks(self.work, self.output, {})
        marker = json.loads((self.output / "invalidated.marker").read_text(encoding="utf-8"))
        self.assertEqual(marker["changed_pages"], [1])

    def test_range_reader_is_bounded_to_requested_slice(self) -> None:
        """Helper de leitura não precisa carregar o arquivo canônico inteiro."""
        source = self.root / "large-canonical.txt"
        source.write_bytes(b"a" * (2 * 1024 * 1024) + b"fim")
        selected = _read_range(source, 1_000_003, 1_000_003 + 4097)
        self.assertEqual(selected, b"a" * 4097)

    def test_bytes_only_is_explicitly_not_tokens(self) -> None:
        """O manifesto registra a limitação de bytes_only."""
        self._write_run(1)
        self._page(1, "bytes")
        manifest = generate_chunks(self.work, self.output, {"tokenizer": "bytes_only"})
        self.assertEqual(manifest["tokenizer"], "bytes_only")
        self.assertIn("não garante tokens", manifest["limits"]["tokenizer_note"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
