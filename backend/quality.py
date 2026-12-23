"""Quality helpers for local OCR pages.

This module intentionally has no dependency on the PDF engine.  It consumes a
Pillow image, invokes a local Tesseract executable, and keeps the linear OCR
result as the canonical text.  Layout/table/event observations are explicitly
heuristic and never replace or authenticate the OCR text.
"""

from __future__ import annotations

import csv
import html
import json
import math
import os
import re
import statistics
import subprocess
import tempfile
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from PIL import Image, ImageFilter, ImageOps


PROCESS_TIMEOUT_SECONDS = 180
DEFAULT_MAX_ATTEMPTS = 4
MAX_ATTEMPTS_HARD_LIMIT = 4
EVENT_TEMPLATE_VERSION = "quality-events-v1"
TABLE_TEMPLATE_VERSION = "quality-tables-v1"

# Layout extraction is deliberately bounded.  A very dense grid is an
# unsupported/ambiguous observation, not a reason to spend quadratic time or
# manufacture thousands of cells/tokens.
TABLE_MAX_ROWS = 60
TABLE_MAX_COLUMNS = 40
TABLE_MAX_CELLS = 2_000
TABLE_MAX_TOKENS = 5_000
TABLE_MAX_MISSING_BORDERS = 100


class QualityError(RuntimeError):
    """Erro de OCR/qualidade que não expõe o conteúdo do processo filho."""


# ---------------------------------------------------------------------------
# Small, dependency-free geometry and data helpers
# ---------------------------------------------------------------------------


def _number(value: Any, default: float = 0.0) -> float:
    try:
        if isinstance(value, str):
            value = value.strip().replace(",", ".")
        return float(value)
    except (TypeError, ValueError):
        return default


def _integer(value: Any, default: int = 0) -> int:
    try:
        return int(float(str(value).strip().replace(",", ".")))
    except (TypeError, ValueError):
        return default


def _round(value: float, places: int = 2) -> float:
    return round(float(value), places)


def _bbox(left: Any, top: Any, width: Any, height: Any) -> dict[str, int]:
    return {
        "left": int(round(_number(left))),
        "top": int(round(_number(top))),
        "width": max(0, int(round(_number(width)))),
        "height": max(0, int(round(_number(height)))),
    }


def _bbox_right(box: Mapping[str, Any]) -> int:
    return int(box.get("left", 0)) + int(box.get("width", 0))


def _bbox_bottom(box: Mapping[str, Any]) -> int:
    return int(box.get("top", 0)) + int(box.get("height", 0))


def _union_boxes(boxes: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    valid = [box for box in boxes if box]
    if not valid:
        return _bbox(0, 0, 0, 0)
    left = min(int(box.get("left", 0)) for box in valid)
    top = min(int(box.get("top", 0)) for box in valid)
    right = max(_bbox_right(box) for box in valid)
    bottom = max(_bbox_bottom(box) for box in valid)
    return _bbox(left, top, right - left, bottom - top)


def _intersection_area(first: Mapping[str, Any], second: Mapping[str, Any]) -> int:
    left = max(int(first.get("left", 0)), int(second.get("left", 0)))
    top = max(int(first.get("top", 0)), int(second.get("top", 0)))
    right = min(_bbox_right(first), _bbox_right(second))
    bottom = min(_bbox_bottom(first), _bbox_bottom(second))
    return max(0, right - left) * max(0, bottom - top)


def _as_image(image: Any) -> Image.Image:
    if isinstance(image, Image.Image):
        return image.convert("RGB").copy()
    path = Path(image).expanduser()
    try:
        with Image.open(path) as opened:
            return opened.convert("RGB").copy()
    except (OSError, TypeError, ValueError) as exc:
        raise QualityError("Imagem da página ilegível.") from exc


def _white_fill(image: Image.Image) -> int | tuple[int, int, int]:
    return 255 if image.mode in {"1", "L", "I", "F", "I;16"} else (255, 255, 255)


def _rotate_clockwise(image: Image.Image, degrees: int) -> Image.Image:
    degrees = int(degrees) % 360
    if degrees == 0:
        return image.copy()
    transpose = getattr(Image, "Transpose", Image)
    if degrees == 90:
        return image.transpose(transpose.ROTATE_270)
    if degrees == 180:
        return image.transpose(transpose.ROTATE_180)
    if degrees == 270:
        return image.transpose(transpose.ROTATE_90)
    return image.rotate(-degrees, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=_white_fill(image))


def _rotate_pillow(image: Image.Image, angle: float, *, expand: bool = True) -> Image.Image:
    # Pillow positive angles are counter-clockwise.  Deskew records this angle
    # directly, while OSD cardinal rotations use _rotate_clockwise above.
    return image.rotate(
        float(angle),
        resample=Image.Resampling.BICUBIC,
        expand=expand,
        fillcolor=_white_fill(image),
    )


def _normalise_transform(transform: Any) -> tuple[str, float, bool]:
    """Return (kind, angle, clockwise) for public preview transformations."""
    if isinstance(transform, Mapping):
        kind = str(transform.get("type", transform.get("kind", transform.get("name", "")))).lower()
        angle = _number(transform.get("angle", transform.get("degrees", 0)))
        clockwise = bool(transform.get("clockwise", transform.get("direction") == "clockwise"))
        return kind, angle, clockwise
    text = str(transform).strip().lower()
    angle_match = re.search(r"(-?\d+(?:[.,]\d+)?)", text)
    angle = _number(angle_match.group(1)) if angle_match else 0.0
    if "deskew" in text or "skew" in text:
        return "deskew", angle, False
    if "enhanc" in text or "gray" in text or "grey" in text or "binar" in text:
        return "enhance", angle, False
    return "rotation", angle, True


def transform_for_preview(image: Any, transformations: Sequence[Any] | None) -> Image.Image:
    """Reproduce only selected geometric transforms, never image enhancement.

    The function returns a new PIL image.  This is deliberately separate from
    OCR preprocessing so a UI preview retains the page's visual appearance.
    """
    result = _as_image(image)
    for transform in transformations or []:
        kind, angle, clockwise = _normalise_transform(transform)
        kind = kind.replace("_", "-")
        if kind in {"enhance", "enhancement", "gray", "grey", "binarize", "binarization", "median"}:
            continue
        if kind in {"rotate", "rotation", "orientation", "osd"}:
            result = _rotate_clockwise(result, int(round(angle)) % 360) if clockwise else _rotate_pillow(result, angle)
        elif kind in {"deskew", "skew"}:
            result = _rotate_pillow(result, angle)
    return result


# ---------------------------------------------------------------------------
# TSV parsing and regional statistics
# ---------------------------------------------------------------------------


def _empty_statistics() -> dict[str, Any]:
    return {
        "word_count": 0,
        "mean_confidence": None,
        "low_confidence_fraction": 1.0,
        "weighted_characters": 0.0,
    }


def _line_text(words: Sequence[Mapping[str, Any]]) -> str:
    if not words:
        return ""
    ordered = sorted(words, key=lambda item: (int(item.get("left", 0)), int(item.get("top", 0))))
    median_width = statistics.median(
        max(2.0, _number(word.get("width")) / max(1, len(str(word.get("text", ""))))) for word in ordered
    )
    pieces = [str(ordered[0].get("text", ""))]
    previous_right = int(ordered[0].get("left", 0)) + int(ordered[0].get("width", 0))
    for word in ordered[1:]:
        left = int(word.get("left", 0))
        gap = left - previous_right
        spaces = max(3, min(100, round(gap / median_width))) if gap > median_width * 2.5 else 1
        pieces.append(" " * spaces + str(word.get("text", "")))
        previous_right = left + int(word.get("width", 0))
    return "".join(pieces).strip()


def _parse_tsv_rows(tsv: str) -> tuple[str, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Tesseract TSV while preserving block/line order and geometry."""
    words: list[dict[str, Any]] = []
    try:
        reader = csv.DictReader(tsv.splitlines(), delimiter="\t")
        for row in reader:
            if not row:
                continue
            level = _integer(row.get("level"), 0)
            text = str(row.get("text", "") or "").strip()
            if level != 5 or not text:
                continue
            conf = _number(row.get("conf"), 0.0)
            box = _bbox(row.get("left"), row.get("top"), row.get("width"), row.get("height"))
            word: dict[str, Any] = {
                "page_num": _integer(row.get("page_num"), 1),
                "block_num": _integer(row.get("block_num"), 0),
                "par_num": _integer(row.get("par_num"), 0),
                "line_num": _integer(row.get("line_num"), 0),
                "word_num": _integer(row.get("word_num"), len(words) + 1),
                "left": box["left"],
                "top": box["top"],
                "width": box["width"],
                "height": box["height"],
                "bbox": box,
                "text": text,
                "conf": _round(conf),
                "confidence": _round(conf),
            }
            words.append(word)
    except (csv.Error, TypeError, ValueError):
        # A malformed TSV is an empty layout result; the local TXT may still
        # be retained as a visible fallback by _ocr_candidate.
        words = []

    if not words:
        return "", _empty_statistics(), [], [], []

    grouped: OrderedDict[tuple[int, int, int], list[dict[str, Any]]] = OrderedDict()
    block_order: list[int] = []
    for word in words:
        line_key = (word["block_num"], word["par_num"], word["line_num"])
        grouped.setdefault(line_key, []).append(word)
        if word["block_num"] not in block_order:
            block_order.append(word["block_num"])

    lines: list[dict[str, Any]] = []
    for index, (key, line_words) in enumerate(grouped.items()):
        ordered = sorted(line_words, key=lambda item: (item["left"], item["top"]))
        box = _union_boxes(word["bbox"] for word in ordered)
        confidence_values = [max(0.0, _number(word["confidence"])) for word in ordered]
        lines.append(
            {
                "order": index,
                "block_num": key[0],
                "par_num": key[1],
                "line_num": key[2],
                "text": _line_text(ordered),
                "bbox": box,
                "confidence": _round(statistics.mean(confidence_values)),
                "word_count": len(ordered),
                "word_indices": [words.index(word) for word in ordered],
            }
        )

    blocks: list[dict[str, Any]] = []
    for block_index, block_number in enumerate(block_order):
        block_lines = [line for line in lines if line["block_num"] == block_number]
        block_lines.sort(key=lambda item: item["order"])
        confidence_values = [line["confidence"] for line in block_lines]
        blocks.append(
            {
                "order": block_index,
                "block_num": block_number,
                "text": "\n".join(str(line["text"]) for line in block_lines),
                "bbox": _union_boxes(line["bbox"] for line in block_lines),
                "confidence": _round(statistics.mean(confidence_values)) if confidence_values else None,
                "line_count": len(block_lines),
                "line_orders": [line["order"] for line in block_lines],
            }
        )

    # Preserve reading order and paragraph separation, without combining words
    # from another candidate image.
    paragraphs: list[str] = []
    current_paragraph: tuple[int, int] | None = None
    current_lines: list[str] = []
    for line in lines:
        paragraph = (line["block_num"], line["par_num"])
        if current_paragraph is not None and paragraph != current_paragraph:
            if current_lines:
                paragraphs.append("\n".join(current_lines))
            current_lines = []
        current_paragraph = paragraph
        current_lines.append(str(line["text"]))
    if current_lines:
        paragraphs.append("\n".join(current_lines))

    confidence_values = [max(0.0, _number(word["confidence"])) for word in words]
    stats = {
        "word_count": len(words),
        "mean_confidence": _round(statistics.mean(confidence_values)),
        "low_confidence_fraction": _round(sum(value < 60 for value in confidence_values) / len(words), 4),
        "weighted_characters": _round(
            sum(len(str(word["text"])) * max(0.0, _number(word["confidence"])) / 100.0 for word in words)
        ),
    }
    return "\n\n".join(paragraphs).strip(), stats, words, lines, blocks


def parse_tsv(tsv: str) -> tuple[str, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Public parser useful for deterministic tests and callers with TSV data."""
    return _parse_tsv_rows(tsv)


# ---------------------------------------------------------------------------
# Local Tesseract execution and candidate selection
# ---------------------------------------------------------------------------


def _default_run_checked(command: list[str], *, timeout: int, label: str) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QualityError(f"{label} falhou ou excedeu o tempo limite.") from exc
    if result.returncode != 0:
        raise QualityError(f"{label} terminou com erro.")
    return result


def _call_runner(runner: Callable[..., Any], command: list[str], *, timeout: int, label: str) -> Any:
    try:
        return runner(command, timeout=timeout, label=label)
    except TypeError as keyword_error:
        # A small compatibility path for test doubles using the documented
        # positional spelling run_checked(command, timeout, label).
        try:
            return runner(command, timeout, label)
        except TypeError:
            raise keyword_error


def _result_stdout(result: Any) -> str:
    if isinstance(result, Mapping):
        return str(result.get("stdout", "") or "")
    return str(getattr(result, "stdout", "") or "")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def _read_first_artifact(output_base: Path, suffix: str) -> str:
    """Read both Tesseract's ``base + suffix`` and suffix-replaced bases.

    The real executable uses the former.  Small local runners often use
    ``Path(base).with_suffix(suffix)``; accepting both keeps the callback
    contract deterministic without changing the command sent to Tesseract.
    """
    candidates = [Path(str(output_base) + suffix), output_base.with_suffix(suffix)]
    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        value = _read_text(candidate)
        if value:
            return value
    return ""


def _ocr_candidate(
    image: Image.Image,
    *,
    work_dir: Path,
    name: str,
    page: int,
    tesseract: str,
    lang: str,
    psm: int,
    runner: Callable[..., Any],
    transformations: list[dict[str, Any]],
    model: str = "tessdata_fast",
    tessdata_dir: str | None = None,
    oem: int | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    input_path = work_dir / f"{name}.png"
    output_base = work_dir / f"{name}.ocr"
    image.save(input_path, format="PNG")
    command = [
        tesseract,
        str(input_path),
        str(output_base),
        "-l",
        lang,
        "--psm",
        str(int(psm)),
    ]
    if oem is not None:
        command.extend(["--oem", str(int(oem))])
    if tessdata_dir:
        command.extend(["--tessdata-dir", str(tessdata_dir)])
    command.extend(["txt", "tsv"])
    _call_runner(runner, command, timeout=PROCESS_TIMEOUT_SECONDS, label=f"OCR da página {page}")
    tsv = _read_first_artifact(output_base, ".tsv")
    txt = _read_first_artifact(output_base, ".txt")
    text, stats, words, lines, blocks = _parse_tsv_rows(tsv)
    if not text and txt.strip():
        # TSV remains authoritative for geometry/confidence.  This fallback is
        # only for a Tesseract installation/test double that emitted TXT but no
        # usable level-5 rows.
        text = txt.strip()
    return {
        "text": text,
        "statistics": stats,
        "words": words,
        "lines": lines,
        "blocks": blocks,
        "psm": int(psm),
        "transformations": [dict(item) for item in transformations],
        "dimensions": {"width": image.width, "height": image.height},
        "tsv": tsv,
        "txt": txt if txt else text,
        "source": source or name,
        "model": model,
        "error": None,
        "image": image,
    }


def _parse_osd(text: str) -> tuple[int | None, float | None, str | None]:
    rotate_match = re.search(r"(?im)^\s*Rotate\s*:\s*(-?\d+)", text)
    orientation_match = re.search(r"(?im)^\s*Orientation\s+in\s+degrees\s*:\s*(-?\d+)", text)
    confidence_match = re.search(
        r"(?im)^\s*(?:Orientation\s+confidence|Orientation\s+conf(?:idence)?)\s*:\s*([-+]?\d+(?:[.,]\d+)?)",
        text,
    )
    raw_angle = rotate_match.group(1) if rotate_match else orientation_match.group(1) if orientation_match else None
    if raw_angle is None:
        return None, None, "OSD sem Rotate/Orientation"
    angle = _integer(raw_angle) % 360
    if angle not in {0, 90, 180, 270}:
        return None, _number(confidence_match.group(1)) if confidence_match else None, "OSD não cardinal"
    confidence = _number(confidence_match.group(1), 0.0) if confidence_match else None
    # OSD confidence is a native Tesseract score, not a percentage.  Never
    # multiply a small score into a strong orientation signal.
    return angle, confidence, None


def _run_osd(
    image: Image.Image,
    *,
    work_dir: Path,
    page: int,
    tesseract: str,
    lang: str,
    runner: Callable[..., Any],
) -> tuple[int | None, float | None, str, str | None]:
    input_path = work_dir / "orientation_input.png"
    output_base = work_dir / "orientation.osd"
    image.save(input_path, format="PNG")
    # OSD is its own traineddata model.  Passing the OCR language here can
    # make orientation fail even when the osd model is installed.
    command = [tesseract, str(input_path), str(output_base), "-l", "osd", "--psm", "0", "osd"]
    try:
        completed = _call_runner(runner, command, timeout=PROCESS_TIMEOUT_SECONDS, label=f"orientação da página {page}")
    except Exception as exc:  # OSD is optional and must not block OCR.
        return None, None, "", "OSD indisponível; OCR original preservado"
    osd_parts = [_read_first_artifact(output_base, suffix) for suffix in (".osd", ".txt")]
    osd_text = "\n".join(part for part in osd_parts if part)
    if not osd_text:
        osd_text = _result_stdout(completed)
    angle, confidence, issue = _parse_osd(osd_text)
    return angle, confidence, osd_text, issue


def _quality_is_low(stats: Mapping[str, Any], text: str) -> bool:
    if not text.strip() or int(stats.get("word_count", 0) or 0) == 0:
        return True
    mean = stats.get("mean_confidence")
    return mean is None or _number(mean) < 75 or _number(stats.get("low_confidence_fraction"), 0.0) > 0.15


def _compact_character_count(text: Any) -> int:
    return len(re.sub(r"\s+", "", str(text or "")))


def _alternate_psm(psm: int) -> int:
    return 11 if int(psm) == 3 else 3


def _selective_retry_needed(candidate: Mapping[str, Any], native_count: int) -> bool:
    text = str(candidate.get("text", ""))
    stats = candidate.get("statistics", {})
    if _quality_is_low(stats if isinstance(stats, Mapping) else {}, text):
        return True
    return native_count > 200 and _compact_character_count(text) < native_count * 0.60


def _best_model_status(options: Mapping[str, Any], lang: str) -> tuple[bool, str | None, str | None]:
    """Return (available, absolute directory, safe diagnostic)."""
    raw_dir = options.get("_best_tessdata_dir")
    if not isinstance(raw_dir, str) or not raw_dir.strip() or not os.path.isabs(raw_dir):
        return False, None, "diretório tessdata_best ausente ou não absoluto"
    try:
        directory = Path(raw_dir).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return False, None, "diretório tessdata_best inválido"
    if not directory.is_dir():
        return False, None, "diretório tessdata_best indisponível"
    languages = [part.strip() for part in str(lang).split("+") if part.strip()]
    # `por` is mandatory for this application; an explicitly requested `eng`
    # model is checked as well.  Other script models are checked when present
    # in the language expression, without accepting a partial best directory.
    required = list(dict.fromkeys(["por", *languages]))
    missing = [name for name in required if not (directory / f"{name}.traineddata").is_file()]
    if missing:
        return False, None, "modelos best indisponíveis para o idioma solicitado"
    return True, str(directory), None


def _model_identity(options: Mapping[str, Any]) -> dict[str, Any]:
    value = options.get("_model_identity")
    if isinstance(value, dict):
        try:
            return json.loads(json.dumps(value, ensure_ascii=False))
        except (TypeError, ValueError):
            return {str(key): str(item) for key, item in value.items()}
    return {"pipeline": "selective-v1", "selection": "coverage-numeric-guard-v1"}


def _numeric_tokens(text: Any) -> list[str]:
    # Keep separators used in dates, process numbers and monetary references;
    # this is intentionally lexical and does not interpret their meaning.
    return re.findall(r"(?<!\w)\d[\d./:,-]*\d(?!\w)|(?<!\w)\d+(?!\w)", str(text or ""))


def _high_confidence_numeric_tokens(candidate: Mapping[str, Any]) -> list[str]:
    tokens: list[str] = []
    for word in candidate.get("words", []) or []:
        if not isinstance(word, Mapping) or _number(word.get("confidence", word.get("conf")), 0.0) < 85:
            continue
        tokens.extend(_numeric_tokens(word.get("text", "")))
    return tokens


def _candidate_score(value: Mapping[str, Any]) -> float:
    stats = value.get("statistics", {})
    if not isinstance(stats, Mapping):
        return 0.0
    weighted = _number(stats.get("weighted_characters"), 0.0)
    confidence = max(0.0, min(100.0, _number(stats.get("mean_confidence"), 0.0))) / 100.0
    low_fraction = max(0.0, min(1.0, _number(stats.get("low_confidence_fraction"), 1.0)))
    return weighted * confidence * (1.0 - low_fraction)


def _candidate_guard(candidate: Mapping[str, Any], reference: Mapping[str, Any]) -> str | None:
    """Reject only material character/numeric losses against the first pass."""
    reference_chars = _compact_character_count(reference.get("text", ""))
    candidate_chars = _compact_character_count(candidate.get("text", ""))
    if reference_chars > 0 and candidate_chars < reference_chars * 0.85:
        return "perda significativa de caracteres em relação à primeira passagem"
    reference_numbers = _high_confidence_numeric_tokens(reference)
    if reference_numbers:
        candidate_numbers = _numeric_tokens(candidate.get("text", ""))
        remaining = list(candidate_numbers)
        for token in reference_numbers:
            try:
                remaining.remove(token)
            except ValueError:
                return "desaparecimento de token numérico de alta confiança"
    return None


def _numeric_disagreement(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    first_numbers = _numeric_tokens(first.get("text", ""))
    second_numbers = _numeric_tokens(second.get("text", ""))
    return bool((first_numbers or second_numbers) and first_numbers != second_numbers)


def _candidate_is_plausible(candidate: Mapping[str, Any]) -> bool:
    stats = candidate.get("statistics", {})
    return bool(
        str(candidate.get("text", "")).strip()
        and _candidate_score(candidate) > 0
        and not _quality_is_low(stats if isinstance(stats, Mapping) else {}, str(candidate.get("text", "")))
    )


def _provenance_entry(
    candidate: Mapping[str, Any],
    *,
    selected: bool = False,
    error: str | None = None,
    rejected_reason: str | None = None,
) -> dict[str, Any]:
    stats = candidate.get("statistics", {})
    if not isinstance(stats, Mapping):
        stats = {}
    entry: dict[str, Any] = {
        "model": str(candidate.get("model", "tessdata_fast")),
        "psm": int(_number(candidate.get("psm"), 0)),
        "stats": dict(stats),
        "statistics": dict(stats),
        "source": str(candidate.get("source", "ocr")),
        "selected": bool(selected),
        "error": str(error) if error else None,
    }
    if rejected_reason:
        entry["rejected_reason"] = str(rejected_reason)
    return entry


def _max_attempts(options: Mapping[str, Any]) -> int:
    raw = options.get("max_attempts", options.get("max_tries", DEFAULT_MAX_ATTEMPTS))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_MAX_ATTEMPTS
    return max(1, min(MAX_ATTEMPTS_HARD_LIMIT, value))


def _candidate_is_better(candidate: Mapping[str, Any], baseline: Mapping[str, Any]) -> bool:
    if _candidate_guard(candidate, baseline):
        return False
    # Character volume alone rewards long gibberish (notably upside-down OCR).
    # Confidence and low-confidence coverage contribute to the candidate score.
    candidate_score = _candidate_score(candidate)
    baseline_score = _candidate_score(baseline)
    if candidate_score <= 0:
        return False
    if baseline_score <= 0:
        return True
    # Do not replace the original for a rounding-level/noise-level increase.
    required = baseline_score + max(1.0, baseline_score * 0.03)
    return candidate_score >= required


def _estimate_deskew(image: Image.Image) -> tuple[float | None, str | None]:
    """Estimate a small Pillow rotation using downsampled row projections."""
    if image.width < 32 or image.height < 24:
        return None, "deskew fallback: imagem pequena"
    gray = image.convert("L")
    scale = min(1.0, 1000.0 / max(gray.width, gray.height))
    if scale < 1.0:
        gray = gray.resize((max(16, int(gray.width * scale)), max(16, int(gray.height * scale))), Image.Resampling.BILINEAR)
    # A modest threshold handles scanned pages without a learned model.
    pixels = gray.load()
    ink = sum(1 for y in range(gray.height) for x in range(gray.width) if pixels[x, y] < 185)
    if ink < max(30, gray.width * gray.height // 1000):
        return None, "deskew fallback: projeção sem tinta suficiente"

    def score(sample: Image.Image) -> float:
        access = sample.load()
        rows: list[int] = []
        for y in range(sample.height):
            rows.append(sum(1 for x in range(sample.width) if access[x, y] < 185))
        average = sum(rows) / max(1, len(rows))
        # A horizontal text baseline creates concentrated horizontal runs.
        return sum((value - average) ** 2 for value in rows) / max(1.0, ink)

    zero_score = score(gray)
    best_angle = 0.0
    best_score = zero_score
    for angle in (-3.0, -2.5, -2.0, -1.5, -1.0, -0.5, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0):
        rotated = gray.rotate(angle, resample=Image.Resampling.BILINEAR, expand=False, fillcolor=255)
        value = score(rotated)
        if value > best_score:
            best_score = value
            best_angle = angle
    if abs(best_angle) < 0.25 or best_score <= zero_score * 1.015:
        return None, "deskew fallback: nenhum ângulo pequeno superou a projeção original"
    return round(best_angle, 2), None


# ---------------------------------------------------------------------------
# Pillow-only table detector
# ---------------------------------------------------------------------------


def _run_groups(values: Sequence[int]) -> list[list[int]]:
    groups: list[list[int]] = []
    for value in values:
        if not groups or value > groups[-1][-1] + 1:
            groups.append([int(value)])
        else:
            groups[-1].append(int(value))
    return groups


def _line_positions(image: Image.Image, *, horizontal: bool) -> list[int]:
    gray = image.convert("L")
    scale = min(1.0, 1200.0 / max(gray.width, gray.height))
    if scale < 1.0:
        gray = gray.resize((max(20, int(gray.width * scale)), max(20, int(gray.height * scale))), Image.Resampling.BILINEAR)
    # For black ink on a white page, MinFilter expands ink and MaxFilter then
    # closes small white gaps.  The reverse order erodes thin rules before the
    # projection and loses small tables after A4 downsampling.
    binary = gray.point(lambda value: 0 if value < 175 else 255, mode="L")
    try:
        binary = binary.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    except (ValueError, OSError):
        pass
    access = binary.load()
    length = gray.width if horizontal else gray.height
    count = gray.height if horizontal else gray.width
    # A page-spanning projection can contain a short table rule (for example
    # 160 px over an 842 px A4 edge).  Use 8% on long page axes and 10% on
    # smaller images, while longest-contiguity and grid intersections reject
    # ordinary text strokes.
    dark_fraction = 0.08 if length >= 700 else 0.10
    candidates: list[int] = []
    for coordinate in range(count):
        run = 0
        longest = 0
        dark_count = 0
        for offset in range(length):
            x, y = (offset, coordinate) if horizontal else (coordinate, offset)
            dark = access[x, y] < 128
            if dark:
                dark_count += 1
                run += 1
                longest = max(longest, run)
            else:
                run = 0
        # A grade is accepted if it has a long contiguous dark segment and
        # enough total ink; ordinary text strokes do not usually meet both.
        if longest >= max(18, int(length * 0.16)) and dark_count >= max(24, int(length * dark_fraction)):
            candidates.append(coordinate)
    groups = _run_groups(candidates)
    scale_back = 1.0 / scale
    return [int(round((group[0] + group[-1]) / 2 * scale_back)) for group in groups]


def _word_bbox(word: Mapping[str, Any]) -> dict[str, int]:
    if isinstance(word.get("bbox"), Mapping):
        return _bbox(
            word["bbox"].get("left", 0),
            word["bbox"].get("top", 0),
            word["bbox"].get("width", 0),
            word["bbox"].get("height", 0),
        )
    return _bbox(word.get("left"), word.get("top"), word.get("width"), word.get("height"))


def _table_markdown(cells: Sequence[Mapping[str, Any]], rows: int, cols: int) -> str:
    values: list[list[str]] = [["" for _ in range(cols)] for _ in range(rows)]
    for cell in cells:
        row = int(cell.get("row", 0))
        col = int(cell.get("col", 0))
        if 0 <= row < rows and 0 <= col < cols:
            values[row][col] = str(cell.get("text", "")).replace("|", "\\|").replace("\n", " ").strip()
    if not values:
        return ""
    header = "| " + " | ".join(values[0]) + " |"
    separator = "| " + " | ".join("---" for _ in range(cols)) + " |"
    body = ["| " + " | ".join(row) + " |" for row in values[1:]]
    return "\n".join([header, separator] + body)


def _grid_intersection_matrix(image: Image.Image, horizontal: Sequence[int], vertical: Sequence[int]) -> list[list[bool]]:
    """Return ink support at each candidate horizontal/vertical crossing."""
    gray = image.convert("L")
    access = gray.load()
    matrix: list[list[bool]] = []
    radius = 2
    for y in horizontal:
        row: list[bool] = []
        for x in vertical:
            dark = 0
            total = 0
            for yy in range(max(0, int(y) - radius), min(gray.height, int(y) + radius + 1)):
                for xx in range(max(0, int(x) - radius), min(gray.width, int(x) + radius + 1)):
                    total += 1
                    if access[xx, yy] < 220:
                        dark += 1
            row.append(dark >= max(1, math.ceil(total * 0.12)))
        matrix.append(row)
    return matrix


def _complex_table_record(
    table_box: Mapping[str, Any],
    rows: int,
    cols: int,
    *,
    ambiguities: Sequence[str],
    missing_borders: Mapping[str, Sequence[int]] | None = None,
) -> dict[str, Any]:
    """Build a bounded JSON/HTML observation without inventing cell merges."""
    missing = {
        "horizontal": [int(value) for value in (missing_borders or {}).get("horizontal", [])[:TABLE_MAX_MISSING_BORDERS]],
        "vertical": [int(value) for value in (missing_borders or {}).get("vertical", [])[:TABLE_MAX_MISSING_BORDERS]],
    }
    json_aux = {
        "bbox": dict(table_box),
        "rows": int(rows),
        "columns": int(cols),
        "cells": [],
        "spans": [],
        "ambiguities": list(ambiguities),
        "missing_borders": missing,
    }
    table_value = {"html": '<table data-complex="true"></table>', "json": json_aux}
    return {
        "template_version": TABLE_TEMPLATE_VERSION,
        "bbox": dict(table_box),
        "rows": int(rows),
        "columns": int(cols),
        "cells": [],
        "tokens": [],
        "spans": [],
        "complex": True,
        "ambiguities": list(ambiguities),
        "missing_borders": missing,
        "table": table_value,
        "aux": table_value,
    }


def _detect_tables(image: Image.Image, words: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    horizontal = _line_positions(image, horizontal=True)
    vertical = _line_positions(image, horizontal=False)
    if len(horizontal) < 2 or len(vertical) < 2:
        return []
    left, right = min(vertical), max(vertical)
    top, bottom = min(horizontal), max(horizontal)
    if right - left < 30 or bottom - top < 20:
        return []
    horizontal = [value for value in horizontal if top <= value <= bottom]
    vertical = [value for value in vertical if left <= value <= right]
    if len(horizontal) < 2 or len(vertical) < 2:
        return []
    all_horizontal = list(horizontal)
    all_vertical = list(vertical)
    intersections = _grid_intersection_matrix(image, all_horizontal, all_vertical)
    horizontal_support = [sum(row) for row in intersections]
    vertical_support = [sum(intersections[row][col] for row in range(len(all_horizontal))) for col in range(len(all_vertical))]
    # Require at least two real crossings per rule.  This keeps long text
    # baselines from becoming a table merely because a projection matched.
    horizontal = [value for value, support in zip(all_horizontal, horizontal_support) if support >= 2]
    vertical = [value for value, support in zip(all_vertical, vertical_support) if support >= 2]
    if len(horizontal) < 2 or len(vertical) < 2:
        return []
    ambiguities: list[str] = []
    dropped_horizontal = [value for value in all_horizontal if value not in horizontal]
    dropped_vertical = [value for value in all_vertical if value not in vertical]
    if dropped_horizontal or dropped_vertical:
        ambiguities.append("Algumas linhas projetadas não tiveram interseções suficientes; estrutura parcial não é afirmada.")
    intersections = _grid_intersection_matrix(image, horizontal, vertical)
    missing_borders = {
        "horizontal": [
            int(horizontal[row])
            for row in range(len(horizontal))
            if not all(intersections[row])
        ],
        "vertical": [
            int(vertical[col])
            for col in range(len(vertical))
            if not all(intersections[row][col] for row in range(len(horizontal)))
        ],
    }
    if missing_borders["horizontal"] or missing_borders["vertical"]:
        ambiguities.append("Interseções incompletas; bordas ausentes ou ilegíveis foram registradas sem inferir mesclagens.")
    left, right = min(vertical), max(vertical)
    top, bottom = min(horizontal), max(horizontal)
    rows, cols = len(horizontal) - 1, len(vertical) - 1
    table_box = _bbox(left, top, right - left, bottom - top)
    if rows > TABLE_MAX_ROWS or cols > TABLE_MAX_COLUMNS or rows * cols > TABLE_MAX_CELLS:
        ambiguities.append("Grade excede os limites seguros de linhas, colunas ou células; resultado marcado como complexo.")
        return [_complex_table_record(table_box, rows, cols, ambiguities=ambiguities, missing_borders=missing_borders)]

    # Assign each candidate token to only the geometrically intersecting cells;
    # this avoids the previous cells*words*rows*cols scan and still preserves a
    # crossing token in every cell it genuinely touches.
    candidate_words: list[tuple[int, Mapping[str, Any], dict[str, int]]] = []
    for word_index, word in enumerate(list(words or [])):
        word_box = _word_bbox(word)
        word_area = max(1, word_box["width"] * word_box["height"])
        if _intersection_area(table_box, word_box) / word_area >= 0.20:
            candidate_words.append((word_index, word, word_box))
    if len(candidate_words) > TABLE_MAX_TOKENS:
        ambiguities.append("Quantidade de tokens da grade excede o limite seguro; texto de células não foi expandido.")
        return [_complex_table_record(table_box, rows, cols, ambiguities=ambiguities, missing_borders=missing_borders)]

    cell_words: dict[tuple[int, int], list[tuple[int, Mapping[str, Any], dict[str, int]]]] = {
        (row, col): [] for row in range(rows) for col in range(cols)
    }
    word_cells: dict[int, set[tuple[int, int]]] = {}
    for word_index, word, word_box in candidate_words:
        word_right = _bbox_right(word_box)
        word_bottom = _bbox_bottom(word_box)
        col_start = max(0, min(cols - 1, bisect_right(vertical, word_box["left"]) - 1))
        col_end = max(col_start, min(cols - 1, bisect_left(vertical, word_right) - 1))
        row_start = max(0, min(rows - 1, bisect_right(horizontal, word_box["top"]) - 1))
        row_end = max(row_start, min(rows - 1, bisect_left(horizontal, word_bottom) - 1))
        for row in range(row_start, row_end + 1):
            for col in range(col_start, col_end + 1):
                cell_box = _bbox(
                    vertical[col],
                    horizontal[row],
                    vertical[col + 1] - vertical[col],
                    horizontal[row + 1] - horizontal[row],
                )
                if _intersection_area(cell_box, word_box) / max(1, word_box["width"] * word_box["height"]) >= 0.20:
                    cell_words[(row, col)].append((word_index, word, word_box))
                    word_cells.setdefault(word_index, set()).add((row, col))

    token_count = sum(len(items) for items in cell_words.values())
    if token_count > TABLE_MAX_TOKENS:
        ambiguities.append("Atribuição de tokens da grade excede o limite seguro; estrutura marcada como complexa.")
        return [_complex_table_record(table_box, rows, cols, ambiguities=ambiguities, missing_borders=missing_borders)]

    cells: list[dict[str, Any]] = []
    token_rows: list[dict[str, Any]] = []
    for row in range(rows):
        for col in range(cols):
            cell_box = _bbox(
                vertical[col],
                horizontal[row],
                vertical[col + 1] - vertical[col],
                horizontal[row + 1] - horizontal[row],
            )
            assigned_entries = cell_words[(row, col)]
            assigned = [entry[1] for entry in assigned_entries]
            cell_text = _line_text(assigned) if assigned else ""
            cell_tokens = [
                {
                    "text": str(word.get("text", "")),
                    "confidence": _round(_number(word.get("confidence", word.get("conf")), 0.0)),
                    "bbox": word_box,
                }
                for _word_index, word, word_box in assigned_entries
            ]
            token_rows.extend(cell_tokens)
            confidence_values = [token["confidence"] for token in cell_tokens]
            cells.append(
                {
                    "row": row,
                    "col": col,
                    "rowspan": 1,
                    "colspan": 1,
                    "bbox": cell_box,
                    "text": cell_text,
                    "confidence": _round(statistics.mean(confidence_values)) if confidence_values else None,
                    "tokens": cell_tokens,
                }
            )

    spans: list[dict[str, Any]] = []
    words_by_index = {word_index: (word, word_box) for word_index, word, word_box in candidate_words}
    for word_index, coordinates in word_cells.items():
        if len(coordinates) > 1:
            word, word_box = words_by_index[word_index]
            spans.append(
                {
                    "text": str(word.get("text", "")),
                    "bbox": word_box,
                    "reason": "word_crosses_cell_borders",
                    # Sort by numeric coordinates, never by dict ordering.
                    "cells": [
                        {"row": row, "col": col}
                        for row, col in sorted(coordinates, key=lambda item: (item[0], item[1]))
                    ],
                }
            )
    if spans:
        ambiguities.append("Um ou mais tokens cruzam bordas; nenhuma mesclagem rowspan/colspan foi alegada.")
    simple = not spans and not ambiguities
    record: dict[str, Any] = {
        "template_version": TABLE_TEMPLATE_VERSION,
        "bbox": table_box,
        "rows": rows,
        "columns": cols,
        "cells": cells,
        "tokens": token_rows,
        "spans": spans,
        "complex": not simple,
        "ambiguities": ambiguities,
        "missing_borders": missing_borders,
    }
    if simple:
        # `table` is intentionally the Markdown representation for simple
        # grids; linear OCR remains in the page's top-level text unchanged.
        markdown = _table_markdown(cells, rows, cols)
        record["table"] = markdown
        record["markdown"] = markdown
    else:
        json_aux = {
            "bbox": table_box,
            "rows": rows,
            "columns": cols,
            "cells": cells,
            "spans": spans,
            "ambiguities": ambiguities,
            "missing_borders": missing_borders,
        }
        html_rows: list[str] = []
        for row in range(rows):
            html_cells = []
            for cell in cells:
                if cell["row"] == row:
                    html_cells.append(f"<td>{html.escape(str(cell['text']))}</td>")
            html_rows.append("<tr>" + "".join(html_cells) + "</tr>")
        record["table"] = {"html": "<table>" + "".join(html_rows) + "</table>", "json": json_aux}
        record["aux"] = record["table"]
    return [record]


# ---------------------------------------------------------------------------
# Events and printed page labels
# ---------------------------------------------------------------------------


_DATE_RE = re.compile(r"(?<!\d)(\d{2}/\d{2}/\d{4})(?!\d)")
_EVENT_RE = re.compile(
    r"(?i)^\s*(Evento|Movimenta(?:ç|c)ão|Movimento|Sequência|Sequencia)\s*(?:n[ºo°]?\s*)?(?:[:#]\s*)?([0-9]+(?:[./-][0-9]+)*)?\s*(?:[-–—:]+\s*)?(.*)$"
)
_EVENT_CITATION_RE = re.compile(
    r"(?i)\b(Evento|Movimenta(?:ç|c)ão|Movimento|Sequência|Sequencia)\s*(?:n[ºo°]?\s*)?([0-9]+(?:[./-][0-9]+)*)?\b"
)
_HEADING_RE = re.compile(
    r"(?i)\b(DECIS(?:Ã|A)O|SENTEN(?:Ç|C)A|DESPACHO|AC(?:Ó|O)RD(?:Ã|A)O|PETI(?:Ç|C)ÃO|CERTID(?:Ã|A)O|INTIMA(?:Ç|C)ÃO|MANDADO|DISTRIBUI(?:Ç|C)ÃO|JUNTADA|AUDI(?:Ê|E)NCIA|CONTESTA(?:Ç|C)ÃO|RECURSO)\b"
)
_LABEL_RE = re.compile(r"(?i)\b(?:fls?\.?|folhas?|p[aá]g(?:ina|inas)?\.?)\s*[:.]?\s*\d+(?:\s*(?:de|/)\s*\d+)?")


def _iso_date(raw: str) -> str | None:
    try:
        if not re.fullmatch(r"\d{2}/\d{2}/\d{4}", raw):
            return None
        parsed = datetime.strptime(raw, "%d/%m/%Y")
        if parsed.year < 1000 or parsed.year > 9999:
            return None
        return parsed.strftime("%Y-%m-%d")
    except ValueError:
        return None


def _line_words(line: Mapping[str, Any], words: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    indexes = line.get("word_indices", [])
    result: list[Mapping[str, Any]] = []
    for index in indexes:
        try:
            result.append(words[int(index)])
        except (IndexError, TypeError, ValueError):
            continue
    return result


def _event_bbox(line: Mapping[str, Any]) -> dict[str, int]:
    return _bbox(
        line.get("bbox", {}).get("left", 0),
        line.get("bbox", {}).get("top", 0),
        line.get("bbox", {}).get("width", 0),
        line.get("bbox", {}).get("height", 0),
    )


def extract_events(text: str, *, page: int, lines: Sequence[Mapping[str, Any]] | None = None, words: Sequence[Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Extract conservative contextual event records; no semantic authentication."""
    if lines is None:
        lines = [{"text": line, "bbox": _bbox(0, index * 20, 0, 20), "word_indices": []} for index, line in enumerate(text.splitlines())]
    words = words or []
    events: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str | None]] = set()
    for line in lines:
        literal = str(line.get("text", "")).strip()
        if not literal:
            continue
        match = _EVENT_RE.match(literal)
        if match:
            label = match.group(1)
            physical_id = match.group(2).strip() if match.group(2) else None
            rest = (match.group(3) or "").strip()
            date_match = _DATE_RE.search(rest)
            raw_date = date_match.group(1) if date_match else None
            date = _iso_date(raw_date) if raw_date else None
            description = rest
            if date_match:
                description = (rest[: date_match.start()] + " " + rest[date_match.end() :]).strip(" -–—:;")
            # Only an explicit line header with an id and non-empty context is
            # an identified event.  Bare headers and incomplete lines remain a
            # suggestion rather than a factual assertion.
            identified = bool(physical_id and description)
            status = "identificado_no_documento" if identified else "sugerido"
            key = (status, literal, physical_id if identified else None)
            if key in seen:
                continue
            seen.add(key)
            record = {
                "status": status,
                "page": int(page),
                "evidence": literal,
                "literal": literal,
                "id": physical_id if identified else None,
                "date": date if identified else None,
                "date_raw": raw_date if identified else None,
                "description": description or literal,
                "template_version": EVENT_TEMPLATE_VERSION,
                "bbox": _event_bbox(line),
                "label": label,
            }
            events.append(record)
            continue
        citation = _EVENT_CITATION_RE.search(literal)
        if citation:
            key = ("sugerido", literal, None)
            if key in seen:
                continue
            seen.add(key)
            events.append(
                {
                    "status": "sugerido",
                    "page": int(page),
                    "evidence": literal,
                    "literal": literal,
                    "id": None,
                    "date": None,
                    "date_raw": None,
                    "description": literal,
                    "template_version": EVENT_TEMPLATE_VERSION,
                    "bbox": _event_bbox(line),
                    "label": citation.group(1),
                }
            )
            continue
        heading = _HEADING_RE.search(literal)
        uppercase = sum(1 for char in literal if char.isalpha() and char.isupper())
        letters = sum(1 for char in literal if char.isalpha())
        if heading and (letters == 0 or uppercase / letters >= 0.65):
            key = ("sugerido", literal, None)
            if key in seen:
                continue
            seen.add(key)
            events.append(
                {
                    "status": "sugerido",
                    "page": int(page),
                    "evidence": literal,
                    "literal": literal,
                    "id": None,
                    "date": None,
                    "date_raw": None,
                    "description": literal,
                    "template_version": EVENT_TEMPLATE_VERSION,
                    "bbox": _event_bbox(line),
                    "label": heading.group(1),
                }
            )
    return events


def extract_printed_labels(
    *,
    lines: Sequence[Mapping[str, Any]],
    words: Sequence[Mapping[str, Any]],
    dimensions: Mapping[str, Any],
) -> list[dict[str, Any]]:
    width = _number(dimensions.get("width"), 0)
    height = _number(dimensions.get("height"), 0)
    labels: list[dict[str, Any]] = []
    for line in lines:
        literal = str(line.get("text", ""))
        for match in _LABEL_RE.finditer(literal):
            line_box = _event_bbox(line)
            center = line_box["top"] + line_box["height"] / 2
            zone = "header" if height and center <= height * 0.18 else "footer" if height and center >= height * 0.78 else "body"
            candidate_words = _line_words(line, words)
            labels.append(
                {
                    "raw": match.group(0).strip(),
                    "bbox": _union_boxes([_word_bbox(word) for word in candidate_words]) if candidate_words else line_box,
                    "zone": zone,
                    "page_dimensions": {"width": int(width), "height": int(height)},
                }
            )
    return labels


# ---------------------------------------------------------------------------
# Public page contract
# ---------------------------------------------------------------------------


def _persist_attempt_artifacts(
    output_dir: Path,
    *,
    page: int,
    candidate: Mapping[str, Any],
    suffix: str,
) -> None:
    """Persist a raw OCR attempt using stable names, never temp paths."""
    stem = f"quality_page_{int(page):04d}_{suffix}"
    try:
        (output_dir / f"{stem}.tsv").write_text(str(candidate.get("tsv", "")), encoding="utf-8")
        (output_dir / f"{stem}.txt").write_text(str(candidate.get("txt", candidate.get("text", ""))), encoding="utf-8")
        metadata = _provenance_entry(candidate)
        metadata["page"] = int(page)
        metadata["transformations"] = candidate.get("transformations", [])
        metadata["dimensions"] = candidate.get("dimensions", {})
        (output_dir / f"{stem}.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, UnicodeError, TypeError, ValueError) as exc:
        raise QualityError("Não foi possível salvar os artefatos OCR da primeira passagem.") from exc


def _persist_chosen(
    output_dir: Path,
    *,
    page: int,
    chosen: Mapping[str, Any],
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"quality_page_{int(page):04d}"
    try:
        (output_dir / f"{stem}.tsv").write_text(str(chosen.get("tsv", "")), encoding="utf-8")
        (output_dir / f"{stem}.txt").write_text(str(chosen.get("txt", chosen.get("text", ""))), encoding="utf-8")
        metadata = {
            "page": int(page),
            "chosen_psm": int(chosen.get("psm", 0)),
            "attempts": int(chosen.get("attempts", 1)),
            "transformations": chosen.get("transformations", []),
            "dimensions": chosen.get("dimensions", {}),
            "statistics": chosen.get("statistics", {}),
            "words": chosen.get("words", []),
            "lines": chosen.get("lines", []),
            "blocks": chosen.get("blocks", []),
            "model": chosen.get("model", "tessdata_fast"),
            "source": chosen.get("source", "ocr"),
            "second_pass": chosen.get("second_pass", {}),
            "candidates": chosen.get("candidates", []),
            "model_identity": chosen.get("model_identity", {}),
        }
        (output_dir / f"{stem}.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, UnicodeError, TypeError) as exc:
        raise QualityError("Não foi possível salvar o TSV/metadata OCR escolhido.") from exc


def recognize_page(
    image: Any,
    *,
    page: int,
    tesseract: str,
    lang: str,
    psm: int,
    output_dir: str | os.PathLike[str] | Path,
    options: dict[str, Any],
) -> dict[str, Any]:
    """Recognize one page with a bounded, opt-in second-pass OCR.

    The first call is always the unmodified image with the ambient fast model.
    Optional OSD does not consume the four-OCR budget; every other OCR attempt,
    including table-crop OCR, does.  Text from candidates is never concatenated.
    """
    if not isinstance(options, dict):
        raise QualityError("options deve ser um dicionário.")
    if not isinstance(tesseract, (str, os.PathLike)) or not os.path.isabs(os.fspath(tesseract)):
        raise QualityError("Tesseract deve ser informado como executável absoluto.")
    tesseract = os.fspath(tesseract)
    if int(page) < 1:
        raise QualityError("page deve ser maior que zero.")
    if not str(lang).strip():
        raise QualityError("lang não pode ser vazio.")
    try:
        psm_value = int(psm)
    except (TypeError, ValueError) as exc:
        raise QualityError("psm inválido.") from exc

    original = _as_image(image)
    output_path = Path(output_dir).expanduser().resolve()
    output_path.mkdir(parents=True, exist_ok=True)
    runner = options.get("_run_checked") or _default_run_checked
    max_attempts = _max_attempts(options)
    selective_enabled = bool(options.get("selective_retry", False))
    native_count = max(0, _integer(options.get("_native_character_count"), 0))
    identity = _model_identity(options)
    best_available, best_dir, best_issue = _best_model_status(options, lang)
    limitations: list[str] = [
        "Confiança TSV é indicador de reconhecimento, não prova de exatidão textual.",
        "Texto linear OCR é preservado; tabelas, eventos e rótulos são heurísticas locais.",
    ]
    review_extra: list[str] = []
    second_pass: dict[str, Any] = {
        "enabled": selective_enabled,
        "triggered": False,
        "attempted": False,
        "selected": False,
        "reason": "Segunda passagem não acionada.",
        "model_available": bool(best_available),
    }

    with tempfile.TemporaryDirectory(prefix=".quality-", dir=str(output_path)) as temporary:
        work_dir = Path(temporary)
        ocr_count = 0
        all_candidates: list[dict[str, Any]] = []
        linear_candidates: list[dict[str, Any]] = []

        # Deliberately direct: a failed first pass is a page-level OCR failure,
        # while later candidates are informative fallbacks that keep the base.
        baseline = _ocr_candidate(
            original,
            work_dir=work_dir,
            name="attempt_01_original",
            page=int(page),
            tesseract=tesseract,
            lang=lang,
            psm=psm_value,
            runner=runner,
            transformations=[],
            model="tessdata_fast",
            source="original",
        )
        ocr_count = 1
        baseline["attempts"] = 1
        all_candidates.append(baseline)
        linear_candidates.append(baseline)
        # This is written before any optional work so the original pass remains
        # available even when a later candidate or structural pass fails.
        _persist_attempt_artifacts(output_path, page=int(page), candidate=baseline, suffix="first")
        if int(baseline.get("statistics", {}).get("word_count", 0) or 0) == 0 and str(baseline.get("txt", "")).strip():
            review_extra.append("TSV OCR ausente; texto TXT preservado sem geometria ou confiança por palavra.")
            limitations.append("Fallback TXT sem TSV foi preservado, mas não fornece geometria/confiança por palavra.")

        retry_needed = selective_enabled and _selective_retry_needed(baseline, native_count)
        second_pass["triggered"] = bool(retry_needed)
        if retry_needed:
            second_pass["reason"] = "Segunda passagem acionada por problema textual no OCR original."
        elif selective_enabled:
            second_pass["reason"] = "Segunda passagem não acionada: resultado original sem problema textual."

        geometry_image = original.copy()
        geometry_transforms: list[dict[str, Any]] = []

        def add_candidate(
            candidate_image: Image.Image,
            *,
            name: str,
            source: str,
            candidate_psm: int,
            model: str = "tessdata_fast",
            tessdata_dir: str | None = None,
            oem: int | None = None,
            transformations: list[dict[str, Any]] | None = None,
            linear: bool = True,
        ) -> dict[str, Any] | None:
            nonlocal ocr_count
            if ocr_count >= max_attempts:
                return None
            ocr_count += 1
            try:
                candidate = _ocr_candidate(
                    candidate_image,
                    work_dir=work_dir,
                    name=name,
                    page=int(page),
                    tesseract=tesseract,
                    lang=lang,
                    psm=candidate_psm,
                    runner=runner,
                    transformations=list(transformations or []),
                    model=model,
                    tessdata_dir=tessdata_dir,
                    oem=oem,
                    source=source,
                )
            except Exception:
                candidate = {
                    "text": "",
                    "statistics": _empty_statistics(),
                    "words": [],
                    "lines": [],
                    "blocks": [],
                    "psm": int(candidate_psm),
                    "transformations": list(transformations or []),
                    "dimensions": {"width": candidate_image.width, "height": candidate_image.height},
                    "tsv": "",
                    "txt": "",
                    "source": source,
                    "model": model,
                    "error": "OCR da segunda passagem falhou; OCR original preservado.",
                    "image": candidate_image,
                }
            all_candidates.append(candidate)
            if linear:
                linear_candidates.append(candidate)
            return candidate

        orientation_enabled = bool(options.get("orientation", False))
        if orientation_enabled:
            angle, osd_confidence, osd_text, osd_issue = _run_osd(
                original,
                work_dir=work_dir,
                page=int(page),
                tesseract=tesseract,
                lang=lang,
                runner=runner,
            )
            if osd_issue:
                review_extra.append(osd_issue)
                limitations.append("Orientação automática pode ser ignorada quando OSD não tem confiança/cardinalidade suficientes.")
            else:
                # When retrying, leave room for both best candidates before
                # spending the budget on a geometric candidate.
                room_for_orientation = not retry_needed or ocr_count + 1 + 2 <= max_attempts
                if angle is not None and angle != 0 and _number(osd_confidence, 0.0) >= 2.0 and room_for_orientation:
                    if _number(osd_confidence, 0.0) < 10.0:
                        review_extra.append("Candidato de rotação com sinal OSD moderado; conferir a orientação na imagem.")
                    geometry_image = _rotate_clockwise(original, angle)
                    rotation = {
                        "type": "rotation",
                        "angle": int(angle),
                        "clockwise": True,
                        "source": "tesseract_osd",
                        "confidence": _round(_number(osd_confidence)),
                        "confidence_kind": "native_osd_score_not_percentage",
                        "from_dimensions": {"width": original.width, "height": original.height},
                        "dimensions": {"width": geometry_image.width, "height": geometry_image.height},
                    }
                    geometry_transforms = [rotation]
                    add_candidate(
                        geometry_image,
                        name=f"attempt_{ocr_count + 1:02d}_rotation",
                        source="osd_rotation",
                        candidate_psm=psm_value,
                        transformations=geometry_transforms,
                    )
                elif angle is not None and angle != 0:
                    review_extra.append("Rotação OSD ignorada por confiança baixa ou limite de tentativas.")
                elif angle == 0 and osd_confidence is not None and osd_confidence < 10.0:
                    review_extra.append("Orientação OSD cardinal zero mantida, mas com confiança baixa.")

        if retry_needed:
            best_failure = not best_available
            best_attempts = 0
            if best_available and best_dir:
                for candidate_psm, source in ((psm_value, "best_same_psm"), (_alternate_psm(psm_value), "best_alternate_psm")):
                    if ocr_count >= max_attempts:
                        break
                    candidate = add_candidate(
                        original,
                        name=f"attempt_{ocr_count + 1:02d}_{source}",
                        source=source,
                        candidate_psm=candidate_psm,
                        model="tessdata_best",
                        tessdata_dir=best_dir,
                        oem=1,
                        transformations=[],
                    )
                    best_attempts += 1
                    if candidate is None or candidate.get("error") or _quality_is_low(candidate.get("statistics", {}), candidate.get("text", "")):
                        best_failure = True
            if (not best_available or best_failure) and ocr_count < max_attempts and _alternate_psm(psm_value) != psm_value:
                add_candidate(
                    original,
                    name=f"attempt_{ocr_count + 1:02d}_fast_alternate_psm",
                    source="fast_alternate_psm",
                    candidate_psm=_alternate_psm(psm_value),
                    model="tessdata_fast",
                    transformations=[],
                )
            second_pass["attempted"] = bool(best_attempts or (len(all_candidates) > 1 and any(c.get("source") == "fast_alternate_psm" for c in all_candidates)))
            if not best_available:
                reason = best_issue or "modelos best indisponíveis"
                review_extra.append(f"Segunda passagem não utilizou tessdata_best: {reason}; fallback fast preservado.")
                second_pass["reason"] = f"Segunda passagem tentou fallback fast: {reason}."
            elif best_failure:
                review_extra.append("Segunda passagem tessdata_best falhou ou produziu resultado textual insuficiente; OCR original preservado.")
                second_pass["reason"] = "Segunda passagem tessdata_best falhou ou foi insuficiente; fallback fast considerado."

        # Legacy geometry/enhancement remain available, but only after the
        # selective candidates have had their reserved budget.
        deskew_enabled = bool(options.get("deskew", False))
        if deskew_enabled and ocr_count < max_attempts:
            deskew_angle, deskew_issue = _estimate_deskew(geometry_image)
            if deskew_issue:
                limitations.append(deskew_issue)
                limitations.append("Deskew limita-se a pequenos ângulos por projeções; fallback mantém a imagem original.")
            elif deskew_angle is not None:
                deskewed = _rotate_pillow(geometry_image, deskew_angle, expand=True)
                deskew_transform = {
                    "type": "deskew",
                    "angle": float(deskew_angle),
                    "clockwise": False,
                    "source": "projection_score",
                    "from_dimensions": {"width": geometry_image.width, "height": geometry_image.height},
                    "dimensions": {"width": deskewed.width, "height": deskewed.height},
                }
                geometry_image = deskewed
                geometry_transforms = geometry_transforms + [deskew_transform]
                add_candidate(
                    geometry_image,
                    name=f"attempt_{ocr_count + 1:02d}_deskew",
                    source="deskew",
                    candidate_psm=psm_value,
                    transformations=geometry_transforms,
                )

        enhance_enabled = bool(options.get("enhance", False))
        if enhance_enabled and _quality_is_low(baseline["statistics"], baseline["text"]) and ocr_count < max_attempts:
            enhanced = geometry_image.convert("L")
            enhanced = ImageOps.autocontrast(enhanced)
            enhanced = enhanced.filter(ImageFilter.MedianFilter(size=3))
            enhanced = enhanced.point(lambda value: 255 if value >= 180 else 0, mode="L").convert("RGB")
            enhancement_transform = {
                "type": "enhancement",
                "method": "grayscale_autocontrast_median_binarization",
                "source": "low_quality_baseline",
            }
            add_candidate(
                enhanced,
                name=f"attempt_{ocr_count + 1:02d}_enhanced",
                source="enhanced",
                candidate_psm=psm_value,
                transformations=geometry_transforms + [enhancement_transform],
            )
            limitations.append("Melhoria de imagem foi candidata separada; palavras não são combinadas entre OCRs.")

        # Select only among successful linear candidates.  Guards always use
        # the original reference, even when an intermediate candidate wins.
        chosen = baseline
        rejected: dict[int, str] = {}
        for candidate in linear_candidates[1:]:
            if candidate.get("error"):
                continue
            guard = _candidate_guard(candidate, baseline)
            if guard:
                rejected[id(candidate)] = guard
                continue
            if _candidate_score(candidate) > 0 and (_candidate_score(chosen) <= 0 or _candidate_score(candidate) >= _candidate_score(chosen) + max(1.0, _candidate_score(chosen) * 0.03)):
                chosen = candidate

        plausible = [candidate for candidate in linear_candidates if not candidate.get("error") and _candidate_is_plausible(candidate)]
        if any(_numeric_disagreement(first, second) for index, first in enumerate(plausible) for second in plausible[index + 1:]):
            review_extra.append("Divergência numérica entre passagens; conferir números, datas e valores na imagem.")
        for candidate in linear_candidates[1:]:
            if id(candidate) in rejected:
                review_extra.append(f"Segunda passagem não selecionada: {rejected[id(candidate)]}; OCR original preservado.")

        provenance = [
            _provenance_entry(
                candidate,
                selected=candidate is chosen,
                error=candidate.get("error"),
                rejected_reason=rejected.get(id(candidate)),
            )
            for candidate in all_candidates
        ]
        second_pass["selected"] = bool(retry_needed and chosen.get("source") in {"best_same_psm", "best_alternate_psm", "fast_alternate_psm"})
        if retry_needed and second_pass["attempted"] and chosen is baseline and not (best_issue or any(c.get("error") for c in all_candidates[1:])):
            second_pass["reason"] = "Segunda passagem comparada; OCR original mantido pela seleção conservadora."

        dimensions = {"width": int(chosen["image"].width), "height": int(chosen["image"].height)}
        chosen_transformations = [dict(item) for item in chosen.get("transformations", [])]
        tables: list[dict[str, Any]] = []
        structure_enabled = bool(options.get("structure", False))
        if structure_enabled:
            tables = _detect_tables(chosen["image"], chosen["words"])
            has_cells_text = any(str(cell.get("text", "")).strip() for table in tables for cell in table.get("cells", []))
            if tables and not has_cells_text and ocr_count < max_attempts:
                crop_image = None
                try:
                    box = tables[0]["bbox"]
                    x = max(0, int(box["left"]) - 12)
                    y = max(0, int(box["top"]) - 12)
                    right = min(chosen["image"].width, int(box["left"] + box["width"]) + 12)
                    bottom = min(chosen["image"].height, int(box["top"] + box["height"]) + 12)
                    crop_image = chosen["image"].crop((x, y, right, bottom))
                    rules_removed = not tables[0].get("complex", True)
                    if rules_removed:
                        vertical_rules = set()
                        horizontal_rules = set()
                        for cell in tables[0].get("cells", []):
                            bounds = cell["bbox"]
                            vertical_rules.update((int(bounds["left"]) - x, int(bounds["left"] + bounds["width"]) - x))
                            horizontal_rules.update((int(bounds["top"]) - y, int(bounds["top"] + bounds["height"]) - y))
                        for coordinate in vertical_rules:
                            crop_image.paste("white", (max(0, coordinate - 5), 0, min(crop_image.width, coordinate + 6), crop_image.height))
                        for coordinate in horizontal_rules:
                            crop_image.paste("white", (0, max(0, coordinate - 5), crop_image.width, min(crop_image.height, coordinate + 6)))
                    auxiliary = add_candidate(
                        crop_image,
                        name=f"attempt_{ocr_count + 1:02d}_table_crop",
                        source="table_crop",
                        candidate_psm=6,
                        transformations=[],
                        linear=False,
                    )
                    if auxiliary is not None:
                        mapped = []
                        for original_word in auxiliary["words"]:
                            word = dict(original_word)
                            word["left"] = int(word.get("left", 0)) + x
                            word["top"] = int(word.get("top", 0)) + y
                            if isinstance(word.get("bbox"), Mapping):
                                word["bbox"] = dict(word["bbox"])
                                word["bbox"]["left"] = int(word["bbox"].get("left", 0)) + x
                                word["bbox"]["top"] = int(word["bbox"].get("top", 0)) + y
                            mapped.append(word)
                        candidate_tables = _detect_tables(chosen["image"], mapped)
                        if any(str(cell.get("text", "")).strip() for table in candidate_tables for cell in table.get("cells", [])):
                            tables = candidate_tables
                            for table in tables:
                                table["source"] = {"kind": "table_crop_ocr", "psm": 6, "language": lang,
                                    "crop_bbox": {"left": x, "top": y, "width": right - x, "height": bottom - y},
                                    "grid_rule_masking_applied": rules_removed,
                                    "canonical_linear_text_replaced": False}
                            (output_path / f"quality_table_{int(page):04d}.tsv").write_text(auxiliary["tsv"], encoding="utf-8")
                            review_extra.append("Tabela obtida por OCR auxiliar de recorte; conferir associação das células.")
                except Exception:
                    limitations.append("OCR auxiliar da tabela falhou; OCR linear preservado.")
                finally:
                    if crop_image is not None:
                        crop_image.close()
            if tables and not any(str(cell.get("text", "")).strip() for table in tables for cell in table.get("cells", [])):
                review_extra.append("Grade detectada sem texto reconhecido nas células; conferir tabela na imagem.")
            if any(table.get("complex") for table in tables):
                review_extra.append("Estrutura de tabela complexa ou ambígua; conferir coordenadas e texto linear.")
            limitations.append("Detecção de grades usa projeções/morfologia Pillow e pode falhar em tabelas sem linhas.")

        # Structural OCR is an attempt too, even though its text never enters
        # the canonical linear selection.  Rebuild the serializable list after
        # that optional pass so every invocation has provenance.
        provenance = [
            _provenance_entry(
                candidate,
                selected=candidate is chosen,
                error=candidate.get("error"),
                rejected_reason=rejected.get(id(candidate)),
            )
            for candidate in all_candidates
        ]

        events: list[dict[str, Any]] = []
        if bool(options.get("events", False)):
            events = extract_events(chosen["text"], page=int(page), lines=chosen["lines"], words=chosen["words"])
            limitations.append("Eventos identificados/sugeridos são contextuais e nunca autenticam atos ou datas.")
        printed_labels = extract_printed_labels(lines=chosen["lines"], words=chosen["words"], dimensions=dimensions)
        chosen["attempts"] = ocr_count
        chosen["candidates"] = provenance
        chosen["second_pass"] = second_pass
        chosen["model_identity"] = identity
        chosen_for_save = dict(chosen)
        chosen_for_save["attempts"] = ocr_count
        chosen_for_save["dimensions"] = dimensions
        _persist_chosen(output_path, page=int(page), chosen=chosen_for_save)

    return {
        "text": str(chosen["text"]).rstrip("\n"),
        "statistics": chosen["statistics"],
        "words": chosen["words"],
        "lines": chosen["lines"],
        "blocks": chosen["blocks"],
        "chosen_psm": int(chosen["psm"]),
        "chosen_model": str(chosen.get("model", "tessdata_fast")),
        "second_pass": second_pass,
        "candidates": provenance,
        "model_identity": identity,
        "attempts": ocr_count,
        "transformations": chosen_transformations,
        "dimensions": dimensions,
        "tables": tables,
        "events": events,
        "printed_labels": printed_labels,
        "review_reasons_extra": review_extra,
        "limitations": limitations,
    }


__all__ = [
    "QualityError",
    "extract_events",
    "extract_printed_labels",
    "parse_tsv",
    "recognize_page",
    "transform_for_preview",
]
