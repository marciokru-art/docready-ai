#!/usr/bin/env python3
"""Índice SQLite do cache PDF -> Markdown.

O store contém somente estado/índice de páginas. O texto OCR fica em
``page_XXXX/recognized.txt`` e os metadados da página em ``result.json``;
nenhum método deste módulo agrega os textos do documento em memória.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional


SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
    page INTEGER PRIMARY KEY,
    status TEXT NOT NULL,
    review_needed INTEGER NOT NULL DEFAULT 0,
    reviewed INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1,
    label TEXT,
    error TEXT
)
"""


class StoreError(RuntimeError):
    """Erro controlado ao abrir ou atualizar o índice."""


@dataclass(frozen=True)
class PageRow:
    page: int
    status: str
    review_needed: bool
    reviewed: bool
    version: int
    label: Optional[str]
    error: Optional[str]
    text_alert: bool = False
    structure_alert: bool = False
    information_alert: bool = False

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "PageRow":
        return cls(
            page=int(row["page"]),
            status=str(row["status"]),
            review_needed=bool(row["review_needed"]),
            reviewed=bool(row["reviewed"]),
            version=int(row["version"]),
            label=None if row["label"] is None else str(row["label"]),
            error=None if row["error"] is None else str(row["error"]),
            text_alert=bool(row["text_alert"]),
            structure_alert=bool(row["structure_alert"]),
            information_alert=bool(row["information_alert"]),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "status": self.status,
            "review_needed": self.review_needed,
            "reviewed": self.reviewed,
            "version": self.version,
            "label": self.label,
            "error": self.error,
            "text_alert": self.text_alert,
            "structure_alert": self.structure_alert,
            "information_alert": self.information_alert,
        }


class Store:
    """Conexão pequena e thread-safe o suficiente para convert/review concorrentes.

    Cada instância mantém uma conexão própria. SQLite coordena processos por
    arquivo; WAL permite que revisão leia/atualize uma página pronta enquanto o
    processo de conversão continua trabalhando em outras páginas.
    """

    def __init__(self, work_dir: Path | str):
        self.work_dir = Path(work_dir).expanduser().resolve()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.work_dir / "index.sqlite3"
        try:
            self.connection = sqlite3.connect(
                str(self.path), timeout=30.0, isolation_level=None, check_same_thread=False
            )
            self.connection.row_factory = sqlite3.Row
            self.connection.execute("PRAGMA busy_timeout=30000")
            mode = str(self.connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower()
            if mode != "wal":
                raise StoreError("SQLite não aceitou o modo WAL.")
            self.connection.execute("PRAGMA synchronous=NORMAL")
            self.connection.execute(SCHEMA)
            # Additive migration: legacy review flags remain conservative;
            # no recognized text or manual review is changed.
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                columns = {row[1] for row in self.connection.execute("PRAGMA table_info(pages)")}
                for category in ("text", "structure", "information"):
                    name = f"{category}_alert"
                    if name not in columns:
                        self.connection.execute(f"ALTER TABLE pages ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
                        if category == "text":
                            self.connection.execute("UPDATE pages SET text_alert=review_needed")
                self.connection.execute("COMMIT")
            except sqlite3.Error:
                self.connection.execute("ROLLBACK")
                raise
        except (sqlite3.Error, OSError) as exc:
            try:
                self.connection.close()
            except Exception:
                pass
            raise StoreError("Não foi possível abrir o índice SQLite do work_dir.") from exc

    def close(self) -> None:
        try:
            self.connection.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, _type: Any, _value: Any, _traceback: Any) -> None:
        self.close()

    def _transaction(self, statements: Iterable[tuple[str, tuple[Any, ...]]]) -> None:
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            for sql, params in statements:
                self.connection.execute(sql, params)
            self.connection.execute("COMMIT")
        except sqlite3.Error as exc:
            try:
                self.connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise StoreError("Não foi possível atualizar o índice SQLite.") from exc

    def initialize(self, total: int, labels: Optional[dict[int, str]] = None) -> None:
        if total < 1:
            raise StoreError("O índice exige ao menos uma página.")
        labels = labels or {}
        statements: list[tuple[str, tuple[Any, ...]]] = []
        for page in range(1, total + 1):
            label = labels.get(page)
            statements.append(
                (
                    "INSERT OR IGNORE INTO pages(page,status,review_needed,reviewed,version,label,error) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (page, "pending", 0, 0, 1, label, None),
                )
            )
            if label is not None:
                statements.append(("UPDATE pages SET label=? WHERE page=? AND (label IS NULL OR label='')", (label, page)))
        self._transaction(statements)

    def get(self, page: int) -> Optional[PageRow]:
        try:
            row = self.connection.execute("SELECT * FROM pages WHERE page=?", (page,)).fetchone()
        except sqlite3.Error as exc:
            raise StoreError("Não foi possível consultar o índice SQLite.") from exc
        return PageRow.from_row(row) if row is not None else None

    def list_pages(
        self,
        *,
        offset: int = 0,
        limit: int = 100,
        only_review: bool = False,
        ready_only: bool = False,
        alert_category: str = "",
    ) -> list[PageRow]:
        if offset < 0 or limit < 1 or limit > 100:
            raise StoreError("offset deve ser não negativo e limit deve estar entre 1 e 100.")
        where = self._filter_where(only_review, ready_only, alert_category)
        try:
            rows = self.connection.execute(
                f"SELECT * FROM pages{where} ORDER BY page LIMIT ? OFFSET ?", (limit, offset)
            ).fetchall()
        except sqlite3.Error as exc:
            raise StoreError("Não foi possível consultar o índice SQLite.") from exc
        return [PageRow.from_row(row) for row in rows]

    @staticmethod
    def _filter_where(only_review: bool, ready_only: bool, alert_category: str = "") -> str:
        if alert_category not in ("", "text", "structure", "information"):
            raise StoreError("Categoria de alerta inválida.")
        conditions = []
        if alert_category:
            conditions.append(f"{alert_category}_alert=1")
        if only_review:
            conditions.append("review_needed=1 AND reviewed=0")
        if ready_only:
            conditions.append("status='ready'")
        return " WHERE " + " AND ".join(conditions) if conditions else ""

    def matched_total(self, *, only_review: bool = False, ready_only: bool = False, alert_category: str = "") -> int:
        where = self._filter_where(only_review, ready_only, alert_category)
        try:
            return int(self.connection.execute(f"SELECT COUNT(*) FROM pages{where}").fetchone()[0])
        except sqlite3.Error as exc:
            raise StoreError("Não foi possível contar as páginas filtradas.") from exc

    def count(self, *, status: Optional[str] = None) -> int:
        try:
            if status is None:
                row = self.connection.execute("SELECT COUNT(*) AS n FROM pages").fetchone()
            else:
                row = self.connection.execute("SELECT COUNT(*) AS n FROM pages WHERE status=?", (status,)).fetchone()
        except sqlite3.Error as exc:
            raise StoreError("Não foi possível contar o índice SQLite.") from exc
        return int(row["n"])

    def total(self) -> int:
        return self.count()

    def set_processing(self, page: int) -> None:
        self._transaction(
            [("UPDATE pages SET status=?,error=NULL WHERE page=?", ("processing", page))]
        )

    def set_ready(
        self,
        page: int,
        *,
        review_needed: bool,
        reviewed: bool = False,
        version: Optional[int] = None,
        error: Optional[str] = None,
        text_alert: Optional[bool] = None,
        structure_alert: bool = False,
        information_alert: bool = False,
    ) -> None:
        if version is None:
            current = self.get(page)
            version = current.version if current else 1
        self._transaction(
            [
                (
                    "UPDATE pages SET status=?,review_needed=?,reviewed=?,version=?,error=?,text_alert=?,structure_alert=?,information_alert=? WHERE page=?",
                    ("ready", int(review_needed), int(reviewed), int(version), error, int(review_needed if text_alert is None else text_alert), int(structure_alert), int(information_alert), page),
                )
            ]
        )

    def set_failed(self, page: int, error: str) -> None:
        self._transaction(
            [("UPDATE pages SET status=?,error=? WHERE page=?", ("failed", str(error)[:2000], page))]
        )

    def mark_reviewed(self, page: int, *, review_needed: bool, version: Optional[int] = None) -> PageRow:
        current = self.get(page)
        if current is None:
            raise StoreError("Página não consta no índice SQLite.")
        next_version = max(current.version + 1, int(version or 0))
        self._transaction(
            [
                (
                    "UPDATE pages SET status=?,review_needed=?,reviewed=1,version=?,error=NULL WHERE page=?",
                    ("ready", int(review_needed), next_version, page),
                )
            ]
        )
        updated = self.get(page)
        if updated is None:  # pragma: no cover - impossível após UPDATE bem-sucedido
            raise StoreError("Página desapareceu do índice SQLite.")
        return updated

    def compact_report(self, *, total: Optional[int] = None, failures_limit: int = 20) -> dict[str, Any]:
        total = int(total if total is not None else self.total())
        try:
            counts = self.connection.execute(
                "SELECT status,COUNT(*) AS n FROM pages GROUP BY status"
            ).fetchall()
            review_rows = self.connection.execute(
                "SELECT page FROM pages WHERE review_needed=1 AND reviewed=0 ORDER BY page"
            ).fetchall()
            reviewed_rows = self.connection.execute(
                "SELECT page FROM pages WHERE reviewed=1 ORDER BY page"
            ).fetchall()
            alert_pages = {category: [int(row[0]) for row in self.connection.execute(f"SELECT page FROM pages WHERE {category}_alert=1 ORDER BY page")] for category in ("text", "structure", "information")}
            failure_rows = self.connection.execute(
                "SELECT page,error FROM pages WHERE status='failed' ORDER BY page LIMIT ?", (failures_limit,)
            ).fetchall()
            failure_count = int(
                self.connection.execute("SELECT COUNT(*) AS n FROM pages WHERE status='failed'").fetchone()["n"]
            )
        except sqlite3.Error as exc:
            raise StoreError("Não foi possível gerar o relatório compacto.") from exc
        by_status = {str(row["status"]): int(row["n"]) for row in counts}
        completed = by_status.get("ready", 0)
        failures = [{"page": int(row["page"]), "error": str(row["error"] or "Falha sem mensagem")} for row in failure_rows]
        result: dict[str, Any] = {
            "pages": total,
            "ocr_pages_completed": completed,
            "ocr_pages_failed": failure_count,
            "coverage_complete": completed == total and failure_count == 0,
            "review_pages": [int(row["page"]) for row in review_rows],
            "reviewed_pages": [int(row["page"]) for row in reviewed_rows],
            "alert_pages": alert_pages,
            "alert_counts": {key: len(value) for key, value in alert_pages.items()},
            "counts": {key: by_status.get(key, 0) for key in ("pending", "processing", "ready", "failed")},
        }
        if failure_count:
            result["failures"] = failures
            if failure_count > len(failures):
                result["failures_truncated"] = True
        return result

    def page_numbers(self, *, only_review: bool = False) -> list[int]:
        where = " WHERE review_needed=1" if only_review else ""
        try:
            rows = self.connection.execute(f"SELECT page FROM pages{where} ORDER BY page").fetchall()
        except sqlite3.Error as exc:
            raise StoreError("Não foi possível consultar as páginas do índice.") from exc
        return [int(row["page"]) for row in rows]


def open_store(work_dir: Path | str) -> Store:
    return Store(work_dir)


__all__ = ["PageRow", "SCHEMA", "Store", "StoreError", "open_store"]
