import io, json
from unittest import mock
import core, gigachat_client as g
from docx import Document

def test_cer():
    assert core.cer("abcd", "abcd") == 0
    assert core.cer("abcd", "abxd") == 0.25
    assert core.changed_percent("", "x") == 0.0

def test_validation():
    ok = {"type":"closed","question":"q","options":["a","b","c","d"],"correct":1}
    assert core.is_valid(ok)
    assert not core.is_valid({**ok, "options":["a","b","c"]})
    assert not core.is_valid({**ok, "correct":4})
    assert not core.is_valid({**ok, "correct":True})
    assert not core.is_valid({**ok, "question":" "})
    assert core.is_valid({"type":"open","question":"q","answer":"a"})
    assert not core.is_valid({"type":"open","question":"q","answer":""})

def test_parse_and_pick():
    raw = '```json\n[{"type":"open","question":"q","answer":"a"},{"type":"closed","question":"x","options":["1","2","3"],"correct":0}]\n```'
    items = core.parse_questions(raw)
    assert len(core.pick_valid(items, "both", 5)) == 1
    assert core.pick_valid(items, "closed", 5) == []
    assert core.parse_questions("мусор") == []

def test_docx():
    qs = [{"type":"closed","question":"q","options":["a","b","c","d"],"correct":2},
          {"type":"open","question":"w","answer":"ans"}]
    d = Document(io.BytesIO(core.build_docx(qs, "ticket")))
    t = "\n".join(p.text for p in d.paragraphs)
    assert "C) c" in t and "ans" in t and "Экзаменационный билет" in t

def test_retry_and_fail():
    gc = g.GigaChat("k"); gc._token, gc._exp = "t", 10**15
    calls = []
    class R:
        def __init__(s, c): s.status_code, s.text = c, ""
    with mock.patch("time.sleep") as sl, mock.patch.object(gc, "_request", side_effect=lambda *a, **k: (calls.append(1), R(503))[1]):
        try: gc.chat([{"role":"user","content":"x"}]); assert False
        except g.ServiceUnavailable as e: assert "503" in str(e)
    assert len(calls) == 3 and sl.call_count == 2 and gc.failures == 1

def test_retry_recovers_and_apierror():
    gc = g.GigaChat("k")
    class R:
        def __init__(s, c, j=None): s.status_code, s.text, s._j = c, "bad", j
        def json(s): return s._j
    seq = [R(500), R(200, {"choices":[{"message":{"content":"ok"}}]})]
    with mock.patch("time.sleep"), mock.patch.object(gc, "_request", side_effect=lambda *a, **k: seq.pop(0)):
        assert gc.chat([]) == "ok"
    with mock.patch.object(gc, "_request", return_value=R(400)):
        try: gc.chat([]); assert False
        except g.ApiError: pass
