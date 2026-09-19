"""AI-аудит озвучки: GPT слышит синтез и ищет брак (ударения, разрывы, числа).

Использование:
    from app.voice_check import audit, Report
    report = await audit(audio_bytes, expected_text="привет мир")
    if not report.ok:
        for issue in report.issues:
            ...

Слои:
  - `auditor.audit()` — основной, GPT-4o Audio через OpenRouter.
  - `gigaam_helper.transcribe()` — опциональный помощник, локальный ASR от
    Сбера. Если `pip install gigaam` не сработал — возвращает None.
  - `fixer.apply_fixes()` — auto-fix: правит текст перед пересинтезом.
  - `bto_specialist.apply_bto_specialist()` — отдельный модуль для бренда
    «В Т О», перебирает 14 вариантов написания (кавычки, ёлочки, audio
    tags, имена букв, латиница) на каждой попытке пересинтеза.
"""
from app.voice_check.auditor import audit
from app.voice_check.issues import Issue, IssueKind, Report
from app.voice_check import gigaam_helper

__all__ = ["audit", "Issue", "IssueKind", "Report", "gigaam_helper"]
