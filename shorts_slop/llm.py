"""Клиент DeepSeek (OpenAI-совместимый API) с JSON-ответами."""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from openai import OpenAI

from shorts_slop.config import Settings

log = logging.getLogger(__name__)


class LLM:
    def __init__(self, settings: Settings):
        if not settings.deepseek_api_key:
            raise RuntimeError("DEEPSEEK_API_KEY не задан (см. .env.example)")
        self.client = OpenAI(
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
            timeout=180,
            max_retries=3,
        )
        self.model = settings.deepseek_model

    def json(self, system: str, user: str, temperature: float = 0.6, max_tokens: int = 8000,
             thinking: bool = True) -> dict[str, Any]:
        """Запрос в JSON-режиме. В промпте обязательно должно быть слово 'json' и пример формата.

        thinking=True — режим рассуждений (у deepseek-flash он включён по умолчанию). Рассуждения
        оплачиваются как output и входят в max_tokens: на нашем промпте это 400-1800 токенов на запрос.
        Для простых задач (метаданные) выключаем — в ~5 раз меньше output и нет риска обрезки.
        """
        extra = None if thinking else {"thinking": {"type": "disabled"}}
        last_err: Exception | None = None
        for attempt in range(3):
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format={"type": "json_object"},
                temperature=temperature,
                max_tokens=max_tokens,
                extra_body=extra,
            )
            if resp.choices[0].finish_reason == "length":
                log.warning("Ответ LLM обрезан по max_tokens=%d", max_tokens)
            content = (resp.choices[0].message.content or "").strip()
            try:
                return json.loads(content)
            except json.JSONDecodeError as e:
                m = re.search(r"\{.*\}", content, re.S)
                if m:
                    try:
                        return json.loads(m.group(0))
                    except json.JSONDecodeError:
                        pass
                last_err = e
                log.warning("LLM вернула невалидный JSON (попытка %d): %r", attempt + 1, content[:200])
        raise RuntimeError(f"LLM не вернула валидный JSON: {last_err}")
