#!/usr/bin/env python3
"""DocReady AI — motor local PDF -> Markdown/OCR.

Produto 2.1.1, motor interno 4. O texto reconhecido de cada página é
publicado apenas em ``page_XXXX/recognized.txt``; ``result.json`` contém
metadados, palavras/bboxes e evidências de qualidade, e o SQLite contém o
índice transacional. O exportador lê uma página por vez e só substitui o
Markdown final depois de confirmar cobertura completa.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import signal
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from functools import lru_cache
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional

# Python embeddable (_pth) and -I omit the script directory from sys.path.
# Resolve only the trusted, bundled backend directory, never PYTHONPATH/cwd.
_BACKEND_DIRECTORY = str(Path(__file__).resolve().parent)
if _BACKEND_DIRECTORY not in sys.path:
    sys.path.insert(0, _BACKEND_DIRECTORY)

if os.name == "nt":  # pragma: no cover - executado no runtime Windows
    import msvcrt  # type: ignore

    fcntl = None  # type: ignore[assignment]
else:
    import fcntl  # type: ignore

    msvcrt = None  # type: ignore[assignment]

try:
    import pypdfium2 as pdfium
except ImportError:  # pragma: no cover
    pdfium = None  # type: ignore[assignment]

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover
    PdfReader = None  # type: ignore[assignment,misc]

try:
    from .store import PageRow, Store, StoreError
except ImportError:  # execução direta: python backend/engine.py
    from store import PageRow, Store, StoreError  # type: ignore[no-redef]


from alerts import build_alerts, review_messages, alert_flags, LABELS

PRODUCT_VERSION = "2.1.1"
# A renomeação pública não altera o OCR nem sua identidade de cache.
OCR_CACHE_VERSION = "2.1.0"
ENGINE_VERSION = 4
DEFAULT_DPI = 300
PREVIEW_DPI = 110
ALLOWED_PSM = (3, 11, 6)
MAX_JOBS = 4
PROCESS_TIMEOUT_SECONDS = 180
TESSERACT_LIST_TIMEOUT_SECONDS = 30
CHILD_MEMORY_LIMIT_BYTES = 1536 * 1024 * 1024
MAX_RENDER_PIXELS = 40_000_000
MAX_FAILURES_IN_REPORT = 20
MAX_PAGES_QUERY = 100
DEFAULT_QUALITY_OPTIONS = {
    "enhance": True,
    "orientation": True,
    "deskew": True,
    "structure": False,
    "events": True,
    "selective_retry": True,
}

_ACTIVE_CHILDREN: set[subprocess.Popen[str]] = set()


class EngineError(RuntimeError):
    """Erro esperado, seguro para ser enviado pelo protocolo JSON."""


@dataclass(frozen=True)
class ConversionConfig:
    pdf: Path
    output: Path
    work_dir: Path
    dpi: int
    lang: str
    psm: int
    jobs: int
    password: str
    options: dict[str, Any] = field(default_factory=dict)
    chunk_profile: Optional[dict[str, Any]] = None


# ---------------------------------------------------------------------------
# I/O atômico, processo filho e segurança
# ---------------------------------------------------------------------------


def emit(value: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary_name)


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def atomic_save_png(image: Any, path: Path) -> None:
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    try:
        image.save(temporary_name, format="PNG")
        os.replace(temporary_name, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary_name)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_json(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def redact_secret(value: str, secret: str) -> str:
    """Remove a senha de metadados derivados sem tocar no texto OCR legítimo."""
    return value.replace(secret, "[redacted]") if secret else value


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise EngineError("Arquivo JSON esperado não encontrado.") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EngineError("Arquivo JSON inválido ou ilegível.") from exc


def _memory_limiter() -> Optional[Callable[[], None]]:
    if os.name == "nt":
        return None
    try:
        import resource

        def limit() -> None:
            resource.setrlimit(resource.RLIMIT_AS, (CHILD_MEMORY_LIMIT_BYTES, CHILD_MEMORY_LIMIT_BYTES))

        return limit
    except (ImportError, AttributeError):
        return None


def _terminate_process_tree(process: subprocess.Popen[str], *, force: bool = True) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        with contextlib.suppress(OSError):
            process.kill()


def _handle_sigterm(signum: int, _frame: Any) -> None:
    for child in tuple(_ACTIVE_CHILDREN):
        _terminate_process_tree(child, force=True)
    raise SystemExit(128 + signum)


if hasattr(signal, "SIGTERM"):
    signal.signal(signal.SIGTERM, _handle_sigterm)


def run_checked(command: list[str], *, timeout: int, label: str) -> subprocess.CompletedProcess[str]:
    """Executa processo sem shell, sem logs e sem vazar argumentos sensíveis."""
    process: Optional[subprocess.Popen[str]] = None
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            preexec_fn=_memory_limiter(),
            start_new_session=(os.name != "nt"),
        )
        _ACTIVE_CHILDREN.add(process)
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        if process is not None:
            _terminate_process_tree(process, force=True)
            with contextlib.suppress(subprocess.SubprocessError):
                process.communicate(timeout=5)
        raise EngineError(f"{label} excedeu o tempo limite.") from exc
    except (OSError, ValueError) as exc:
        raise EngineError(f"Não foi possível iniciar {label}.") from exc
    finally:
        if process is not None:
            _ACTIVE_CHILDREN.discard(process)
    if process is None or process.returncode != 0:
        raise EngineError(f"{label} terminou com erro.")
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def resolve_tesseract(explicit: Optional[str]) -> str:
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    project_root = Path(__file__).resolve().parent.parent
    candidates.extend(
        [
            str(project_root / "runtime" / "tesseract" / "tesseract.exe"),
            str(Path.cwd() / "runtime" / "tesseract" / "tesseract.exe"),
        ]
    )
    for candidate in candidates:
        found = shutil.which(candidate)
        if found:
            return found
        if Path(candidate).expanduser().is_file():
            return str(Path(candidate).expanduser().resolve())
    found = shutil.which("tesseract")
    if found:
        return found
    raise EngineError("Tesseract não encontrado; use --tesseract ou disponibilize-o no PATH.")


def installed_languages(tesseract: str) -> set[str]:
    result = run_checked([tesseract, "--list-langs"], timeout=TESSERACT_LIST_TIMEOUT_SECONDS, label="Tesseract")
    languages: set[str] = set()
    for line in result.stdout.splitlines():
        line = line.strip()
        if line and not line.lower().startswith("list of available languages"):
            languages.add(line)
    return languages


def validate_tesseract(tesseract: str, lang: str) -> str:
    requested = {item.strip() for item in lang.split("+") if item.strip()}
    if "por" not in requested:
        raise EngineError("O idioma OCR deve incluir por.")
    missing = sorted(requested - installed_languages(tesseract))
    if missing:
        raise EngineError("Idioma OCR não instalado: " + ", ".join(missing) + ".")
    version = run_checked([tesseract, "--version"], timeout=TESSERACT_LIST_TIMEOUT_SECONDS, label="Tesseract")
    return version.stdout.splitlines()[0].strip() if version.stdout.splitlines() else "Tesseract"


def _consume_json_config(path: Path) -> Any:
    """Lê e remove a configuração que pode conter senha, antes do OCR."""
    path = path.expanduser().resolve()
    try:
        return read_json(path)
    finally:
        with contextlib.suppress(FileNotFoundError, OSError):
            path.unlink()


# ---------------------------------------------------------------------------
# PDFium, PageLabels e OCR
# ---------------------------------------------------------------------------


def require_pdf_dependencies() -> None:
    if pdfium is None:
        raise EngineError("Dependência pypdfium2 não instalada.")
    if Image is None:
        raise EngineError("Dependência Pillow não instalada.")


def validate_pdf_path(pdf: Path) -> Path:
    pdf = pdf.expanduser().resolve()
    if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
        raise EngineError("Informe um arquivo PDF existente.")
    return pdf


def open_document(pdf: Path, password: str = "") -> Any:
    require_pdf_dependencies()
    try:
        return pdfium.PdfDocument(str(pdf), password=password or None)
    except Exception as exc:
        raise EngineError("Não foi possível abrir o PDF; verifique a senha e a integridade do arquivo.") from exc


def inspect_pdf(pdf: Path, password: str = "") -> dict[str, Any]:
    pdf = validate_pdf_path(pdf)
    with open_document(pdf, password) as document:
        title = document.get_metadata_value("Title") or ""
        return {"pagecount": int(len(document)), "title": title, "erro": None}


def _page_pixel_estimate(page_object: Any, dpi: int) -> tuple[int, int, int]:
    try:
        width_pt, height_pt = page_object.get_size()
        width = max(1, int(round(float(width_pt) * dpi / 72.0)))
        height = max(1, int(round(float(height_pt) * dpi / 72.0)))
    except Exception as exc:
        raise EngineError("Não foi possível determinar o tamanho da página.") from exc
    pixels = width * height
    if pixels > MAX_RENDER_PIXELS:
        raise EngineError(f"A página excede o limite seguro de renderização ({MAX_RENDER_PIXELS} pixels).")
    return width, height, pixels


def render_page(document: Any, page_number: int, dpi: int) -> Any:
    if dpi < 72 or dpi > 600:
        raise EngineError("DPI deve estar entre 72 e 600.")
    page = None
    bitmap = None
    try:
        page = document[page_number - 1]
        _page_pixel_estimate(page, dpi)
        bitmap = page.render(scale=dpi / 72.0)
        image = bitmap.to_pil().convert("RGB").copy()
        return image
    except EngineError:
        raise
    except Exception as exc:
        raise EngineError(f"Falha ao renderizar a página {page_number}.") from exc
    finally:
        if bitmap is not None:
            with contextlib.suppress(Exception):
                bitmap.close()
        if page is not None:
            with contextlib.suppress(Exception):
                page.close()


def _parse_tsv_detailed(data: str) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    try:
        rows = csv.DictReader(io.StringIO(data), delimiter="\t", quoting=csv.QUOTE_NONE)
    except csv.Error as exc:
        raise EngineError("TSV do OCR inválido.") from exc
    words: list[dict[str, Any]] = []
    for row in rows:
        if row.get("level") != "5" or not row.get("text", "").strip():
            continue
        try:
            word = {
                key: int(row[key])
                for key in ("block_num", "par_num", "line_num", "left", "top", "width", "height")
            }
            word.update(text=row["text"].strip(), confidence=float(row["conf"]))
            words.append(word)
        except (KeyError, TypeError, ValueError):
            continue
    if not words:
        return "", {"word_count": 0, "mean_confidence": None, "low_confidence_fraction": 1.0, "weighted_characters": 0.0}, []
    char_width = max(2.0, statistics.median(word["width"] / max(1, len(word["text"])) for word in words))
    grouped: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
    order: list[tuple[int, int, int]] = []
    for word in words:
        key = (word["block_num"], word["par_num"], word["line_num"])
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(word)
    paragraphs: list[str] = []
    lines: list[str] = []
    current_paragraph: Optional[tuple[int, int]] = None
    for key in order:
        line_words = grouped[key]
        paragraph = key[:2]
        if current_paragraph is not None and current_paragraph != paragraph:
            if lines:
                paragraphs.append("\n".join(lines))
            lines = []
        current_paragraph = paragraph
        line_words.sort(key=lambda item: (item["left"], item["top"]))
        line = line_words[0]["text"]
        previous_right = line_words[0]["left"] + line_words[0]["width"]
        for word in line_words[1:]:
            gap = word["left"] - previous_right
            spaces = max(3, min(100, round(gap / char_width))) if gap > char_width * 2.5 else 1
            line += " " * spaces + word["text"]
            previous_right = word["left"] + word["width"]
        lines.append(line)
    if lines:
        paragraphs.append("\n".join(lines))
    confidences = [max(0.0, float(word["confidence"])) for word in words]
    stats = {
        "word_count": len(words),
        "mean_confidence": round(statistics.mean(confidences), 2),
        "low_confidence_fraction": round(sum(value < 60 for value in confidences) / len(words), 4),
        "weighted_characters": round(sum(len(word["text"]) * max(0.0, float(word["confidence"])) / 100 for word in words), 2),
    }
    return "\n\n".join(paragraphs).strip(), stats, words


def parse_tsv(data: str) -> tuple[str, dict[str, Any]]:
    """Compatibilidade v1: retorna texto e as quatro estatísticas originais."""
    text, stats, _words = _parse_tsv_detailed(data)
    return text, stats


def native_character_count(document: Any, page_number: int) -> int:
    page = None
    text_page = None
    try:
        page = document[page_number - 1]
        text_page = page.get_textpage()
        count = min(int(text_page.count_chars()), 2_000_000)
        text = text_page.get_text_range(0, count) if count else ""
        return len(re.sub(r"\s+", "", text))
    except Exception:
        return 0
    finally:
        if text_page is not None:
            with contextlib.suppress(Exception):
                text_page.close()
        if page is not None:
            with contextlib.suppress(Exception):
                page.close()


def review_reasons(
    text: str,
    stats: dict[str, Any],
    native_count: int = 0,
    extra: Optional[Iterable[Any]] = None,
) -> list[str]:
    return review_messages(build_alerts(text, stats, native_count, extra or ()))


def recognize_image(
    image_path: Path,
    *,
    page: int,
    tesseract: str,
    lang: str,
    psm: int,
    output_dir: Path,
) -> dict[str, Any]:
    """Fallback v1 usado somente enquanto quality.py não estiver disponível."""
    base = output_dir / f"ocr_psm{psm}"
    run_checked([tesseract, str(image_path), str(base), "-l", lang, "--psm", str(psm), "txt", "tsv"], timeout=PROCESS_TIMEOUT_SECONDS, label=f"OCR da página {page}")
    try:
        text = base.with_suffix(".txt").read_text(encoding="utf-8")
        tsv = base.with_suffix(".tsv").read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise EngineError(f"OCR não produziu o resultado esperado na página {page}.") from exc
    parsed_text, stats, words = _parse_tsv_detailed(tsv)
    return {
        "text": parsed_text,
        "statistics": stats,
        "words": words,
        "lines": [],
        "blocks": [],
        "psm": psm,
        "chosen_psm": psm,
        "attempts": 1,
        "transformations": [],
        "dimensions": {"width": 0, "height": 0},
        "tables": [],
        "events": [],
        "printed_labels": [],
        "review_reasons_extra": [],
    }


def _quality_module() -> Any:
    try:
        import quality  # type: ignore

        return quality
    except ImportError:
        try:
            from . import quality  # type: ignore

            return quality
        except ImportError:
            return None


def _best_tessdata_dir() -> Path:
    root = Path(__file__).resolve().parent.parent
    bundled = root / "runtime" / "tesseract" / "tessdata_best"
    return bundled if bundled.is_dir() else root / "models" / "tessdata_best"


@lru_cache(maxsize=32)
def _model_hash(path: str, size: int, mtime_ns: int) -> str:
    return sha256_file(Path(path))


def model_identity(lang: str) -> dict[str, Any]:
    root = Path(__file__).resolve().parent.parent
    fast = Path(os.environ.get("TESSDATA_PREFIX") or root / "runtime" / "tesseract" / "tessdata")
    if not fast.is_dir() and os.name != "nt":
        fast = Path("/usr/share/tesseract-ocr/5/tessdata")
    result: dict[str, Any] = {"pipeline": "selective-v1", "selection": "coverage-numeric-guard-v1"}
    for name, directory in (("tessdata_fast", fast), ("tessdata_best", _best_tessdata_dir())):
        records = {}
        for language in sorted({part.strip() for part in lang.split("+") if part.strip()}):
            file = directory / f"{language}.traineddata"
            if file.is_file():
                stat = file.stat()
                records[language] = {"sha256": _model_hash(str(file), stat.st_size, stat.st_mtime_ns), "size": stat.st_size}
            else:
                records[language] = {"available": False}
        result[name] = records
    return result


def _quality_options(cfg: ConversionConfig) -> dict[str, Any]:
    options = dict(DEFAULT_QUALITY_OPTIONS)
    options.update(cfg.options or {})
    if cfg.chunk_profile is not None:
        options["chunk_profile"] = cfg.chunk_profile
    # O callback é deliberadamente efêmero e nunca entra no hash/cache JSON.
    options["_run_checked"] = run_checked
    options["_best_tessdata_dir"] = str(_best_tessdata_dir().resolve())
    options["_model_identity"] = model_identity(cfg.lang)
    return options


# ---------------------------------------------------------------------------
# Cache por página, labels e manifesto de execução
# ---------------------------------------------------------------------------


def page_dir(work_dir: Path, page: int) -> Path:
    return work_dir / f"page_{page:04d}"


def cache_key_material(source_sha: str, cfg: ConversionConfig) -> dict[str, Any]:
    options = dict(DEFAULT_QUALITY_OPTIONS)
    options.update({key: value for key, value in (cfg.options or {}).items() if not str(key).startswith("_")})
    return {
        "product_version": OCR_CACHE_VERSION,
        "engine_version": ENGINE_VERSION,
        "source_pdf_sha256": source_sha,
        "dpi": cfg.dpi,
        "language": cfg.lang,
        "psm": cfg.psm,
        "options": options,
        "models": model_identity(cfg.lang),
        "chunk_profile": cfg.chunk_profile,
    }


def load_cached_page(folder: Path, page: int, source_sha: str, config_sha: str) -> Optional[dict[str, Any]]:
    result_path = folder / "result.json"
    recognized_path = folder / "recognized.txt"
    page_md = folder / "page.md"
    if not result_path.is_file() or not recognized_path.is_file() or not page_md.is_file():
        return None
    try:
        result = read_json(result_path)
        text = recognized_path.read_text(encoding="utf-8").rstrip("\n")
    except (EngineError, OSError, UnicodeError):
        return None
    if not isinstance(result, dict):
        return None
    if result.get("page") != page or result.get("ocr_executed") is not True:
        return None
    if result.get("source_pdf_sha256") != source_sha or result.get("config_sha256") != config_sha:
        return None
    result["text"] = text  # somente objeto da página corrente; não é gravado no JSON
    return result


def _page_labels(pdf: Path, password: str, page_count: int) -> dict[int, str]:
    labels: dict[int, str] = {}
    if PdfReader is None:
        return labels
    reader = None
    try:
        reader = PdfReader(str(pdf), password=password or None, strict=False)
        values = list(getattr(reader, "page_labels", []) or [])
        for index in range(min(page_count, len(values))):
            value = str(values[index] or "").strip()
            if value:
                labels[index + 1] = value
    except Exception:
        # PageLabels é metadado auxiliar; não impede OCR real com PDFium.
        return {}
    return labels


def _sanitized_options(cfg: ConversionConfig) -> dict[str, Any]:
    return {key: value for key, value in (cfg.options or {}).items() if not str(key).startswith("_")}


def run_metadata(
    cfg: ConversionConfig,
    source_sha: str,
    page_count: int,
    title: str,
    tesseract_version: str,
    config_sha: str,
    labels: Optional[dict[int, str]] = None,
) -> dict[str, Any]:
    return {
        "product_version": PRODUCT_VERSION,
        "engine_version": ENGINE_VERSION,
        "source_pdf_sha256": source_sha,
        "source_pdf_path": str(cfg.pdf),
        "source_filename": redact_secret(cfg.pdf.name, cfg.password),
        "title": redact_secret(title, cfg.password),
        "pages": page_count,
        "language": cfg.lang,
        "dpi": cfg.dpi,
        "psm": cfg.psm,
        "jobs_requested": cfg.jobs,
        "ocr_execution": "sequential_pdfium_tesseract",
        "tesseract_version": tesseract_version,
        "config_sha256": config_sha,
        "quality_options": _sanitized_options(cfg),
        "model_identity": model_identity(cfg.lang),
        "page_labels_source": "pypdf",
        "page_labels_count": len(labels or {}),
    }


def load_run_metadata(work_dir: Path) -> dict[str, Any]:
    value = read_json(work_dir.expanduser().resolve() / "run.json")
    if not isinstance(value, dict) or not isinstance(value.get("pages"), int):
        raise EngineError("run.json inválido.")
    return value


def _ensure_store(work_dir: Path, metadata: dict[str, Any]) -> Store:
    store = Store(work_dir)
    labels: dict[int, str] = {}
    # Labels são mantidos no SQLite; versões anteriores podem não possuir o mapa.
    store.initialize(int(metadata["pages"]), labels)
    return store


def _read_page_result(work_dir: Path, page: int, *, require_ready: bool = True) -> tuple[dict[str, Any], str, PageRow]:
    metadata = load_run_metadata(work_dir)
    if page < 1 or page > int(metadata["pages"]):
        raise EngineError("page está fora do PDF.")
    with Store(work_dir) as store:
        row = store.get(page)
    if row is None:
        raise EngineError("Página não consta no índice SQLite.")
    if require_ready and row.status != "ready":
        raise EngineError("A página ainda não está pronta para revisão/exportação.")
    folder = page_dir(work_dir, page)
    try:
        result = read_json(folder / "result.json")
        text = (folder / "recognized.txt").read_text(encoding="utf-8").rstrip("\n")
    except (EngineError, OSError, UnicodeError) as exc:
        raise EngineError("Cache da página ausente ou ilegível.") from exc
    if not isinstance(result, dict) or result.get("page") != page or result.get("ocr_executed") is not True:
        raise EngineError("Resultado OCR da página inválido.")
    result["text"] = text
    return result, text, row


@contextlib.contextmanager
def conversion_lock(work_dir: Path) -> Iterator[None]:
    """Lock exclusivo de convert; review usa somente o lock transacional SQLite."""
    work_dir.mkdir(parents=True, exist_ok=True)
    path = work_dir / ".convert.lock"
    stream = path.open("a+b")
    try:
        try:
            if os.name == "nt":
                stream.seek(0)
                stream.write(b"0")
                stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as exc:
            raise EngineError("Já existe uma conversão ativa para este work_dir.") from exc
        yield
    finally:
        with contextlib.suppress(OSError):
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()


def _invalidate_artifacts(work_dir: Path, pages: Optional[Iterable[int]] = None) -> None:
    """Invalida lotes/manifestos sem remover cache OCR por página."""
    registry = work_dir / "chunk-outputs.json"
    if registry.is_file():
        with contextlib.suppress(Exception):
            for output in read_json(registry).get("outputs", []):
                destination = Path(output)
                manifest_path = destination / "manifest.json"
                if manifest_path.is_file():
                    manifest = read_json(manifest_path)
                    manifest["invalidated"] = True
                    manifest["invalidated_pages"] = list(pages or ())
                    atomic_write_json(manifest_path, manifest)
                    atomic_write_json(destination / "manifest.invalidated.json", {"invalidated": True, "pages": list(pages or ())})
    targets = [work_dir / "manifests", work_dir / "chunks", work_dir / "lotes"]
    for directory in targets:
        if not directory.is_dir():
            continue
        for item in directory.rglob("*"):
            if item.is_file() and item.suffix.lower() in {".json", ".md", ".txt", ".csv"}:
                with contextlib.suppress(OSError):
                    item.unlink()
    for name in ("manifest.json", "chunk_manifest.json", "chunks.json", "lotes.json"):
        with contextlib.suppress(OSError):
            (work_dir / name).unlink()
    marker = {
        "invalidated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pages": sorted({int(value) for value in pages or ()}),
        "scope": "pages" if pages else "all",
    }
    atomic_write_json(work_dir / "artifacts.invalidated.json", marker)


# ---------------------------------------------------------------------------
# Markdown, relatório e exportação streaming
# ---------------------------------------------------------------------------


def markdown_escape(line: str) -> str:
    line = re.sub(r"([\\`*_{}\[\]<>#|])", r"\\\1", line)
    line = re.sub(r"^(\d+)([.)])\s", r"\1\\\2 ", line)
    line = re.sub(r"^([-+])\s", r"\\\1 ", line)
    return line


def markdown_text(text: str) -> str:
    result: list[str] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        if not block:
            continue
        lines = block.splitlines()
        aligned = sum(bool(re.search(r"\S\s{3,}\S", line)) for line in lines)
        if aligned:
            fence = "`" * max(3, max((len(match.group()) + 1 for match in re.finditer(r"`+", block)), default=3))
            result.append(f"{fence}text\n{block}\n{fence}")
        else:
            result.append("  \n".join(markdown_escape(line) for line in lines))
    return "\n\n".join(result)


def public_page_result(result: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in result.items() if key not in {"text"}}


def compact_report_from_results(
    *, run_metadata: dict[str, Any], results: Iterable[dict[str, Any]], failures: Iterable[dict[str, Any]] = ()
) -> dict[str, Any]:
    """Compatibilidade para consumidores v1; nunca inclui page_results/textos."""
    rows = list(results)
    total = int(run_metadata["pages"])
    failed = list(failures)
    completed = sum(1 for item in rows if item.get("ocr_executed") is True)
    review_pages = [int(item["page"]) for item in rows if item.get("review_reasons") and not item.get("reviewed", False)]
    reviewed_pages = [int(item["page"]) for item in rows if item.get("reviewed", False)]
    report: dict[str, Any] = {
        **{key: value for key, value in run_metadata.items() if key != "source_pdf_path"},
        "ocr_pages_completed": completed,
        "ocr_pages_failed": len(failed),
        "coverage_complete": completed == total and not failed,
        "review_pages": sorted(review_pages),
        "reviewed_pages": sorted(reviewed_pages),
        "alert_pages": {category: sorted(int(item["page"]) for item in rows if any(alert.get("category") == category for alert in item.get("alerts", []))) for category in ("text", "structure", "information")},
        "counts": {"pending": max(0, total - completed - len(failed)), "processing": 0, "ready": completed, "failed": len(failed)},
    }
    if failed:
        report["failures"] = failed[:MAX_FAILURES_IN_REPORT]
        if len(failed) > MAX_FAILURES_IN_REPORT:
            report["failures_truncated"] = True
    return report


def build_report(*, run_metadata: dict[str, Any], results: list[dict[str, Any]], failures: list[dict[str, Any]]) -> dict[str, Any]:
    return compact_report_from_results(run_metadata=run_metadata, results=results, failures=failures)


def _page_markdown(*, page: int, label: Optional[str], text: str, result: dict[str, Any]) -> str:
    body = markdown_text(text) if text.strip() else "[Nenhum texto reconhecido; conferir se a página é vazia ou ilegível.]"
    lines = [f"## Página {page}"]
    if label and label != str(page):
        lines.append(f"> Rótulo PDF: {markdown_escape(label)}")
    lines.append(body)
    for table_index, table in enumerate(result.get("tables") or [], 1):
        structured = table.get("markdown")
        if isinstance(structured, str) and structured.strip():
            lines.append(f"### Tabela detectada {table_index} — página {page}")
            lines.append("> Estrutura local sugerida; o OCR linear acima permanece para conferência.")
            lines.append(structured)
        else:
            lines.append(f"> Tabela/estrutura complexa {table_index}: conferir células, coordenadas e HTML/JSON no cache da página.")
    stats = result.get("statistics") or {}
    mean = stats.get("mean_confidence")
    if mean is not None:
        lines.append(f"> Aviso de confiança OCR: média estimada de {float(mean):.2f}%; isso não é uma medida de exatidão textual validada.")
    reasons = [str(value) for value in (result.get("review_reasons") or []) if str(value).strip()]
    if isinstance(result.get("alerts"), list):
        for category, label_name in LABELS.items():
            messages = [str(alert.get("message", "")) for alert in result["alerts"] if alert.get("category") == category]
            if messages:
                prefix = "Evidência preservada" if result.get("reviewed") and category != "information" else "Alerta" if category != "information" else "Diagnóstico"
                lines.append(f"> {prefix} — {label_name}: " + " ".join(messages))
    elif reasons and result.get("reviewed", False):
        lines.append("> Evidência preservada da revisão: " + " ".join(reasons))
    elif reasons:
        lines.append("> Conferência recomendada: " + " ".join(reasons))
    if result.get("reviewed", False):
        lines.append("> Revisado manualmente no aplicativo.")
    return "\n\n".join(lines)


def markdown_document(*, title: str, source_filename: str, pages: int, lang: str, results: Iterable[dict[str, Any]]) -> str:
    """Compatibilidade v1; export_markdown usa a variante streaming abaixo."""
    by_page = {int(item["page"]): item for item in results}
    if set(by_page) != set(range(1, pages + 1)):
        raise EngineError("Resultados incompletos para gerar Markdown.")
    language_label = "Português (modelo Tesseract por)" if lang == "por" else f"{lang} (inclui modelo Tesseract por)"
    parts = [
        f"# {markdown_escape(title)}",
        f"**Arquivo de origem:** {markdown_escape(source_filename)}  \n**Páginas:** {pages}  \n**Idioma OCR:** {markdown_escape(language_label)}  \n**Processamento:** OCR real local / por",
        "> OCR aplicado a todas as páginas renderizadas, inclusive páginas com camada textual existente. O conteúdo abaixo vem do reconhecimento da imagem, sem resumo ou revisão automática. Confiança é uma estimativa do OCR, não uma medida de exatidão.",
    ]
    for number in range(1, pages + 1):
        item = by_page[number]
        parts.extend(["---", _page_markdown(page=number, label=item.get("label"), text=str(item.get("text", "")), result=item)])
    markdown = "\n\n".join(parts).rstrip() + "\n"
    headings = [int(value) for value in re.findall(r"^## Página (\d+)$", markdown, re.MULTILINE)]
    if headings != list(range(1, pages + 1)) or not markdown.endswith("\n"):
        raise EngineError("Verificação final do Markdown falhou.")
    return markdown


def _stream_markdown(work_dir: Path, metadata: dict[str, Any], output: Path, report: dict[str, Any]) -> None:
    pages = int(metadata["pages"])
    language = str(metadata.get("language", "por"))
    language_label = "Português (modelo Tesseract por)" if language == "por" else f"{language} (inclui modelo Tesseract por)"
    title = str(metadata.get("title") or Path(str(metadata.get("source_filename", "documento"))).stem)
    source_filename = str(metadata.get("source_filename", "documento.pdf"))
    output = output.expanduser().resolve()
    if output.suffix.lower() != ".md":
        raise EngineError("output deve ser um arquivo .md.")
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=str(output.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(f"# {markdown_escape(title)}\n\n")
            stream.write(f"**Arquivo de origem:** {markdown_escape(source_filename)}  \n**Páginas:** {pages}  \n**Idioma OCR:** {markdown_escape(language_label)}  \n**Processamento:** OCR real local / por\n\n")
            stream.write("> OCR aplicado a todas as páginas renderizadas, inclusive páginas com camada textual existente. O conteúdo abaixo vem do reconhecimento da imagem, sem resumo ou revisão automática. Confiança é uma estimativa do OCR, não uma medida de exatidão.\n")
            with Store(work_dir) as store:
                for page in range(1, pages + 1):
                    row = store.get(page)
                    if row is None or row.status != "ready":
                        raise EngineError(f"OCR incompleto; resultado ausente na página {page}.")
                    folder = page_dir(work_dir, page)
                    result = read_json(folder / "result.json")
                    if not isinstance(result, dict) or result.get("page") != page or result.get("ocr_executed") is not True:
                        raise EngineError(f"Resultado OCR inválido na página {page}.")
                    for key in ("source_pdf_sha256", "config_sha256"):
                        if metadata.get(key) and result.get(key) != metadata[key]:
                            raise EngineError(f"Identidade do resultado divergente na página {page}.")
                    if int(result.get("version", row.version)) != row.version:
                        raise EngineError(f"Revisão em atualização na página {page}; tente exportar novamente.")
                    text = (folder / "recognized.txt").read_text(encoding="utf-8").rstrip("\n")
                    result["text"] = text
                    stream.write("\n\n---\n\n")
                    stream.write(_page_markdown(page=page, label=row.label or result.get("label"), text=text, result=result))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, output)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp_name)


def export_markdown(work_dir: Path, output: Path) -> dict[str, Any]:
    work_dir = work_dir.expanduser().resolve()
    output = output.expanduser().resolve()
    metadata = load_run_metadata(work_dir)
    with Store(work_dir) as store:
        report = store.compact_report(total=int(metadata["pages"]))
    if report.get("coverage_complete") is not True:
        raise EngineError("OCR incompleto; Markdown final não será gerado.")
    _stream_markdown(work_dir, metadata, output, report)
    atomic_write_json(work_dir / "report.json", report)
    return {"output": str(output), "work_dir": str(work_dir), "report": report, "pages": report["pages"], "review_pages": report["review_pages"]}


# ---------------------------------------------------------------------------
# Configuração e comandos
# ---------------------------------------------------------------------------


def validate_config(raw: Any) -> ConversionConfig:
    if not isinstance(raw, dict):
        raise EngineError("Configuração deve ser um objeto JSON.")
    required = ("pdf", "output", "work_dir")
    if any(not isinstance(raw.get(key), str) or not raw.get(key).strip() for key in required):
        raise EngineError("Configuração exige pdf, output e work_dir.")
    try:
        dpi = int(raw.get("dpi", DEFAULT_DPI))
        psm = int(raw.get("psm", 3))
        jobs = int(raw.get("jobs", 1))
    except (TypeError, ValueError) as exc:
        raise EngineError("dpi, psm e jobs devem ser números inteiros.") from exc
    lang = raw.get("lang", "por")
    password = raw.get("password", "")
    if not isinstance(lang, str) or not lang.strip() or "por" not in {part.strip() for part in lang.split("+")}:  # noqa: SIM102
        raise EngineError("lang deve conter o modelo por.")
    if not isinstance(password, str):
        raise EngineError("password deve ser texto.")
    if not 72 <= dpi <= 600:
        raise EngineError("dpi deve estar entre 72 e 600.")
    if psm not in ALLOWED_PSM:
        raise EngineError("psm deve ser 3, 11 ou 6.")
    if not 1 <= jobs <= MAX_JOBS:
        raise EngineError(f"jobs deve estar entre 1 e {MAX_JOBS}.")
    raw_options = raw.get("options", {})
    if raw_options is None:
        raw_options = {}
    if not isinstance(raw_options, dict):
        raise EngineError("options deve ser um objeto JSON.")
    options = dict(DEFAULT_QUALITY_OPTIONS)
    for key in DEFAULT_QUALITY_OPTIONS:
        if key in raw_options:
            if not isinstance(raw_options[key], bool):
                raise EngineError(f"options.{key} deve ser booleano.")
            options[key] = raw_options[key]
    chunk_profile = raw.get("chunk_profile")
    if chunk_profile is not None and not isinstance(chunk_profile, dict):
        raise EngineError("chunk_profile deve ser um objeto JSON.")
    pdf = validate_pdf_path(Path(raw["pdf"]))
    output = Path(raw["output"]).expanduser().resolve()
    work_dir = Path(raw["work_dir"]).expanduser().resolve()
    if output.suffix.lower() != ".md" or output == pdf:
        raise EngineError("output deve ser um arquivo .md diferente do PDF.")
    if work_dir == pdf or work_dir == output:
        raise EngineError("work_dir deve ser diferente dos arquivos de entrada e saída.")
    return ConversionConfig(pdf, output, work_dir, dpi, lang.strip(), psm, jobs, password, options, chunk_profile)


def _result_has_identity(result: dict[str, Any], source_sha: str, config_sha: str) -> bool:
    return result.get("source_pdf_sha256") == source_sha and result.get("config_sha256") == config_sha and result.get("ocr_executed") is True


def process_page(
    document: Any,
    *,
    page: int,
    total: int,
    cfg: ConversionConfig,
    source_sha: str,
    config_sha: str,
    tesseract: str,
    store: Store,
    progress: Callable[[int, int, str], None],
) -> dict[str, Any]:
    folder = page_dir(cfg.work_dir, page)
    folder.mkdir(parents=True, exist_ok=True)
    cached = load_cached_page(folder, page, source_sha, config_sha)
    if cached is not None:
        store.set_ready(page, review_needed=bool(cached.get("review_reasons") and not cached.get("reviewed", False)), reviewed=bool(cached.get("reviewed", False)), version=int(cached.get("version", 1)), **alert_flags(cached.get("alerts", [])) if "alerts" in cached else {})
        progress(page, total, "resultado OCR retomado do cache")
        return cached

    store.set_processing(page)
    native_count = native_character_count(document, page)
    render_path = folder / "render.png"
    image = None
    try:
        progress(page, total, f"renderizando página a {cfg.dpi} DPI")
        image = render_page(document, page, cfg.dpi)
        atomic_save_png(image, render_path)
        progress(page, total, "executando OCR Tesseract")
        quality = _quality_module()
        if quality is not None and hasattr(quality, "recognize_page"):
            options = _quality_options(cfg)
            options["_native_character_count"] = native_count
            recognized = quality.recognize_page(image, page=page, tesseract=tesseract, lang=cfg.lang, psm=cfg.psm, output_dir=folder, options=options)
        else:
            first = recognize_image(render_path, page=page, tesseract=tesseract, lang=cfg.lang, psm=cfg.psm, output_dir=folder)
            candidates = [first]
            if review_reasons(first.get("text", ""), first.get("statistics") or {}, native_count) and cfg.psm != 11:
                candidates.append(recognize_image(render_path, page=page, tesseract=tesseract, lang=cfg.lang, psm=11, output_dir=folder))
            recognized = max(candidates, key=lambda value: float((value.get("statistics") or {}).get("weighted_characters") or 0.0))
        if not isinstance(recognized, dict):
            raise EngineError(f"Qualidade OCR retornou formato inválido na página {page}.")
        text = str(recognized.get("text", "")).replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        stats = recognized.get("statistics")
        if not isinstance(stats, dict):
            raise EngineError(f"Qualidade OCR não retornou statistics na página {page}.")
        extra = recognized.get("review_reasons_extra") or []
        if not isinstance(extra, list):
            extra = [str(extra)]
        alerts = build_alerts(text, stats, native_count, extra)
        reasons = review_messages(alerts)
        dimensions = recognized.get("dimensions")
        if not isinstance(dimensions, dict):
            dimensions = {"width": int(getattr(image, "width", 0)), "height": int(getattr(image, "height", 0))}
        result: dict[str, Any] = {
            "product_version": PRODUCT_VERSION,
            "engine_version": ENGINE_VERSION,
            "page": page,
            "ocr_executed": True,
            "version": 1,
            "native_character_count": native_count,
            "source_pdf_sha256": source_sha,
            "config_sha256": config_sha,
            "statistics": stats,
            "words": recognized.get("words") if isinstance(recognized.get("words"), list) else [],
            "lines": recognized.get("lines") if isinstance(recognized.get("lines"), list) else [],
            "blocks": recognized.get("blocks") if isinstance(recognized.get("blocks"), list) else [],
            "chosen_psm": recognized.get("chosen_psm", cfg.psm),
            "chosen_model": recognized.get("chosen_model", "tessdata_fast"),
            "second_pass": recognized.get("second_pass", {}),
            "candidates": recognized.get("candidates", []),
            "model_identity": recognized.get("model_identity", model_identity(cfg.lang)),
            "alerts": alerts,
            "attempts": recognized.get("attempts", 1),
            "transformations": recognized.get("transformations") if isinstance(recognized.get("transformations"), list) else [],
            "dimensions": dimensions,
            "tables": recognized.get("tables") if isinstance(recognized.get("tables"), list) else [],
            "events": recognized.get("events") if isinstance(recognized.get("events"), list) else [],
            "printed_labels": recognized.get("printed_labels") if isinstance(recognized.get("printed_labels"), list) else [],
            "review_reasons_extra": [str(value) for value in extra],
            "limitations": recognized.get("limitations") if isinstance(recognized.get("limitations"), list) else [],
            "review_reasons": reasons,
            "review_reasons_original": list(reasons),
            "reviewed": False,
            "reviewed_at": None,
        }
        row = store.get(page)
        if row and row.label:
            result["label"] = row.label
        atomic_write_text(folder / "recognized.txt", text + "\n")
        atomic_write_json(folder / "result.json", result)
        atomic_write_text(folder / "page.md", _page_markdown(page=page, label=result.get("label"), text=text, result=result) + "\n")
        store.set_ready(page, review_needed=bool(reasons), reviewed=False, version=1, **alert_flags(alerts))
        progress(page, total, f"OCR concluído; {stats.get('word_count', 0)} palavras")
        result["text"] = text
        return result
    except EngineError as exc:
        with contextlib.suppress(Exception):
            store.set_failed(page, str(exc))
        raise
    except Exception as exc:
        with contextlib.suppress(Exception):
            store.set_failed(page, "Falha inesperada no OCR")
        raise EngineError(f"Falha no OCR da página {page}.") from exc
    finally:
        if image is not None:
            with contextlib.suppress(Exception):
                image.close()
        with contextlib.suppress(FileNotFoundError):
            render_path.unlink()


def review_command(work_dir: Path, page: int, text_file: Path) -> dict[str, Any]:
    work_dir = work_dir.expanduser().resolve()
    if page < 1:
        raise EngineError("page deve ser maior que zero.")
    text_file = text_file.expanduser().resolve()
    if not text_file.is_file():
        raise EngineError("text-file não encontrado.")
    metadata = load_run_metadata(work_dir)
    if page > int(metadata["pages"]):
        raise EngineError("page está fora do PDF.")
    try:
        text = text_file.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    except (OSError, UnicodeError) as exc:
        raise EngineError("text-file deve ser um texto UTF-8 legível.") from exc
    with Store(work_dir) as store:
        row = store.get(page)
        if row is None or row.status != "ready":
            raise EngineError("A revisão só pode tocar uma página OCR pronta.")
        folder = page_dir(work_dir, page)
        result_path = folder / "result.json"
        result = read_json(result_path)
        if not isinstance(result, dict) or result.get("page") != page or result.get("ocr_executed") is not True:
            raise EngineError("Resultado OCR da página inválido.")
        original_reasons = result.get("review_reasons_original") or result.get("review_reasons") or []
        if not isinstance(original_reasons, list):
            original_reasons = [str(original_reasons)]
        result["review_reasons_original"] = [str(value) for value in original_reasons]
        result["review_reasons"] = [str(value) for value in original_reasons]
        result["reviewed"] = True
        result["reviewed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        result["version"] = row.version + 1
        atomic_write_text(folder / "recognized.txt", text + "\n")
        atomic_write_json(result_path, {key: value for key, value in result.items() if key != "text"})
        atomic_write_text(folder / "page.md", _page_markdown(page=page, label=row.label or result.get("label"), text=text, result=result) + "\n")
        updated = store.mark_reviewed(page, review_needed=False, version=result["version"])
        report = store.compact_report(total=int(metadata["pages"]))
    atomic_write_json(work_dir / "report.json", report)
    _invalidate_artifacts(work_dir, [page])
    return {"page": page, "work_dir": str(work_dir), "reviewed": True, "version": updated.version, "report": report}


def _report_from_store(work_dir: Path, metadata: dict[str, Any]) -> dict[str, Any]:
    with Store(work_dir) as store:
        return store.compact_report(total=int(metadata["pages"]))


def convert_command(cfg: ConversionConfig, tesseract_arg: Optional[str]) -> dict[str, Any]:
    tesseract = resolve_tesseract(tesseract_arg)
    tesseract_version = validate_tesseract(tesseract, cfg.lang)
    source_sha = sha256_file(cfg.pdf)
    config_sha = sha256_json(cache_key_material(source_sha, cfg))
    cfg.work_dir.mkdir(parents=True, exist_ok=True)
    with conversion_lock(cfg.work_dir):
        with open_document(cfg.pdf, cfg.password) as document:
            page_count = int(len(document))
            if page_count < 1:
                raise EngineError("PDF não contém páginas.")
            title = document.get_metadata_value("Title") or cfg.pdf.stem
            labels = _page_labels(cfg.pdf, cfg.password, page_count)
            metadata = run_metadata(cfg, source_sha, page_count, title, tesseract_version, config_sha, labels)
            marker = cfg.work_dir / "run.json"
            if marker.is_file():
                existing = read_json(marker)
                if not isinstance(existing, dict) or existing.get("config_sha256") != config_sha or existing.get("source_pdf_sha256") != source_sha:
                    raise EngineError("work_dir pertence a outro PDF ou configuração; escolha outro diretório.")
                metadata = existing
            else:
                atomic_write_json(marker, metadata)
            with Store(cfg.work_dir) as store:
                store.initialize(page_count, labels)
                report = store.compact_report(total=page_count)
                atomic_write_json(cfg.work_dir / "report.json", report)
                emit({"type": "started", "total": page_count, "work_dir": str(cfg.work_dir), "report": report})

                provisional = Path(str(cfg.output) + ".part")
                atomic_write_text(provisional, f"# {markdown_escape(str(metadata.get('title') or cfg.pdf.stem))}\n\n> SAÍDA PROVISÓRIA — OCR em andamento. Páginas e revisões podem estar incompletas.\n")

                def progress(current_page: int, total: int, message: str) -> None:
                    emit({"type": "progress", "page": current_page, "total": total, "message": message})

                for number in range(1, page_count + 1):
                    try:
                        result = process_page(document, page=number, total=page_count, cfg=cfg, source_sha=source_sha, config_sha=config_sha, tesseract=tesseract, store=store, progress=progress)
                    except EngineError as exc:
                        store.set_failed(number, str(exc))
                        report = store.compact_report(total=page_count)
                        atomic_write_json(cfg.work_dir / "report.json", report)
                        emit({"type": "progress", "page": number, "total": page_count, "message": "falha no OCR da página"})
                        continue
                    report = store.compact_report(total=page_count)
                    atomic_write_json(cfg.work_dir / "report.json", report)
                    row = store.get(number)
                    with provisional.open("a", encoding="utf-8", newline="\n") as partial:
                        partial.write("\n---\n\n")
                        partial.write((page_dir(cfg.work_dir, number) / "page.md").read_text(encoding="utf-8"))
                        partial.flush()
                    emit({"type": "page_ready", "page": number, "total": page_count, "work_dir": str(cfg.work_dir), "version": int(row.version if row else result.get("version", 1)), "report": report})

                report = store.compact_report(total=page_count)
                atomic_write_json(cfg.work_dir / "report.json", report)
        if report.get("coverage_complete") is not True:
            raise EngineError("OCR incompleto; Markdown final não gerado. Consulte report.json.")
        export_result = export_markdown(cfg.work_dir, cfg.output)
        with contextlib.suppress(FileNotFoundError):
            provisional.unlink()
        complete_report = export_result["report"]
        emit({"type": "complete", "output": str(cfg.output), "work_dir": str(cfg.work_dir), "report": complete_report})
        return export_result


def pages_command(work_dir: Path, offset: int, limit: int, only_review: bool, ready_only: bool = False, alert_category: str = "") -> dict[str, Any]:
    work_dir = work_dir.expanduser().resolve()
    metadata = load_run_metadata(work_dir)
    if offset < 0 or limit < 1 or limit > MAX_PAGES_QUERY:
        raise EngineError("offset deve ser não negativo e limit deve estar entre 1 e 100.")
    with Store(work_dir) as store:
        rows = store.list_pages(offset=offset, limit=limit, only_review=only_review, ready_only=ready_only, alert_category=alert_category)
        matched = store.matched_total(only_review=only_review, ready_only=ready_only, alert_category=alert_category)
    return {"pages": [row.as_dict() for row in rows], "total": matched, "physical_total": int(metadata["pages"]), "offset": offset, "limit": limit}


def _load_chunking() -> Any:
    try:
        import chunking  # type: ignore

        return chunking
    except ImportError:
        try:
            from . import chunking  # type: ignore

            return chunking
        except ImportError as exc:
            raise EngineError("Módulo chunking.py não disponível.") from exc


def chunks_command(work_dir: Path, output_dir: Path, profile_file: Optional[Path]) -> dict[str, Any]:
    work_dir = work_dir.expanduser().resolve()
    output_dir = output_dir.expanduser().resolve()
    metadata = load_run_metadata(work_dir)
    profile: dict[str, Any] = {}
    if profile_file is not None:
        value = read_json(profile_file.expanduser().resolve())
        if not isinstance(value, dict):
            raise EngineError("profile-file deve conter um objeto JSON.")
        profile = value
    with Store(work_dir) as store:
        report = store.compact_report(total=int(metadata["pages"]))
    if report.get("coverage_complete") is not True and profile.get("publish_partial") is not True:
        raise EngineError("OCR incompleto; chunks só pode usar cobertura completa.")
    module = _load_chunking()
    generate = getattr(module, "generate_chunks", None)
    if not callable(generate):
        raise EngineError("chunking.py não fornece generate_chunks.")
    try:
        generated = generate(work_dir=work_dir, output_dir=output_dir, profile=profile)
    except Exception as exc:
        raise EngineError(str(exc)) from exc
    registry = work_dir / "chunk-outputs.json"
    outputs = read_json(registry).get("outputs", []) if registry.is_file() else []
    if str(output_dir) not in outputs:
        outputs.append(str(output_dir))
    atomic_write_json(registry, {"outputs": outputs})
    if isinstance(generated, dict):
        return {"work_dir": str(work_dir), "output_dir": str(output_dir), "report": report, "manifest": str(output_dir / "manifest.json"), "coverage_complete": generated.get("coverage_complete"), "chunks": len(generated.get("ranges", generated.get("chunks", []))), "canonical_sha256": generated.get("canonical_sha256"), "byte_count": generated.get("byte_count")}
    return {"work_dir": str(work_dir), "output_dir": str(output_dir), "report": report, "result": generated}


def _preview_transform(image: Any, transformations: Any) -> Any:
    if not transformations:
        return image
    quality = _quality_module()
    transform = getattr(quality, "transform_for_preview", None) if quality is not None else None
    if not callable(transform):
        return image
    transformed = transform(image, transformations)
    return transformed if transformed is not None else image


def preview_command(pdf: Optional[Path], page: int, output: Path, password: str, work_dir: Optional[Path] = None) -> dict[str, Any]:
    if page < 1:
        raise EngineError("page deve ser maior que zero.")
    metadata: Optional[dict[str, Any]] = None
    result: dict[str, Any] = {}
    if work_dir is not None:
        work_dir = work_dir.expanduser().resolve()
        metadata = load_run_metadata(work_dir)
        if pdf is None:
            source = metadata.get("source_pdf_path")
            if not isinstance(source, str) or not source:
                raise EngineError("preview exige --pdf ou source_pdf_path no work_dir.")
            pdf = Path(source)
        folder = page_dir(work_dir, page)
        result_path = folder / "result.json"
        if result_path.is_file():
            loaded = read_json(result_path)
            if isinstance(loaded, dict):
                result = loaded
    if pdf is None:
        raise EngineError("preview exige --pdf ou --work-dir com source_pdf_path.")
    pdf = validate_pdf_path(pdf)
    output = output.expanduser().resolve()
    if output.suffix.lower() != ".png":
        raise EngineError("preview output deve ser um arquivo .png.")
    image = None
    transformed = None
    with open_document(pdf, password) as document:
        if page > len(document):
            raise EngineError("page está fora do PDF.")
        image = render_page(document, page, PREVIEW_DPI)
        try:
            transformed = _preview_transform(image, result.get("transformations") or [])
            atomic_save_png(transformed, output)
        finally:
            if transformed is not None and transformed is not image:
                with contextlib.suppress(Exception):
                    transformed.close()
            if image is not None:
                with contextlib.suppress(Exception):
                    image.close()
    return {"output": str(output), "page": page, "dpi": PREVIEW_DPI, "work_dir": str(work_dir) if work_dir else None}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parser_for_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DocReady AI — PDF para Markdown com OCR real local pt-BR.")
    parser.add_argument("--tesseract", help="Caminho opcional para tesseract(.exe); sem ele usa runtime/tesseract ou PATH.")
    commands = parser.add_subparsers(dest="command", required=True)

    inspect_parser = commands.add_parser("inspect", help="Inspecionar páginas e título do PDF.")
    inspect_parser.add_argument("--pdf", required=True, type=Path)
    inspect_parser.add_argument("--password", default="")

    convert_parser = commands.add_parser("convert", help="Executar OCR em todas as páginas.")
    convert_parser.add_argument("--config", required=True, type=Path)

    export_parser = commands.add_parser("export", help="Regenerar Markdown a partir do cache/revisões.")
    export_parser.add_argument("--work-dir", required=True, type=Path)
    export_parser.add_argument("--output", required=True, type=Path)

    review_parser = commands.add_parser("review", help="Aplicar revisão UTF-8 a uma página pronta.")
    review_parser.add_argument("--work-dir", required=True, type=Path)
    review_parser.add_argument("--page", required=True, type=int)
    review_parser.add_argument("--text-file", required=True, type=Path)

    preview_parser = commands.add_parser("preview", help="Renderizar thumbnail PNG sob demanda.")
    preview_parser.add_argument("--config", type=Path, help="JSON temporário com pdf,page,output,password,work_dir.")
    preview_parser.add_argument("--pdf", type=Path)
    preview_parser.add_argument("--work-dir", type=Path)
    preview_parser.add_argument("--page", type=int)
    preview_parser.add_argument("--output", type=Path)
    preview_parser.add_argument("--password", default="")

    review_preview_parser = commands.add_parser("review-preview", help="Renderizar preview usando transformações da qualidade da página.")
    review_preview_parser.add_argument("--config", type=Path)
    review_preview_parser.add_argument("--work-dir", required=False, type=Path)
    review_preview_parser.add_argument("--pdf", type=Path)
    review_preview_parser.add_argument("--page", type=int)
    review_preview_parser.add_argument("--output", type=Path)
    review_preview_parser.add_argument("--password", default="")

    pages_parser = commands.add_parser("pages", help="Consultar páginas do índice SQLite.")
    pages_parser.add_argument("--work-dir", required=True, type=Path)
    pages_parser.add_argument("--ready-only", action="store_true")
    pages_parser.add_argument("--offset", default=0, type=int)
    pages_parser.add_argument("--limit", default=100, type=int)
    pages_parser.add_argument("--only-review", action="store_true")
    pages_parser.add_argument("--alert-category", choices=("text", "structure", "information"), default="")

    chunks_parser = commands.add_parser("chunks", help="Gerar lotes chamando backend/chunking.py.")
    chunks_parser.add_argument("--work-dir", required=True, type=Path)
    chunks_parser.add_argument("--output-dir", required=True, type=Path)
    chunks_parser.add_argument("--profile-file", type=Path)
    return parser


def _preview_from_args(args: argparse.Namespace) -> dict[str, Any]:
    raw: dict[str, Any] = {}
    if args.config is not None:
        value = _consume_json_config(args.config)
        if not isinstance(value, dict):
            raise EngineError("Configuração de preview deve ser um objeto JSON.")
        raw = value
    pdf_value = raw.get("pdf", args.pdf)
    page_value = raw.get("page", args.page)
    output_value = raw.get("output", args.output)
    password = raw.get("password", args.password)
    work_value = raw.get("work_dir", args.work_dir)
    if not isinstance(password, str):
        raise EngineError("password deve ser texto.")
    if page_value is None or output_value is None:
        raise EngineError("preview exige page e output.")
    return preview_command(Path(pdf_value) if pdf_value else None, int(page_value), Path(output_value), password, Path(work_value) if work_value else None)


def main(argv: Optional[list[str]] = None) -> int:
    parser = parser_for_cli()
    args = parser.parse_args(argv)
    try:
        try:
            import offline
            import winlimits
        except ImportError:
            from . import offline, winlimits
        offline.install()
        try:
            winlimits.attach_job()
        except RuntimeError as exc:
            raise EngineError(str(exc)) from exc
        if args.command == "inspect":
            emit(inspect_pdf(args.pdf, args.password))
        elif args.command == "convert":
            raw = _consume_json_config(args.config)
            cfg = validate_config(raw)
            convert_command(cfg, args.tesseract)
        elif args.command == "export":
            emit(export_markdown(args.work_dir, args.output))
        elif args.command == "review":
            emit(review_command(args.work_dir, args.page, args.text_file))
        elif args.command == "preview":
            emit(_preview_from_args(args))
        elif args.command == "review-preview":
            emit(_preview_from_args(args))
        elif args.command == "pages":
            emit(pages_command(args.work_dir, args.offset, args.limit, args.only_review, args.ready_only, args.alert_category))
        elif args.command == "chunks":
            emit(chunks_command(args.work_dir, args.output_dir, args.profile_file))
        else:  # pragma: no cover
            raise EngineError("Comando ausente.")
        return 0
    except (EngineError, StoreError) as exc:
        message = str(exc)
        if args.command in {"convert"}:
            emit({"type": "error", "message": message})
        elif args.command == "inspect":
            emit({"pagecount": None, "title": "", "erro": message})
        else:
            emit({"erro": message})
        return 1
    except Exception:
        if args.command == "convert":
            emit({"type": "error", "message": "Erro interno no backend."})
        elif args.command == "inspect":
            emit({"pagecount": None, "title": "", "erro": "Erro interno no backend."})
        else:
            emit({"erro": "Erro interno no backend."})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
