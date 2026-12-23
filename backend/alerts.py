"""Alertas locais: separar risco textual, estrutura e diagnóstico preventivo."""
from __future__ import annotations

from typing import Any, Iterable
import re

CATEGORIES = ("text", "structure", "information")
LABELS = {"text": "Texto", "structure": "Estrutura", "information": "Informação"}


def make_alert(category: str, code: str, message: str) -> dict[str, Any]:
    if category not in CATEGORIES:
        raise ValueError("Categoria de alerta inválida.")
    return {"category": category, "code": code, "message": message, "requires_review": category != "information"}


def classify_extra(message: str) -> dict[str, Any]:
    """Somente diagnósticos conhecidos são informativos; desconhecidos são textuais."""
    lower = message.casefold()
    if lower.startswith(("tabela", "grade detectada", "estrutura de tabela")):
        return make_alert("structure", "table_layout", message)
    if lower.startswith(("osd ", "candidato de rotação", "rotação osd", "orientação osd", "segunda passagem")):
        return make_alert("information", "ocr_diagnostic", message)
    return make_alert("text", "recognition_evidence", message)


def build_alerts(text: str, stats: dict[str, Any], native_count: int = 0, extra: Iterable[Any] = ()) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    if not text.strip():
        alerts.append(make_alert("text", "empty_ocr", "Nenhum texto reconhecido; verificar se a página é realmente vazia."))
    else:
        mean = stats.get("mean_confidence")
        fraction = float(stats.get("low_confidence_fraction") or 0.0)
        if mean is None or float(mean) < 75 or fraction > 0.15:
            alerts.append(make_alert("text", "low_confidence", "Confiança estimada do OCR reduzida; conferir palavras, nomes, datas e valores na imagem."))
    if native_count > 200 and len(re.sub(r"\s+", "", text)) < native_count * 0.60:
        alerts.append(make_alert("text", "possible_omission", "O OCR reconheceu menos texto que a camada original do PDF; conferir possíveis omissões."))
    seen = {alert["message"] for alert in alerts}
    for value in extra or ():
        message = str(value).strip()
        if message and message not in seen:
            alerts.append(classify_extra(message))
            seen.add(message)
    return alerts


def review_messages(alerts: Iterable[dict[str, Any]]) -> list[str]:
    return [str(alert["message"]) for alert in alerts if alert.get("requires_review")]


def alert_flags(alerts: Iterable[dict[str, Any]]) -> dict[str, bool]:
    categories = {alert.get("category") for alert in alerts}
    return {f"{category}_alert": category in categories for category in CATEGORIES}
