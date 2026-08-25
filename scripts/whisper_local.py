"""Расшифровка записи локальным Whisper — без ключей, прокси и оплаты.

Зачем отдельно от `scripts/transcribe_file.py`: тот ходит в облако (OpenAI или
ElevenLabs Scribe). Ключа OpenAI в проекте нет, а Scribe отдаёт текст одним
куском без границ реплик. Локальная модель даёт нормальные временные метки и
работает даже когда провайдер недоступен.

ВАЖНО: запускать системным питоном — `faster-whisper` стоит в нём, а не в .venv:

    python3 -m scripts.whisper_local запись.mp3 [куда.txt] [модель]
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

# В системном питоне стоят и `faster-whisper` (ctranslate2), и `openai-whisper`
# (torch) — каждый со своей копией OpenMP. Вторая инициализация валит процесс
# ошибкой OMP #15; это штатный обход, рекомендованный самим Intel.
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
# Модели уже лежат в кэше, а поход на Hugging Face за обновлением зависал: за
# четырнадцать минут процесс не посчитал ничего, только ждал сеть.
os.environ.setdefault("HF_HUB_OFFLINE", "1")


def _stamp(sec: float) -> str:
    return f"{int(sec) // 60:02d}:{int(sec) % 60:02d}"


def main(src: Path, dest: Path, size: str = "medium") -> None:
    from faster_whisper import WhisperModel

    # int8 на процессоре: на встрече в 17 минут разница по качеству неслышна, а
    # считается в разы быстрее float32.
    model = WhisperModel(size, device="cpu", compute_type="int8", cpu_threads=8)
    started = time.time()
    segments, info = model.transcribe(
        str(src), language="ru", beam_size=5,
        # Фильтр тишины: в записи созвона есть длинные паузы, на них модель
        # иначе придумывает фразы, которых не было.
        vad_filter=True, vad_parameters={"min_silence_duration_ms": 700},
    )
    print(f"{src.name}: модель {size}, длина {info.duration / 60:.1f} мин — считаю…")

    lines = []
    for seg in segments:
        text = " ".join(seg.text.split())
        if text:
            lines.append(f"[{_stamp(seg.start)}] {text}")
            if len(lines) % 20 == 0:
                print(f"  … {_stamp(seg.end)} из {_stamp(info.duration)}")
    dest.write_text("\n".join(lines) + "\n", "utf-8")
    print(f"готово: {dest} — реплик {len(lines)}, "
          f"знаков {sum(len(x) for x in lines)}, за {time.time() - started:.0f} с")


if __name__ == "__main__":
    source = Path(sys.argv[1])
    target = Path(sys.argv[2]) if len(sys.argv) > 2 else source.with_suffix(".whisper.txt")
    main(source, target, sys.argv[3] if len(sys.argv) > 3 else "medium")
