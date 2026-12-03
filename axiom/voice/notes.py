"""Голосовые сообщения AXIOM (модуль АльфияZ): текст → голос ElevenLabs → «родное»
голосовое в WhatsApp (как записанное с микрофона, а не файл-вложение).

Как пользоваться: в любой части сообщения для WhatsApp (очередь wa_outbox) пишем
    "[[voice]] Привет! В субботу собираемся в баню…"
Пульт перед отправкой озвучивает текст (synthesize) и меняет часть на
    "[[voice:<файл>.ogg]] Привет! …"
Node (whatsapp/index.js) видит метку, забирает файл с /wa/voice/<файл> и шлёт его
как голосовое (ptt). Текст после метки остаётся в книжке — что именно «сказали».

ElevenLabs сразу отдаёт Ogg/Opus 48 кГц моно — ровно формат голосовых WhatsApp,
поэтому ffmpeg на сервере не нужен.

Ключи в .env пульта:
    ELEVENLABS_API_KEY=...
    ELEVENLABS_NOTE_VOICE_ID=...   # чей голос (клон владельца или голос агента)
    ELEVENLABS_NOTE_MODEL=eleven_multilingual_v2   # необязательно
"""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import requests

import config

VOICE_DIR = config.BASE_DIR / "data" / "voice_notes"
TAG = "[[voice]]"
_READY = re.compile(r"^\[\[voice:([\w-]+\.ogg)\]\]\s*(.*)$", re.S)
_NAME = re.compile(r"^[\w-]+\.ogg$")


def is_voice(part: str) -> bool:
    return (part or "").lstrip().startswith(("[[voice]]", "[[voice:"))


def spoken_text(part: str) -> str:
    """Что сказано в голосовом — для книжки и истории диалога."""
    p = (part or "").strip()
    m = _READY.match(p)
    if m:
        return "🎤 " + m.group(2).strip()
    if p.startswith(TAG):
        return "🎤 " + p[len(TAG):].strip()
    return part


def synthesize(text: str, voice_id: str | None = None) -> str:
    """Озвучивает текст, кладёт .ogg в data/voice_notes и возвращает имя файла."""
    key = os.getenv("ELEVENLABS_API_KEY", "")
    voice_id = voice_id or os.getenv("ELEVENLABS_NOTE_VOICE_ID", "")
    if not key or not voice_id:
        raise RuntimeError("нет ELEVENLABS_API_KEY / ELEVENLABS_NOTE_VOICE_ID в .env")
    r = requests.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
        params={"output_format": "opus_48000_32"},
        headers={"xi-api-key": key},
        json={
            "text": text,
            "model_id": os.getenv("ELEVENLABS_NOTE_MODEL", "eleven_multilingual_v2"),
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.85},
        },
        timeout=60,
    )
    if r.status_code != 200 or not r.content.startswith(b"OggS"):
        raise RuntimeError(f"ElevenLabs {r.status_code}: {r.text[:200]}")
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.ogg"
    (VOICE_DIR / name).write_bytes(r.content)
    return name


def prepare_parts(parts: list[str]) -> list[str]:
    """Озвучивает части с меткой [[voice]] (уже готовые [[voice:файл]] не трогает)."""
    out = []
    for p in parts:
        s = (p or "").strip()
        if s.startswith(TAG):
            text = s[len(TAG):].strip()
            out.append(f"[[voice:{synthesize(text)}]] {text}")
        else:
            out.append(p)
    return out


def note_path(name: str) -> Path | None:
    """Файл голосового по имени (только из нашей папки, без ../)."""
    if not _NAME.match(name or ""):
        return None
    path = VOICE_DIR / name
    return path if path.is_file() else None
