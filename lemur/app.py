"""СФТиЭБпРМ: Streamlit-приложение. Данные только в session_state (без БД)."""

import os
import time
import uuid
from datetime import datetime

import streamlit as st

import core
from gigachat_client import ApiError, GigaChat, ServiceUnavailable

MAX_BYTES = 10 * 1024 * 1024
OCR_PROMPT = (
    "Это фотография рукописного конспекта на русском языке. Дословно перепиши весь текст, "
    "сохраняя порядок строк и орфографию оригинала. Неразборчивые фрагменты помечай как "
    "[неразборчиво]. Ничего не добавляй от себя. Выведи только текст."
)
PASS_TEMPS = (0.1, 0.4, 0.7)  # Self-Consistency: три прохода с разной температурой

st.set_page_config(
    page_title="Тесты и билеты по конспектам", page_icon="📝", layout="centered"
)

S = st.session_state
for k, v in {
    "ocr_text": "",
    "text": "",
    "qs": [],
    "log": [],
    "error": None,
    "info": "",
    "checked": {},
    "answers": {},
    "last_op": None,
    "regen": 0,
}.items():
    S.setdefault(k, v)


def secret(name, default=""):
    try:
        return st.secrets.get(name, os.getenv(name, default))
    except Exception:
        return os.getenv(name, default)


# ---------- боковая панель: доступ к GigaChat ----------
with st.sidebar:
    st.header("GigaChat API")
    creds = st.text_input(
        "Ключ авторизации", value=secret("GIGACHAT_CREDENTIALS"), type="password"
    )
    model = st.text_input("Модель", value=secret("GIGACHAT_MODEL", "GigaChat-3-Ultra"))
    scope = st.selectbox(
        "Scope", ["GIGACHAT_API_PERS", "GIGACHAT_API_B2B", "GIGACHAT_API_CORP"]
    )
    verify = st.checkbox(
        "Проверять SSL-сертификат",
        value=True,
        help="Если нет корневого сертификата НУЦ Минцифры, отключите.",
    )
    st.caption("Ключ хранится только в памяти сессии.")


def client():
    def on_retry(n, reason):
        st.toast(f"Сервис не ответил ({reason}). Повтор {n} из 2 через 5 с…")

    return GigaChat(creds, model, scope, verify, on_retry)


def log_op(op, failed, regen=0):
    S.log.append(
        {
            "Дата и время": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
            "Операция": op,
            "Изменено, %": (
                core.changed_percent(S.ocr_text, S.text) if op == "генерация" else None
            ),
            "Повторных генераций": regen,
            "Отказ сервиса": "да" if failed else "нет",
        }
    )


# ---------- распознавание: Self-Consistency (3 прохода + склейка) ----------
def recognize_page(gc, data):
    fid = gc.upload_image(data)
    try:
        variants = []
        for t in PASS_TEMPS:
            variants.append(
                gc.chat(
                    [{"role": "user", "content": OCR_PROMPT, "attachments": [fid]}], t
                ).strip()
            )
    finally:
        gc.delete_file(fid)
    good = [v for v in variants if v]
    if len(good) < 2:
        return core.fallback_merge(good)
    prompt = (
        "Ниже три варианта распознавания одного и того же рукописного текста. Составь итоговый текст: "
        "в спорных местах выбирай вариант, встречающийся чаще или более осмысленный; не добавляй "
        "ничего от себя и не пропускай фрагменты, которые есть хотя бы в двух вариантах. "
        "Выведи только итоговый текст.\n\n"
        + "\n\n".join(f"ВАРИАНТ {i+1}:\n{v}" for i, v in enumerate(good))
    )
    try:
        merged = gc.chat([{"role": "user", "content": prompt}], 0.0).strip()
        return merged or core.fallback_merge(good)
    except ServiceUnavailable:
        return core.fallback_merge(good)


def op_recognize():
    files = S.get("files_snapshot", [])
    if not files:
        return
    S.error, S.info, S.last_op = None, "", "recognize"
    gc = client()
    try:
        parts = []
        bar = st.progress(0.0, text="Распознаю…")
        for i, (name, data) in enumerate(files):
            bar.progress(i / len(files), text=f"Страница {i+1} из {len(files)}: {name}")
            parts.append(recognize_page(gc, data))
        bar.empty()
        S.ocr_text = "\n\n".join(p for p in parts if p)
        S.text = S.ocr_text
        if not S.ocr_text:
            S.error = {"msg": "Текст на изображениях не найден.", "retry": False}
        log_op("распознавание", False)
    except ServiceUnavailable as e:
        S.error = {
            "msg": f"Внешний ИИ-сервис недоступен: {e}. Введённые данные сохранены.",
            "retry": True,
        }
        log_op("распознавание", True)
    except ApiError as e:
        S.error = {"msg": f"Ошибка запроса к GigaChat: {e}", "retry": False}


# ---------- генерация ----------
def type_spec(n):
    return {
        "closed": f"все {n} вопросов — закрытого типа",
        "open": f"все {n} вопросов — открытого типа",
    }.get(S.qtype, f"{n} вопросов, примерно поровну закрытого и открытого типа")


def op_generate():
    M = int(S.count)
    S.error, S.info, S.last_op, S.regen = None, "", "generate", 0
    if not S.text.strip():
        S.error = {"msg": "Нет текста конспекта.", "retry": False}
        return
    gc, out = client(), []
    try:
        for attempt in range(3):  # первая попытка + не более 2 повторных генераций
            if len(out) >= M:
                break
            if attempt:
                S.regen += 1
            need = M - len(out)
            prompt = (
                "Ты составляешь учебные материалы строго по тексту конспекта ниже. Не используй сведения вне конспекта; "
                "номера, названия и термины бери ровно так, как они записаны в тексте.\n"
                f"Составь {type_spec(need)}. Формулировки на русском языке.\n"
                'Закрытый: {"type":"closed","question":"...","options":["...","...","...","..."],"correct":<индекс 0-3>} — '
                'ровно 4 варианта, ровно 1 правильный.\nОткрытый: {"type":"open","question":"...","answer":"эталонный ответ"}.\n'
                "Если материала мало, лучше дай меньше вопросов. Ответь ТОЛЬКО JSON-массивом, без пояснений.\n"
                + (f"Не повторяй: {[q['question'] for q in out]}\n" if out else "")
                + "\nКОНСПЕКТ:\n"
                + S.text
            )
            raw = gc.chat([{"role": "user", "content": prompt}], 0.3)
            out += core.pick_valid(core.parse_questions(raw), S.qtype, need)
        S.qs = [{**q, "id": uuid.uuid4().hex} for q in out]
        S.checked, S.answers = {}, {}
        if not out:
            S.error = {
                "msg": "Не удалось сформировать ни одного корректного вопроса.",
                "retry": True,
            }
        elif len(out) < M:
            S.info = f"Удалось сформировать {len(out)} из {M} вопросов"
        log_op("генерация", False, S.regen)
    except ServiceUnavailable as e:
        S.qs = [{**q, "id": uuid.uuid4().hex} for q in out]
        S.error = {
            "msg": f"Внешний ИИ-сервис недоступен: {e}. Введённые данные сохранены.",
            "retry": True,
        }
        log_op("генерация", True, S.regen)
    except ApiError as e:
        S.error = {"msg": f"Ошибка запроса к GigaChat: {e}", "retry": False}


def need_creds():
    if not creds:
        S.error = {
            "msg": "Укажите ключ авторизации GigaChat в боковой панели.",
            "retry": False,
        }
        return True
    return False


# ---------- интерфейс ----------
st.title("Тесты и билеты по рукописным конспектам")
tab_work, tab_play, tab_log = st.tabs(
    ["Работа", "Пройти тест", f"Журнал ({len(S.log)})"]
)

with tab_work:
    st.subheader("1. Загрузка конспекта")
    st.warning(
        "Не загружайте изображения с персональными данными: фото передаётся внешнему ИИ-сервису."
    )
    ups = st.file_uploader(
        "JPG или PNG, до 10 Мбайт каждый",
        type=["jpg", "jpeg", "png"],
        accept_multiple_files=True,
    )
    valid_files, bad = [], []
    for f in ups or []:
        if f.size > MAX_BYTES:
            bad.append(f"{f.name}: больше 10 Мбайт")
        else:
            valid_files.append((f.name, f.getvalue()))
    if bad:
        st.error("Не принято: " + "; ".join(bad))
    S.files_snapshot = valid_files
    if valid_files:
        st.image(
            [d for _, d in valid_files], caption=[n for n, _ in valid_files], width=140
        )

    if st.button("Распознать текст", type="primary", disabled=not valid_files):
        if not need_creds():
            op_recognize()

    st.subheader("2. Распознанный текст")
    st.text_area(
        "Проверьте и поправьте текст: правки используются при генерации",
        key="text",
        height=220,
    )
    st.caption(f"Изменено символов: {core.changed_percent(S.ocr_text, S.text)}%")

    st.subheader("3. Параметры")
    c1, c2 = st.columns(2)
    kind = c1.radio(
        "Материал",
        ["test", "ticket"],
        format_func={"test": "Тест", "ticket": "Экзаменационный билет"}.get,
        key="kind",
    )
    c2.radio(
        "Тип вопросов",
        ["closed", "open", "both"],
        format_func={"closed": "Закрытые", "open": "Открытые", "both": "Оба типа"}.get,
        key="qtype",
        index=2,
    )
    st.number_input(
        "Число вопросов (1–15)",
        min_value=1,
        max_value=15,
        value=10,
        step=1,
        key="count",
    )
    if st.button("Сформировать", type="primary", disabled=not S.text.strip()):
        if not need_creds():
            op_generate()

    if S.error:
        st.error(S.error["msg"])
        if S.error["retry"] and st.button("Повторить"):
            if not need_creds():
                (op_recognize if S.last_op == "recognize" else op_generate)()
                st.rerun()
    elif S.info:
        st.success(S.info)

    if S.qs:
        st.subheader("4. Проверка и правка вопросов")
        for i, q in enumerate(S.qs):
            with st.container(border=True):
                tag = "закрытый" if q["type"] == "closed" else "открытый"
                q["question"] = st.text_area(
                    f"Вопрос {i+1} ({tag})", q["question"], key=f"q{q['id']}", height=70
                )
                if q["type"] == "closed":
                    for j in range(4):
                        q["options"][j] = st.text_input(
                            f"Вариант {core.LETTERS[j]}",
                            q["options"][j],
                            key=f"o{q['id']}{j}",
                        )
                    q["correct"] = st.radio(
                        "Правильный",
                        range(4),
                        index=q["correct"],
                        horizontal=True,
                        format_func=lambda j: core.LETTERS[j],
                        key=f"c{q['id']}",
                    )
                else:
                    q["answer"] = st.text_area(
                        "Эталонный ответ", q["answer"], key=f"a{q['id']}", height=70
                    )
                if st.button("Удалить вопрос", key=f"d{q['id']}"):
                    S.qs.pop(i)
                    S.checked, S.answers = {}, {}
                    st.rerun()
        clean = [{k: v for k, v in q.items() if k != "id"} for q in S.qs]
        if all(core.is_valid(q) for q in clean):
            t0 = time.time()
            data = core.build_docx(clean, kind)
            st.download_button(
                "Выгрузить в DOCX",
                data,
                file_name=("test.docx" if kind == "test" else "bilet.docx"),
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                type="primary",
            )
        else:
            st.warning(
                "Есть пустые поля в вопросах: заполните их, чтобы выгрузить файл."
            )

with tab_play:
    if not S.qs:
        st.info("Сначала сформируйте тест на вкладке «Работа».")
    else:
        ok = total = 0
        for i, q in enumerate(S.qs):
            with st.container(border=True):
                st.markdown(f"**{i+1}. {q['question']}**")
                done = S.checked.get(q["id"], False)
                if q["type"] == "closed":
                    total += 1
                    pick = st.radio(
                        "Ответ",
                        range(4),
                        index=None,
                        key=f"p{q['id']}",
                        disabled=done,
                        format_func=lambda j, q=q: f"{core.LETTERS[j]}) {q['options'][j]}",
                        label_visibility="collapsed",
                    )
                    if st.button(
                        "Проверить", key=f"k{q['id']}", disabled=done or pick is None
                    ):
                        S.checked[q["id"]] = True
                        S.answers[q["id"]] = pick
                        st.rerun()
                    if done:
                        if S.answers.get(q["id"]) == q["correct"]:
                            ok += 1
                            st.success("Верно")
                        else:
                            st.error(
                                f"Неверно. Правильный ответ: {core.LETTERS[q['correct']]}) {q['options'][q['correct']]}"
                            )
                else:
                    st.text_area("Ваш ответ", key=f"t{q['id']}")
                    if st.button("Показать эталонный ответ", key=f"k{q['id']}"):
                        S.checked[q["id"]] = True
                    if S.checked.get(q["id"]):
                        st.info("Эталонный ответ: " + q["answer"])
        if total:
            st.markdown(f"**Закрытые вопросы: верно {ok} из {total}.**")
        if st.button("Начать заново"):
            S.checked, S.answers = {}, {}
            for q in S.qs:
                for p in ("p", "t"):
                    S.pop(f"{p}{q['id']}", None)
            st.rerun()

with tab_log:
    st.caption("Журнал хранится в памяти сессии.")
    if S.log:
        st.dataframe(S.log, use_container_width=True)
    else:
        st.info("Записей пока нет.")
