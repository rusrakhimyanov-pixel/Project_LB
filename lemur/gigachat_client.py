"""Клиент GigaChat API: OAuth, загрузка изображения, чат, повторы (3 раза, пауза 5 с)."""
import io
import time
import uuid
import requests
from PIL import Image

OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
API_URL = "https://gigachat.devices.sberbank.ru/api/v1"
RETRIES, PAUSE = 3, 5


class ServiceUnavailable(Exception):
    """Внешний сервис недоступен после всех повторов. Текст — причина для пользователя."""


class ApiError(Exception):
    """Ошибка, которую повтор не исправит (неверный ключ, неверный запрос)."""


class GigaChat:
    def __init__(self, credentials, model="GigaChat-3-Ultra", scope="GIGACHAT_API_PERS",
                 verify=True, on_retry=None):
        self.credentials, self.model, self.scope = credentials, model, scope
        self.verify, self.on_retry = verify, on_retry
        self._token, self._exp = None, 0
        self.failures = 0  # число отказов (для журнала)

    # --- служебное ---
    def _token_ok(self):
        if self._token and time.time() * 1000 < self._exp - 60_000:
            return self._token
        r = requests.post(OAUTH_URL, verify=self.verify, timeout=30,
                          headers={"Authorization": f"Basic {self.credentials}", "RqUID": str(uuid.uuid4()),
                                   "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                          data={"scope": self.scope})
        r.raise_for_status()
        j = r.json()
        self._token, self._exp = j["access_token"], j["expires_at"]
        return self._token

    def _request(self, method, path, **kw):
        h = {"Authorization": f"Bearer {self._token_ok()}", "Accept": "application/json"}
        r = requests.request(method, API_URL + path, headers=h, verify=self.verify, timeout=90, **kw)
        if r.status_code == 401:
            self._token = None
        return r

    def _with_retry(self, fn):
        reason = "неизвестная ошибка"
        for attempt in range(RETRIES):
            try:
                r = fn()
                if r.status_code in (401, 429) or r.status_code >= 500:
                    reason = f"сервис вернул код {r.status_code}"
                elif r.status_code >= 400:
                    raise ApiError(f"запрос отклонён (код {r.status_code}): {r.text[:200]}")
                else:
                    return r
            except (requests.RequestException, KeyError) as e:
                reason = f"нет соединения с сервисом ({type(e).__name__})"
            if attempt < RETRIES - 1:
                if self.on_retry:
                    self.on_retry(attempt + 1, reason)
                time.sleep(PAUSE)
        self.failures += 1
        raise ServiceUnavailable(reason)

    # --- API ---
    def chat(self, messages, temperature=0.3):
        r = self._with_retry(lambda: self._request(
            "POST", "/chat/completions",
            json={"model": self.model, "messages": messages, "temperature": temperature}))
        return r.json()["choices"][0]["message"]["content"]

    def upload_image(self, data: bytes, max_side=2000) -> str:
        img = Image.open(io.BytesIO(data)).convert("RGB")
        img.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=88)
        payload = buf.getvalue()
        r = self._with_retry(lambda: self._request(
            "POST", "/files", files={"file": ("page.jpg", payload, "image/jpeg")}, data={"purpose": "general"}))
        return r.json()["id"]

    def delete_file(self, file_id):
        try:
            self._request("POST", f"/files/{file_id}/delete")
        except Exception:
            pass
