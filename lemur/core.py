"""Чистая логика без UI: валидация, разбор ответов модели, метрики, DOCX."""
import io
import json
import re
from docx import Document
from docx.shared import Pt

LETTERS = "ABCD"


def levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(reference: str, hypothesis: str) -> float:
    """Доля ошибочных символов: расстояние Левенштейна / длина эталона."""
    return levenshtein(reference, hypothesis) / max(1, len(reference))


def changed_percent(original: str, edited: str) -> float:
    if not original:
        return 0.0
    return round(cer(original, edited) * 100, 1)


def is_valid(q) -> bool:
    """Структурная валидация (таблица 9 ТЗ)."""
    if not isinstance(q, dict) or not str(q.get("question", "")).strip():
        return False
    if q.get("type") == "closed":
        o = q.get("options")
        c = q.get("correct")
        return (isinstance(o, list) and len(o) == 4
                and all(isinstance(x, str) and x.strip() for x in o)
                and isinstance(c, int) and not isinstance(c, bool) and 0 <= c < 4)
    if q.get("type") == "open":
        return bool(str(q.get("answer", "")).strip())
    return False


def normalize(q) -> dict:
    if q["type"] == "closed":
        return {"type": "closed", "question": q["question"].strip(),
                "options": [x.strip() for x in q["options"]], "correct": q["correct"]}
    return {"type": "open", "question": q["question"].strip(), "answer": q["answer"].strip()}


def parse_questions(raw: str) -> list:
    """Достаёт JSON-массив из ответа модели (допускает ```json и лишний текст)."""
    raw = re.sub(r"```(?:json)?", "", raw or "")
    start, end = raw.find("["), raw.rfind("]")
    if start == -1 or end <= start:
        return []
    try:
        data = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def pick_valid(items, qtype: str, limit: int) -> list:
    out = []
    for q in items:
        if len(out) >= limit:
            break
        if qtype != "both" and isinstance(q, dict) and q.get("type") != qtype:
            continue
        if is_valid(q):
            out.append(normalize(q))
    return out


def fallback_merge(variants: list) -> str:
    """Если склейка моделью недоступна: берём самый полный вариант."""
    variants = [v for v in variants if v and v.strip()]
    return max(variants, key=len) if variants else ""


def build_docx(questions: list, kind: str) -> bytes:
    doc = Document()
    doc.styles["Normal"].font.name = "Times New Roman"
    doc.styles["Normal"].font.size = Pt(12)
    doc.add_heading("Тест по конспекту" if kind == "test" else "Экзаменационный билет", 1)
    for i, q in enumerate(questions, 1):
        p = doc.add_paragraph()
        p.add_run(f"{i}. {q['question']}").bold = True
        if q["type"] == "closed":
            for j, o in enumerate(q["options"]):
                doc.add_paragraph(f"{LETTERS[j]}) {o}").paragraph_format.left_indent = Pt(24)
        else:
            doc.add_paragraph("Ответ: " + "_" * 50).paragraph_format.left_indent = Pt(24)
    doc.add_page_break()
    doc.add_heading("Ключ для проверки", 2)
    for i, q in enumerate(questions, 1):
        ans = f"{LETTERS[q['correct']]}) {q['options'][q['correct']]}" if q["type"] == "closed" else q["answer"]
        doc.add_paragraph(f"{i}. {ans}")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
