#!/usr/bin/env python3
"""Chunking local e verificável para o PDF Markdown OCR v2.

Este módulo deliberadamente não conhece o PDF nem faz upload. Ele consome os
checkpoints já produzidos pelo motor em ``work_dir`` e publica, em
``output_dir``, um ``canonical.txt``, arquivos ``chunk-0001.md`` e um
``manifest.json``.

O conteúdo canônico é a concatenação, na ordem das páginas prontas, dos bytes
UTF-8 de cada ``recognized.txt``. Entre duas páginas prontas é escrito sempre o
mesmo separador documentado por :data:`CANONICAL_PAGE_SEPARATOR`; nenhum
separador é inferido do conteúdo das páginas. Assim, o reassemble consegue
reconstruir os bytes exatamente, inclusive quando o texto termina em newline.

``utf8_conservative`` e ``bytes_only`` não são tokenizadores universais. O
primeiro conta bytes UTF-8 como unidades conservadoras para tokenizadores
byte-BPE; essa aproximação não garante o número de tokens de nenhum modelo
específico. O segundo também conta bytes e não faz qualquer garantia de
compatibilidade com tokens. Não há dependência de tiktoken ou de outra
biblioteca externa.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Iterable, Iterator, Optional


SCHEMA_VERSION = 2
DEFAULT_MAX_BYTES = 60_000
DEFAULT_MAX_PAGES = 20

# Separador estável, sem depender do número da página. Ele faz parte do
# canonical.txt e, por isso, aparece no byte_count e nos offsets do manifesto.
CANONICAL_PAGE_SEPARATOR = "\n\n<!-- pdfmd canonical page separator v2 -->\n\n"
CANONICAL_PAGE_SEPARATOR_BYTES = CANONICAL_PAGE_SEPARATOR.encode("utf-8")
# Alias curto para consumidores que preferirem esse nome.
PAGE_SEPARATOR = CANONICAL_PAGE_SEPARATOR

CANONICAL_FILENAME = "canonical.txt"
MANIFEST_FILENAME = "manifest.json"
INVALIDATED_MARKER_FILENAME = "invalidated.marker"


class ChunkingError(ValueError):
    """Erro de entrada, orçamento, consistência ou integridade do chunking."""


@dataclass(frozen=True)
class ChunkProfile:
    """Perfil validado; os números são unidades conservadoras em bytes."""

    max_bytes: int = DEFAULT_MAX_BYTES
    max_pages: int = DEFAULT_MAX_PAGES
    context_tokens: Optional[int] = None
    reserve_prompt: int = 0
    reserve_response: int = 0
    overhead: int = 0
    safety_margin: int = 0
    overlap_bytes: int = 0
    tokenizer: str = "utf8_conservative"
    publish_partial: bool = False
    effective_limit: int = 0
    reserved_units: int = 0
    budget: int = 0

    @property
    def units(self) -> str:
        """Descrição curta das unidades usadas no manifesto."""
        return "bytes"

    def as_limits(self) -> dict[str, Any]:
        """Retorna limites serializáveis, sem ocultar a conta da reserva."""
        return {
            "max_bytes": self.max_bytes,
            "max_pages": self.max_pages,
            "context_tokens": self.context_tokens,
            "reserve_prompt": self.reserve_prompt,
            "reserve_response": self.reserve_response,
            "overhead": self.overhead,
            "safety_margin": self.safety_margin,
            "overlap_bytes": self.overlap_bytes,
            "tokenizer": self.tokenizer,
            "effective_limit_before_reservation": self.effective_limit,
            "reserved_units": self.reserved_units,
            "budget": self.budget,
            "units": self.units,
            "tokenizer_note": (
                "Bytes UTF-8 como unidade conservadora para tokenizadores byte-BPE; "
                "não garante tokens de qualquer modelo."
                if self.tokenizer == "utf8_conservative"
                else "Contagem de bytes; não garante tokens de qualquer modelo."
            ),
        }


def _integer(value: Any, name: str, *, minimum: int = 0) -> int:
    """Converte um inteiro de perfil sem aceitar bool silenciosamente."""
    if isinstance(value, bool):
        raise ChunkingError(f"{name} deve ser um inteiro.")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ChunkingError(f"{name} deve ser um inteiro.") from exc
    if result < minimum:
        raise ChunkingError(f"{name} deve ser maior ou igual a {minimum}.")
    return result


def validate_profile(profile: Optional[dict[str, Any]]) -> ChunkProfile:
    """Valida o perfil e calcula o orçamento após as reservas.

    ``context_tokens`` é tratado apenas como outro limite numérico de unidades
    conservadoras. Não é apresentado como equivalência a tokens reais.
    """
    if profile is None:
        profile = {}
    if not isinstance(profile, dict):
        raise ChunkingError("profile deve ser um objeto JSON.")

    max_bytes = _integer(profile.get("max_bytes", DEFAULT_MAX_BYTES), "max_bytes", minimum=1)
    max_pages = _integer(profile.get("max_pages", DEFAULT_MAX_PAGES), "max_pages", minimum=1)
    context_raw = profile.get("context_tokens")
    context_tokens: Optional[int]
    if context_raw is None:
        context_tokens = None
    else:
        context_tokens = _integer(context_raw, "context_tokens", minimum=1)

    reserve_prompt = _integer(profile.get("reserve_prompt", 0), "reserve_prompt")
    reserve_response = _integer(profile.get("reserve_response", 0), "reserve_response")
    overhead = _integer(profile.get("overhead", 0), "overhead")
    safety_margin = _integer(profile.get("safety_margin", 0), "safety_margin")
    overlap_bytes = _integer(profile.get("overlap_bytes", 0), "overlap_bytes")
    tokenizer = profile.get("tokenizer", "utf8_conservative")
    if tokenizer not in {"utf8_conservative", "bytes_only"}:
        raise ChunkingError("tokenizer deve ser utf8_conservative ou bytes_only.")
    publish_partial = profile.get("publish_partial", False)
    if not isinstance(publish_partial, bool):
        raise ChunkingError("publish_partial deve ser booleano.")

    effective_limit = min(max_bytes, context_tokens) if context_tokens is not None else max_bytes
    reserved_units = reserve_prompt + reserve_response + overhead + safety_margin
    budget = effective_limit - reserved_units
    if budget <= 0:
        raise ChunkingError("O orçamento reservado deve ser maior que zero.")

    return ChunkProfile(
        max_bytes=max_bytes,
        max_pages=max_pages,
        context_tokens=context_tokens,
        reserve_prompt=reserve_prompt,
        reserve_response=reserve_response,
        overhead=overhead,
        safety_margin=safety_margin,
        overlap_bytes=overlap_bytes,
        tokenizer=tokenizer,
        publish_partial=publish_partial,
        effective_limit=effective_limit,
        reserved_units=reserved_units,
        budget=budget,
    )


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Escreve bytes em temporário no mesmo diretório e faz replace atômico."""
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _atomic_write_json(path: Path, value: Any) -> None:
    """Serializa JSON determinístico e o publica atomicamente."""
    data = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    _atomic_write_bytes(path, data)


def _sha256_bytes(data: bytes) -> str:
    """Calcula SHA-256 sem expor o conteúdo em mensagens ou logs."""
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    """Calcula hash de arquivo em blocos pequenos."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _json_file(path: Path) -> tuple[dict[str, Any], bytes]:
    """Lê JSON e bytes exatos, útil para snapshot e hash de versão."""
    try:
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8"))
    except FileNotFoundError as exc:
        raise ChunkingError(f"Arquivo esperado não encontrado: {path.name}.") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ChunkingError(f"JSON inválido ou ilegível: {path.name}.") from exc
    if not isinstance(value, dict):
        raise ChunkingError(f"JSON deve ser um objeto: {path.name}.")
    return value, raw


def _read_run(work_dir: Path) -> dict[str, Any]:
    """Valida o mínimo necessário do marcador de execução."""
    run, _raw = _json_file(work_dir / "run.json")
    pages_value = run.get("pages", run.get("page_count"))
    if isinstance(pages_value, bool):
        raise ChunkingError("run.json.pages inválido.")
    try:
        pages = int(pages_value)
    except (TypeError, ValueError) as exc:
        raise ChunkingError("run.json precisa informar pages.") from exc
    if pages < 1:
        raise ChunkingError("run.json.pages deve ser maior que zero.")
    run["pages"] = pages
    return run


def _page_version(result: dict[str, Any], result_raw: bytes, text_hash: str) -> str:
    """Obtém versão explícita do motor ou deriva snapshot estável."""
    for key in ("version", "revision", "result_version", "updated_at", "reviewed_at"):
        value = result.get(key)
        if value is not None:
            if isinstance(value, (dict, list)):
                return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            return str(value)
    # O hash inclui o JSON completo e o reconhecido, detectando revisão manual
    # mesmo quando o motor antigo ainda não tinha um campo version.
    return f"sha256:{_sha256_bytes(result_raw + b"\0" + text_hash.encode("ascii"))}"


@dataclass
class BlockSpan:
    """Intervalo estrutural que deve ser preservado quando houver espaço."""

    start: int
    end: int
    kind: str
    identifier: int = -1


@dataclass
class PageSpan:
    """Offsets de uma página pronta no canonical, sem guardar seu texto."""

    page: int
    range_start: int
    text_start: int
    text_end: int
    events: set[int] = field(default_factory=set)
    blocks: list[BlockSpan] = field(default_factory=list)


def _line_table(text: str) -> list[tuple[int, int, str]]:
    """Produz linhas com offsets de caracteres; a conversão UTF-8 ocorre depois."""
    result: list[tuple[int, int, str]] = []
    cursor = 0
    for line in text.splitlines(keepends=True):
        end = cursor + len(line)
        result.append((cursor, end, line))
        cursor = end
    if cursor < len(text) or not result:
        result.append((cursor, len(text), text[cursor:]))
    return result


def _parse_page_spans(page: int, data: bytes, range_start: int, text_start: int) -> PageSpan:
    """Identifica eventos e blocos em uma única página decodificada.

    A análise é intencionalmente heurística: parágrafos separados por linha em
    branco, headings Markdown, cercas e grupos de linhas com ``|``. Quando um
    bloco não cabe, o algoritmo posterior o divide apenas em limites UTF-8 e
    grava metadata explícita de oversized.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ChunkingError(f"recognized.txt inválido em UTF-8 na página {page}.") from exc
    lines = _line_table(text)
    starts: list[tuple[int, int, str, str]] = []
    char_to_byte = [0]
    for character in text:
        char_to_byte.append(char_to_byte[-1] + len(character.encode("utf-8")))
    for char_start, char_end, line in lines:
        byte_start = text_start + char_to_byte[char_start]
        byte_end = text_start + char_to_byte[char_end]
        content = line.rstrip("\r\n")
        starts.append((byte_start, byte_end, content, content.strip()))

    events: set[int] = {range_start, text_start, text_start + len(data)}
    blocks: list[BlockSpan] = []
    index = 0
    while index < len(starts):
        line_start, line_end, _content, stripped = starts[index]
        if not stripped:
            events.add(line_end)
            index += 1
            continue
        fence = stripped[:3] if stripped.startswith(("```", "~~~")) else ""
        if fence:
            close = index + 1
            while close < len(starts):
                if starts[close][3].startswith(fence):
                    close += 1
                    break
                close += 1
            block_end = starts[close - 1][1]
            block = BlockSpan(line_start, block_end, "fenced")
            blocks.append(block)
            events.add(block_end)
            index = close
            continue
        if "|" in stripped:
            close = index + 1
            while close < len(starts) and starts[close][3] and "|" in starts[close][3]:
                close += 1
            block_end = starts[close - 1][1]
            block = BlockSpan(line_start, block_end, "table")
            blocks.append(block)
            events.add(block_end)
            index = close
            continue

        paragraph_start = line_start
        close = index
        while close < len(starts):
            _start, _end, _content2, stripped2 = starts[close]
            if not stripped2:
                break
            if close != index and (stripped2.startswith(("```", "~~~")) or "|" in stripped2):
                break
            if stripped2.startswith("#"):
                events.add(starts[close][0])
            close += 1
        paragraph_end = starts[close - 1][1] if close > index else line_end
        blocks.append(BlockSpan(paragraph_start, paragraph_end, "paragraph"))
        events.add(paragraph_end)
        index = close

    for block_number, block in enumerate(blocks):
        block.identifier = block_number
    events = {point for point in events if range_start <= point <= text_start + len(data)}
    return PageSpan(
        page=page,
        range_start=range_start,
        text_start=text_start,
        text_end=text_start + len(data),
        events=events,
        blocks=blocks,
    )


def _read_ready_page(work_dir: Path, page: int) -> Optional[tuple[dict[str, Any], bytes, bytes, str]]:
    """Lê somente uma página e retorna seu snapshot sem texto global."""
    folder = work_dir / f"page_{page:04d}"
    result_path = folder / "result.json"
    recognized_path = folder / "recognized.txt"
    if not result_path.is_file() or not recognized_path.is_file():
        return None
    try:
        result, result_raw = _json_file(result_path)
        text_bytes = recognized_path.read_bytes()
        text_bytes.decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise ChunkingError(f"Texto reconhecido ilegível na página {page}.") from exc
    if result.get("page") is not None and result.get("page") != page:
        return None
    if result.get("ocr_executed") is False:
        return None
    index_path = work_dir / "index.sqlite3"
    if index_path.is_file():
        try:
            connection = sqlite3.connect(index_path.as_uri() + "?mode=ro", uri=True, timeout=30)
            try:
                row = connection.execute("SELECT status,version FROM pages WHERE page=?", (page,)).fetchone()
            finally:
                connection.close()
        except sqlite3.Error as exc:
            raise ChunkingError("Não foi possível verificar o índice de páginas prontas.") from exc
        if row is None or row[0] != "ready" or result.get("page") != page or result.get("ocr_executed") is not True:
            return None
        if str(result.get("version", row[1])) != str(row[1]):
            return None
        run = _read_run(work_dir)
        for key in ("source_pdf_sha256", "config_sha256"):
            if run.get(key) and result.get(key) != run[key]:
                return None
    text_hash = _sha256_bytes(text_bytes)
    version = _page_version(result, result_raw, text_hash)
    snapshot = {
        "page": page,
        "version": version,
        "result_sha256": _sha256_bytes(result_raw),
        "recognized_sha256": text_hash,
        "text_sha256": text_hash,
        "byte_count": len(text_bytes),
    }
    return snapshot, text_bytes, result_raw, version


def _build_canonical(
    work_dir: Path,
    output_dir: Path,
    total_pages: int,
    source_sha: str,
) -> tuple[Path, list[dict[str, Any]], list[PageSpan], list[int], bool, str, int]:
    """Monta canonical e snapshots em streaming, mantendo uma página por vez."""
    output_dir.mkdir(parents=True, exist_ok=True)
    canonical_path = output_dir / CANONICAL_FILENAME
    fd, temporary = tempfile.mkstemp(prefix=f".{CANONICAL_FILENAME}.", suffix=".tmp", dir=str(output_dir))
    digest = hashlib.sha256()
    byte_count = 0
    snapshots: list[dict[str, Any]] = []
    page_spans: list[PageSpan] = []
    ready_pages: list[int] = []
    first = True
    cursor = 0
    try:
        with os.fdopen(fd, "wb") as target:
            for page in range(1, total_pages + 1):
                ready = _read_ready_page(work_dir, page)
                if ready is None:
                    continue
                snapshot, text_bytes, _result_raw, version = ready
                range_start = cursor
                if not first:
                    target.write(CANONICAL_PAGE_SEPARATOR_BYTES)
                    digest.update(CANONICAL_PAGE_SEPARATOR_BYTES)
                    cursor += len(CANONICAL_PAGE_SEPARATOR_BYTES)
                text_start = cursor
                target.write(text_bytes)
                digest.update(text_bytes)
                cursor += len(text_bytes)
                snapshot = {
                    **snapshot,
                    "canonical_start": text_start,
                    "canonical_end": cursor,
                }
                span = _parse_page_spans(page, text_bytes, range_start, text_start)
                page_spans.append(span)
                snapshots.append(snapshot)
                ready_pages.append(page)
                byte_count = cursor
                first = False
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, canonical_path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    sha = digest.hexdigest()
    return canonical_path, snapshots, page_spans, ready_pages, ready_pages == list(range(1, total_pages + 1)), sha, byte_count


def _read_range(path: Path, start: int, end: int) -> bytes:
    """Lê um intervalo bounded, sem carregar o canonical inteiro."""
    if start < 0 or end < start:
        raise ChunkingError("Intervalo inválido no canonical.")
    remaining = end - start
    result = bytearray()
    with path.open("rb") as stream:
        stream.seek(start)
        while remaining:
            block = stream.read(min(1024 * 1024, remaining))
            if not block:
                raise ChunkingError("canonical.txt terminou antes do offset esperado.")
            result.extend(block)
            remaining -= len(block)
    return bytes(result)


def _safe_utf8_end(path: Path, start: int, proposed_end: int, total: int) -> int:
    """Ajusta fim para limite UTF-8 sem dividir um caractere."""
    if proposed_end >= total:
        return total
    window_end = min(total, proposed_end + 4)
    window = _read_range(path, start, window_end)
    wanted = max(0, proposed_end - start)
    cut = wanted
    while cut > 0:
        try:
            window[:cut].decode("utf-8")
            return start + cut
        except UnicodeDecodeError as exc:
            # Só recuamos quando o prefixo acaba no meio de um caractere. Um
            # byte inválido não pode existir porque canonical foi validado.
            if exc.start < max(0, cut - 4):
                raise ChunkingError("canonical.txt contém UTF-8 inválido.") from exc
            cut = exc.start
    for candidate in range(1, len(window) + 1):
        try:
            window[:candidate].decode("utf-8")
            return start + candidate
        except UnicodeDecodeError:
            continue
    raise ChunkingError("Não foi possível encontrar limite UTF-8.")


def _safe_utf8_start(path: Path, start: int, desired: int) -> int:
    """Retorna início de overlap em limite UTF-8, sem exceder o pedido."""
    if start <= 0 or desired <= 0:
        return start
    candidate = max(0, start - desired)
    prefix = _read_range(path, candidate, start)
    while candidate < start and prefix and (prefix[0] & 0xC0) == 0x80:
        candidate += 1
        prefix = prefix[1:]
    # Se candidate caiu no meio do caractere, o byte anterior ao candidate era
    # continuação; recuar para o início é feito lendo no máximo quatro bytes.
    while candidate > 0:
        one = _read_range(path, candidate, min(start, candidate + 1))
        if not one or (one[0] & 0xC0) != 0x80:
            break
        candidate -= 1
    return candidate


def _page_for_position(position: int, spans: list[PageSpan]) -> Optional[int]:
    """Localiza página para fins de max_pages, favorecendo a próxima página."""
    for index, span in enumerate(spans):
        if span.range_start <= position < span.text_end:
            return index
    if spans and position >= spans[-1].text_end:
        return len(spans) - 1
    return None


def _allowed_page_end(start: int, max_pages: int, spans: list[PageSpan], total: int) -> int:
    """Limita um chunk à quantidade máxima de páginas configurada."""
    index = _page_for_position(start, spans)
    if index is None:
        return total
    return min(total, spans[min(index + max_pages - 1, len(spans) - 1)].text_end)


def _pages_for_range(start: int, end: int, spans: list[PageSpan]) -> list[int]:
    """Lista páginas cujo intervalo canônico intersecta o payload primário."""
    result = []
    for span in spans:
        if start < span.text_end and end > span.range_start:
            result.append(span.page)
    return result


def _preferred_cut(start: int, hard_end: int, spans: list[PageSpan]) -> int:
    """Escolhe o maior evento estrutural que caiba no limite duro."""
    points: list[int] = []
    for span in spans:
        points.extend(point for point in span.events if start < point <= hard_end)
    if points:
        return max(points)
    return hard_end


def _block_at(start: int, end: int, spans: list[PageSpan], capacity: int) -> Optional[BlockSpan]:
    """Encontra bloco grande que foi dividido por falta de orçamento."""
    for span in spans:
        for block in span.blocks:
            if block.end > block.start and block.end - block.start > capacity:
                if block.start < end and block.end > start:
                    return block
    return None


def _chunk_header(index: int, oversized: bool) -> bytes:
    """Cabeçalho Markdown curto e completo; metadata detalhada fica no manifest."""
    # O campo oversized tem largura fixa para que o cálculo do orçamento não
    # mude depois que o bloco for classificado.
    return f"<!-- pdfmd-chunk-v2 chunk={index:04d} oversized={1 if oversized else 0} -->\n".encode("utf-8")


def _write_chunk(path: Path, content: bytes) -> None:
    """Publica um chunk individual com replace atômico."""
    _atomic_write_bytes(path, content)


def _make_chunks(
    canonical_path: Path,
    output_dir: Path,
    profile: ChunkProfile,
    page_spans: list[PageSpan],
    total_bytes: int,
) -> list[dict[str, Any]]:
    """Divide canonical sem manter seu conteúdo global em memória."""
    if total_bytes == 0:
        return []
    header_size = len(_chunk_header(1, False))
    # O cabeçalho é fixo em tamanho para todos os números até 9999. Para além
    # disso o próprio metadata continua completo, mas o limite é recalculado.
    minimum_capacity = profile.budget - header_size - min(profile.overlap_bytes, total_bytes)
    if minimum_capacity <= 0:
        raise ChunkingError("O cabeçalho e o overlap consomem todo o orçamento.")

    chunks: list[dict[str, Any]] = []
    start = 0
    number = 1
    oversize_parts: dict[int, int] = {}
    while start < total_bytes:
        header = _chunk_header(number, False)
        overlap_start = _safe_utf8_start(canonical_path, start, profile.overlap_bytes)
        overlap_length = start - overlap_start
        capacity = profile.budget - len(header) - overlap_length
        if capacity <= 0:
            raise ChunkingError("O overlap e o cabeçalho não deixam espaço para payload.")
        hard_end = min(total_bytes, start + capacity)
        hard_end = min(hard_end, _allowed_page_end(start, profile.max_pages, page_spans, total_bytes))
        if hard_end <= start:
            hard_end = min(total_bytes, start + capacity)
        preferred = _preferred_cut(start, hard_end, page_spans)
        end = _safe_utf8_end(canonical_path, start, preferred, total_bytes)
        if end <= start:
            raise ChunkingError("Não foi possível avançar o chunk sem quebrar UTF-8.")
        primary = _read_range(canonical_path, start, end)
        oversized_block = _block_at(start, end, page_spans, capacity)
        oversized = oversized_block is not None or len(primary) > capacity
        block_meta: Optional[dict[str, Any]] = None
        if oversized_block is not None:
            part = oversize_parts.get(oversized_block.identifier, 0) + 1
            oversize_parts[oversized_block.identifier] = part
            block_meta = {
                "id": oversized_block.identifier,
                "kind": oversized_block.kind,
                "start": oversized_block.start,
                "end": oversized_block.end,
                "part": part,
                "split_reason": "bloco maior que o orçamento; divisão em limites UTF-8",
            }
        overlap = _read_range(canonical_path, overlap_start, start)
        payload = overlap + primary
        # Aumentar o cabeçalho não é permitido depois do cálculo; a verificação
        # evita publicar um arquivo que viole o orçamento por erro de manutenção.
        used = len(header) + len(payload)
        if used > profile.budget and len(primary) <= capacity:
            raise ChunkingError("Chunk excederia o orçamento incluindo header e overlap.")
        if used > profile.budget:
            oversized = True
        file_bytes = header + payload
        chunk_name = f"chunk-{number:04d}.md"
        chunk_path = output_dir / chunk_name
        _write_chunk(chunk_path, file_bytes)
        source_hash = _sha256_bytes(primary)
        file_hash = _sha256_bytes(file_bytes)
        entry: dict[str, Any] = {
            "chunk": number,
            "name": chunk_name,
            "path": chunk_name,
            "source_start": start,
            "source_end": end,
            "range": {"start": start, "end": end},
            "pages": _pages_for_range(start, end, page_spans),
            "overlap_start": overlap_start,
            "overlap_end": start,
            "overlap_bytes": overlap_length,
            "header_bytes": len(header),
            "payload_start": len(header),
            "payload_end": len(file_bytes),
            "payload_bytes": len(payload),
            "primary_offset": overlap_length,
            "primary_bytes": len(primary),
            "byte_count": len(primary),
            "units": profile.units,
            "budget_used": used,
            "oversized": oversized,
            "oversized_block": block_meta,
            "sha256": file_hash,
            "file_sha256": file_hash,
            "payload_sha256": _sha256_bytes(payload),
            "source_sha256": source_hash,
        }
        chunks.append(entry)
        start = end
        number += 1
    return chunks


def _old_manifest(output_dir: Path) -> Optional[dict[str, Any]]:
    """Lê manifesto anterior sem fazer a geração depender dele."""
    path = output_dir / MANIFEST_FILENAME
    if not path.is_file():
        return None
    try:
        value, _raw = _json_file(path)
        return value
    except ChunkingError:
        return None


def _changed_pages(old: Optional[dict[str, Any]], snapshots: list[dict[str, Any]], source_sha: str) -> list[int]:
    """Compara snapshots anteriores para detectar revisão do motor."""
    if not old:
        return []
    old_source = old.get("source_sha", old.get("source_pdf_sha256", ""))
    old_versions = old.get("versions", old.get("page_versions", {}))
    if not isinstance(old_versions, dict):
        old_versions = {}
    old_hashes = old.get("page_hashes", {})
    if not isinstance(old_hashes, dict):
        old_hashes = {}
    changed: list[int] = []
    current_versions = {str(item["page"]): str(item["version"]) for item in snapshots}
    current_snapshots = {str(item["page"]): item for item in snapshots}
    for key in set(old_versions) | set(current_versions):
        old_value = old_versions.get(key)
        if isinstance(old_value, dict):
            old_value = old_value.get("version")
        current = current_snapshots.get(key)
        old_hash = old_hashes.get(key)
        hash_changed = False
        if isinstance(old_hash, dict) and current is not None:
            for hash_name in ("result_sha256", "recognized_sha256", "text_sha256"):
                if old_hash.get(hash_name) and old_hash.get(hash_name) != current.get(hash_name):
                    hash_changed = True
                    break
        if str(old_value) != str(current_versions.get(key)) or hash_changed:
            try:
                changed.append(int(key))
            except (TypeError, ValueError):
                pass
    if old_source and source_sha and old_source != source_sha:
        changed.append(0)
    return sorted(set(changed))


def _write_invalidation_marker(
    output_dir: Path,
    old_manifest: Optional[dict[str, Any]],
    changed_pages: list[int],
    snapshots: list[dict[str, Any]],
) -> Path:
    """Registra que o motor alterou uma revisão já publicada."""
    marker = {
        "schema": "pdfmd-chunking-invalidation-v2",
        "reason": "page_revision_or_source_changed",
        "changed_pages": changed_pages,
        "previous_manifest_sha256": _sha256_bytes(
            json.dumps(old_manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        if old_manifest is not None
        else None,
        "current_versions": {str(item["page"]): item["version"] for item in snapshots},
        "note": "Chunks anteriores não devem ser usados sem validar o novo manifest.json.",
    }
    path = output_dir / INVALIDATED_MARKER_FILENAME
    _atomic_write_json(path, marker)
    return path


def _remove_old_chunks(output_dir: Path) -> None:
    """Remove somente chunks numerados do diretório de publicação."""
    for path in output_dir.glob("chunk-*.md"):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _manifest(
    *,
    run: dict[str, Any],
    source_sha: str,
    profile: ChunkProfile,
    snapshots: list[dict[str, Any]],
    ready_pages: list[int],
    coverage_complete: bool,
    canonical_sha: str,
    byte_count: int,
    chunks: list[dict[str, Any]],
    published: bool,
    marker: Optional[Path],
) -> dict[str, Any]:
    """Cria o contrato público completo do chunking."""
    versions = {str(item["page"]): item["version"] for item in snapshots}
    page_hashes = {
        str(item["page"]): {
            "result_sha256": item["result_sha256"],
            "recognized_sha256": item["recognized_sha256"],
            "text_sha256": item["text_sha256"],
        }
        for item in snapshots
    }
    ranges = [dict(item) for item in chunks]
    return {
        "schema": "pdfmd-chunking-v2",
        "schema_version": SCHEMA_VERSION,
        "source_sha": source_sha,
        "source_sha256": source_sha,
        "source_pdf_sha256": source_sha,
        "canonical_path": CANONICAL_FILENAME,
        "canonical_separator": CANONICAL_PAGE_SEPARATOR,
        "canonical_sha": canonical_sha,
        "canonical_sha256": canonical_sha,
        "sha256": canonical_sha,
        "coverage_complete": coverage_complete,
        "published": published,
        "pages": int(run["pages"]),
        "page_count": int(run["pages"]),
        "total_pages": int(run["pages"]),
        "pages_ready": ready_pages,
        "pages_ready_count": len(ready_pages),
        "versions": versions,
        "page_versions": versions,
        "page_hashes": page_hashes,
        "snapshots": snapshots,
        "page_snapshots": snapshots,
        "ranges": ranges,
        "chunks": ranges,
        "overlap": profile.overlap_bytes,
        "overlap_bytes": profile.overlap_bytes,
        "byte_count": byte_count,
        "units": profile.units,
        "tokenizer": profile.tokenizer,
        "limits": profile.as_limits(),
        "profile": {
            "max_bytes": profile.max_bytes,
            "max_pages": profile.max_pages,
            "context_tokens": profile.context_tokens,
            "reserve_prompt": profile.reserve_prompt,
            "reserve_response": profile.reserve_response,
            "overhead": profile.overhead,
            "safety_margin": profile.safety_margin,
            "overlap_bytes": profile.overlap_bytes,
            "tokenizer": profile.tokenizer,
            "publish_partial": profile.publish_partial,
        },
        "invalidated_marker": marker.name if marker is not None else None,
    }


def generate_chunks(work_dir: Path, output_dir: Path, profile: dict[str, Any]) -> dict[str, Any]:
    """Gera chunks locais e retorna o manifesto publicado.

    A função lê uma página por vez. Com ``publish_partial=False`` (padrão),
    uma execução incompleta publica apenas o canonical e um manifesto com
    ``published=false``; nenhum chunk parcial fica disponível. Com
    ``publish_partial=True``, os chunks das páginas prontas são publicados e
    ``coverage_complete`` permanece falso para que o consumidor saiba que o
    documento ainda não está completo.
    """
    work_dir = Path(work_dir).expanduser().resolve()
    output_dir = Path(output_dir).expanduser().resolve()
    if not work_dir.is_dir():
        raise ChunkingError("work_dir não existe ou não é diretório.")
    profile_obj = validate_profile(profile)
    run = _read_run(work_dir)
    source_sha = str(run.get("source_sha", run.get("source_pdf_sha256", run.get("source_pdf_sha", ""))) or "")
    old = _old_manifest(output_dir)
    (
        canonical_path,
        snapshots,
        page_spans,
        ready_pages,
        coverage_complete,
        canonical_sha,
        byte_count,
    ) = _build_canonical(work_dir, output_dir, int(run["pages"]), source_sha)

    changed_pages = _changed_pages(old, snapshots, source_sha)
    marker: Optional[Path] = None
    if changed_pages:
        marker = _write_invalidation_marker(output_dir, old, changed_pages, snapshots)

    should_publish = coverage_complete or profile_obj.publish_partial
    if should_publish:
        _remove_old_chunks(output_dir)
        chunks = _make_chunks(canonical_path, output_dir, profile_obj, page_spans, byte_count)
    else:
        _remove_old_chunks(output_dir)
        chunks = []

    manifest = _manifest(
        run=run,
        source_sha=source_sha,
        profile=profile_obj,
        snapshots=snapshots,
        ready_pages=ready_pages,
        coverage_complete=coverage_complete,
        canonical_sha=canonical_sha,
        byte_count=byte_count,
        chunks=chunks,
        published=should_publish,
        marker=marker,
    )
    changed_during_generation = []
    for snapshot in snapshots:
        current = _read_ready_page(work_dir, int(snapshot["page"]))
        if current is None or current[0]["result_sha256"] != snapshot["result_sha256"] or current[0]["recognized_sha256"] != snapshot["recognized_sha256"]:
            changed_during_generation.append(int(snapshot["page"]))
    manifest["invalidated"] = bool(changed_during_generation)
    if changed_during_generation:
        manifest["invalidated_pages"] = changed_during_generation
        manifest["published"] = False
    # O manifesto só é trocado depois de todos os chunks terem sido publicados.
    _atomic_write_json(output_dir / MANIFEST_FILENAME, manifest)
    if changed_during_generation:
        raise ChunkingError("Uma revisão mudou páginas durante a geração. Regenere os lotes.")
    (output_dir / "manifest.invalidated.json").unlink(missing_ok=True)
    return manifest


def _manifest_from(path: Path) -> tuple[dict[str, Any], Path]:
    """Carrega manifesto e resolve seu diretório sem aceitar traversal de chunks."""
    path = Path(path).expanduser().resolve()
    if path.is_dir():
        path = path / MANIFEST_FILENAME
    manifest, _raw = _json_file(path)
    if manifest.get("invalidated") is True:
        raise ChunkingError("Lotes invalidados por revisão; regenere antes de reconstruir.")
    return manifest, path.parent


def _chunk_entries(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Obtém ranges compatíveis com os dois nomes públicos do contrato."""
    values = manifest.get("ranges", manifest.get("chunks", []))
    if not isinstance(values, list):
        raise ChunkingError("manifest.json.ranges inválido.")
    result: list[dict[str, Any]] = []
    for value in values:
        if not isinstance(value, dict):
            raise ChunkingError("manifest.json contém range inválido.")
        result.append(value)
    result.sort(key=lambda item: int(item.get("chunk", 0)))
    return result


def reassemble_to_file(manifest_path: Path, output_path: Path) -> dict[str, Any]:
    """Reconstrói canonical em streaming, lendo offsets de payload do manifesto."""
    manifest, base = _manifest_from(Path(manifest_path))
    entries = _chunk_entries(manifest)
    expected_count = int(manifest.get("byte_count", 0))
    expected_sha = str(manifest.get("canonical_sha256", manifest.get("sha256", "")))
    output_path = Path(output_path).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{output_path.name}.", suffix=".tmp", dir=str(output_path.parent))
    digest = hashlib.sha256()
    count = 0
    previous_tail = b""
    try:
        with os.fdopen(fd, "wb") as target:
            expected_source_start = 0
            for entry in entries:
                name = str(entry.get("name", entry.get("path", "")))
                if not name or Path(name).name != name:
                    raise ChunkingError("Nome de chunk inválido no manifesto.")
                chunk_path = base / name
                if not chunk_path.is_file():
                    raise ChunkingError(f"Chunk ausente: {name}.")
                source_start = int(entry.get("source_start", entry.get("range", {}).get("start", -1)))
                source_end = int(entry.get("source_end", entry.get("range", {}).get("end", -1)))
                if source_start != expected_source_start or source_end < source_start:
                    raise ChunkingError("Ranges dos chunks não são contíguos.")
                payload_start = int(entry.get("payload_start", -1))
                payload_end = int(entry.get("payload_end", -1))
                primary_offset = int(entry.get("primary_offset", entry.get("overlap_bytes", 0)))
                primary_bytes = int(entry.get("primary_bytes", source_end - source_start))
                file_size = chunk_path.stat().st_size
                if not (0 <= payload_start <= payload_end <= file_size):
                    raise ChunkingError(f"Offsets de payload inválidos em {name}.")
                file_bytes = chunk_path.read_bytes()
                expected_file_hash = entry.get("file_sha256", entry.get("sha256"))
                if expected_file_hash and _sha256_bytes(file_bytes) != expected_file_hash:
                    raise ChunkingError(f"Hash do chunk não confere: {name}.")
                payload = file_bytes[payload_start:payload_end]
                if len(payload) != payload_end - payload_start:
                    raise ChunkingError(f"Payload incompleto: {name}.")
                if entry.get("payload_sha256") and _sha256_bytes(payload) != entry["payload_sha256"]:
                    raise ChunkingError(f"Hash do payload não confere: {name}.")
                overlap_bytes = int(entry.get("overlap_bytes", primary_offset))
                if primary_offset != overlap_bytes or primary_offset < 0 or primary_offset > len(payload):
                    raise ChunkingError(f"Overlap inválido: {name}.")
                primary = payload[primary_offset:]
                if len(primary) != primary_bytes or len(primary) != source_end - source_start:
                    raise ChunkingError(f"Tamanho primário inválido: {name}.")
                if source_start and overlap_bytes:
                    if len(previous_tail) < overlap_bytes or payload[:overlap_bytes] != previous_tail[-overlap_bytes:]:
                        raise ChunkingError(f"Overlap não confere com o chunk anterior: {name}.")
                if entry.get("source_sha256") and _sha256_bytes(primary) != entry["source_sha256"]:
                    raise ChunkingError(f"Hash da faixa primária não confere: {name}.")
                target.write(primary)
                digest.update(primary)
                count += len(primary)
                expected_source_start = source_end
                tail_limit = max(overlap_bytes, int(manifest.get("overlap_bytes", 0)))
                previous_tail = (previous_tail + primary)[-tail_limit:] if tail_limit else b""
            if expected_source_start != expected_count or count != expected_count:
                raise ChunkingError("Os chunks não cobrem exatamente byte_count.")
            actual_sha = digest.hexdigest()
            if expected_sha and actual_sha != expected_sha:
                raise ChunkingError("SHA-256 do canonical reconstruído não confere.")
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, output_path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    return {"output": str(output_path), "byte_count": count, "sha256": digest.hexdigest()}


def reassemble_chunks(manifest_path: Path, output_path: Optional[Path] = None) -> Any:
    """Reconstrói chunks; retorna bytes sem output ou um resumo quando grava arquivo."""
    if output_path is not None:
        return reassemble_to_file(manifest_path, output_path)
    manifest, base = _manifest_from(Path(manifest_path))
    entries = _chunk_entries(manifest)
    expected_count = int(manifest.get("byte_count", 0))
    expected_sha = str(manifest.get("canonical_sha256", manifest.get("sha256", "")))
    assembled = bytearray()
    previous_tail = b""
    expected_start = 0
    for entry in entries:
        name = str(entry.get("name", entry.get("path", "")))
        if not name or Path(name).name != name:
            raise ChunkingError("Nome de chunk inválido no manifesto.")
        path = base / name
        if not path.is_file():
            raise ChunkingError(f"Chunk ausente: {name}.")
        data = path.read_bytes()
        file_hash = entry.get("file_sha256", entry.get("sha256"))
        if file_hash and _sha256_bytes(data) != file_hash:
            raise ChunkingError(f"Hash do chunk não confere: {name}.")
        source_start = int(entry.get("source_start", entry.get("range", {}).get("start", -1)))
        source_end = int(entry.get("source_end", entry.get("range", {}).get("end", -1)))
        if source_start != expected_start:
            raise ChunkingError("Ranges dos chunks não são contíguos.")
        ps = int(entry.get("payload_start", -1))
        pe = int(entry.get("payload_end", -1))
        overlap = int(entry.get("overlap_bytes", entry.get("primary_offset", 0)))
        primary_bytes = int(entry.get("primary_bytes", source_end - source_start))
        if not (0 <= ps <= pe <= len(data)):
            raise ChunkingError(f"Offsets de payload inválidos em {name}.")
        payload = data[ps:pe]
        if entry.get("payload_sha256") and _sha256_bytes(payload) != entry["payload_sha256"]:
            raise ChunkingError(f"Hash do payload não confere: {name}.")
        if overlap < 0 or overlap > len(payload):
            raise ChunkingError(f"Overlap inválido: {name}.")
        if source_start and overlap and (len(previous_tail) < overlap or payload[:overlap] != previous_tail[-overlap:]):
            raise ChunkingError(f"Overlap não confere com o chunk anterior: {name}.")
        primary = payload[overlap:]
        if len(primary) != primary_bytes or source_end - source_start != len(primary):
            raise ChunkingError(f"Tamanho primário inválido: {name}.")
        if entry.get("source_sha256") and _sha256_bytes(primary) != entry["source_sha256"]:
            raise ChunkingError(f"Hash da faixa primária não confere: {name}.")
        assembled.extend(primary)
        expected_start = source_end
        tail_limit = max(overlap, int(manifest.get("overlap_bytes", 0)))
        previous_tail = (previous_tail + primary)[-tail_limit:] if tail_limit else b""
    result = bytes(assembled)
    if len(result) != expected_count:
        raise ChunkingError("Os chunks não cobrem exatamente byte_count.")
    if expected_sha and _sha256_bytes(result) != expected_sha:
        raise ChunkingError("SHA-256 do canonical reconstruído não confere.")
    return result


def reassemble(manifest_path: Path, output_path: Optional[Path] = None) -> Any:
    """Alias legível para :func:`reassemble_chunks`."""
    return reassemble_chunks(manifest_path, output_path)


def _cli() -> int:
    """CLI local para gerar ou reconstruir sem emitir texto OCR."""
    parser = argparse.ArgumentParser(description="Chunking local verificável PDF Markdown v2")
    subparsers = parser.add_subparsers(dest="command", required=True)
    generate = subparsers.add_parser("generate", help="gerar canonical, chunks e manifest")
    generate.add_argument("--work-dir", type=Path, required=True)
    generate.add_argument("--output-dir", type=Path, required=True)
    generate.add_argument("--profile", default="{}", help="objeto JSON de perfil")
    generate.add_argument("--profile-file", type=Path)
    rebuild = subparsers.add_parser("reassemble", help="reconstruir bytes a partir do manifest")
    rebuild.add_argument("--manifest", type=Path, required=True)
    rebuild.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "generate":
            if args.profile_file is not None:
                profile = json.loads(args.profile_file.read_text(encoding="utf-8"))
            else:
                profile = json.loads(args.profile)
            result = generate_chunks(args.work_dir, args.output_dir, profile)
        else:
            result = reassemble_to_file(args.manifest, args.output)
        sys.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n")
        return 0
    except (ChunkingError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"chunking: {exc}\n")
        return 2


if __name__ == "__main__":  # pragma: no cover - exercitado por CLI
    raise SystemExit(_cli())
