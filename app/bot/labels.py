from __future__ import annotations

from app.db.models import TaskKind, TaskStatus, VideoFormat

STATUS_LABELS: dict[TaskStatus, str] = {
    TaskStatus.queued: "🕓 В очереди",
    TaskStatus.in_progress: "⚙️ В работе",
    TaskStatus.script_review: "📄 Сценарий на согласовании",
    TaskStatus.review: "👀 На проверке",
    TaskStatus.approved: "✅ Принято",
    TaskStatus.rejected: "❌ Отклонено",
    TaskStatus.published: "🚀 Опубликовано",
    TaskStatus.failed: "⛔️ Ошибка",
}

KIND_LABELS: dict[TaskKind, str] = {
    TaskKind.draft: "✍️ Готовый сценарий",
    TaskKind.raw: "📥 Исходник",
    TaskKind.brief: "🧾 Бриф",
}


FORMAT_LABELS: dict[VideoFormat, str] = {
    VideoFormat.story: "🎞 История",
    VideoFormat.dialog: "🗣 Диалог",
}

FORMAT_HINTS: dict[VideoFormat, str] = {
    VideoFormat.story: "эстетичные планы и закадровый голос, в кадре никто не говорит",
    VideoFormat.dialog: "двое героев в кальянной, говорят в кадре",
}


def formats_help() -> str:
    """Описание форматов одним блоком — для справки и для вопроса при выборе."""
    return "\n".join(
        f"{FORMAT_LABELS[f]} — {FORMAT_HINTS[f]}" for f in VideoFormat
    )


def format_label(video_format: VideoFormat | None) -> str:
    if video_format is None:
        return "—"
    return FORMAT_LABELS.get(video_format, video_format.value)


def status_label(status: TaskStatus) -> str:
    return STATUS_LABELS.get(status, status.value)


def status_icon(status: TaskStatus) -> str:
    return STATUS_LABELS.get(status, status.value).split(" ", 1)[0]


def kind_label(kind: TaskKind) -> str:
    return KIND_LABELS.get(kind, kind.value)
