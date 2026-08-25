from __future__ import annotations

import enum
from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, Boolean, DateTime, Enum, Float, ForeignKey, Integer, JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class UserRole(str, enum.Enum):
    admin = "admin"
    operator = "operator"
    owner = "owner"


class TaskKind(str, enum.Enum):
    draft = "draft"
    raw = "raw"
    brief = "brief"


class VideoFormat(str, enum.Enum):
    """Что именно снимаем. Два формата, оба утверждены заказчиком.

    story  — эстетичная картинка и закадровый голос, в кадре никто не говорит;
    dialog — разговор двух героев крупными планами с липсинком.
    """

    story = "story"
    dialog = "dialog"


class TaskStatus(str, enum.Enum):
    queued = "queued"
    in_progress = "in_progress"
    # Сценарий написан и ждёт «снимаем» от автора. Пауза здесь дешевле, чем
    # полчаса генерации и деньги на ролик не про то.
    script_review = "script_review"
    review = "review"
    approved = "approved"
    rejected = "rejected"
    published = "published"
    failed = "failed"


class AssetKind(str, enum.Enum):
    source_text = "source_text"
    source_audio = "source_audio"
    source_video = "source_video"
    script = "script"
    scene_plan = "scene_plan"
    voice = "voice"
    avatar = "avatar"
    broll = "broll"
    render = "render"
    cover = "cover"
    qc_report = "qc_report"


class SceneStatus(str, enum.Enum):
    pending = "pending"
    done = "done"
    failed = "failed"


class ReviewVerdict(str, enum.Enum):
    approved = "approved"
    rework = "rework"
    rejected = "rejected"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False, index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    role: Mapped[UserRole] = mapped_column(Enum(UserRole), default=UserRole.operator, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    tasks: Mapped[list[Task]] = relationship("Task", back_populates="creator", foreign_keys="Task.created_by_user_id")
    reviews: Mapped[list[Review]] = relationship("Review", back_populates="reviewer")


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    kind: Mapped[TaskKind] = mapped_column(Enum(TaskKind), nullable=False)
    video_format: Mapped[Optional[VideoFormat]] = mapped_column(
        Enum(VideoFormat, name="videoformat"), nullable=True
    )
    status: Mapped[TaskStatus] = mapped_column(Enum(TaskStatus), default=TaskStatus.queued, nullable=False)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    brief_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    qc_passed: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    qc_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    qc_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # Автор подтвердил сценарий; пока False — съёмка не начинается.
    script_approved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Замечания к переписыванию сценария, если автор отправил на доработку.
    script_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    creator: Mapped[User] = relationship("User", back_populates="tasks", foreign_keys=[created_by_user_id])
    assets: Mapped[list[Asset]] = relationship(
        "Asset", back_populates="task", foreign_keys="Asset.task_id"
    )
    scenes: Mapped[list[Scene]] = relationship("Scene", back_populates="task")
    lesson: Mapped[Optional[Lesson]] = relationship("Lesson", back_populates="task", uselist=False)
    reviews: Mapped[list[Review]] = relationship("Review", back_populates="task")
    test: Mapped[Optional[LessonTest]] = relationship(
        "LessonTest", back_populates="task", uselist=False
    )
    attempts: Mapped[list[TestAttempt]] = relationship("TestAttempt", back_populates="task")


class Asset(Base):
    __tablename__ = "assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    kind: Mapped[AssetKind] = mapped_column(Enum(AssetKind), nullable=False)
    s3_key: Mapped[str] = mapped_column(String(512), nullable=False)
    mime: Mapped[str] = mapped_column(String(128), nullable=False, default="application/octet-stream")
    meta_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    task: Mapped[Task] = relationship("Task", back_populates="assets", foreign_keys=[task_id])


class Scene(Base):
    __tablename__ = "scenes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    idx: Mapped[int] = mapped_column(Integer, nullable=False)
    plan_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    voice_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True)
    avatar_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True)
    broll_asset_id: Mapped[Optional[int]] = mapped_column(ForeignKey("assets.id"), nullable=True)
    status: Mapped[SceneStatus] = mapped_column(Enum(SceneStatus), default=SceneStatus.pending, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    task: Mapped[Task] = relationship("Task", back_populates="scenes")


class Lesson(Base):
    __tablename__ = "lessons"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), nullable=False, unique=True)
    channel_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    test_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    task: Mapped[Task] = relationship("Task", back_populates="lesson")


class LessonTest(Base):
    """Тест к уроку: вопросы лежат готовыми, чтобы ссылка работала мгновенно.

    Составляются один раз, сразу после сборки ролика — тогда сценарий ещё на
    руках. Пересобирать тест на каждый заход сотрудника нельзя: это лишние
    деньги на модель и разные вопросы у разных людей.
    """

    __tablename__ = "lesson_tests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), nullable=False, unique=True)
    questions_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    task: Mapped[Task] = relationship("Task", back_populates="test")


class TestAttempt(Base):
    """Попытка сотрудника. Живёт в базе, а не в памяти бота.

    Бот перезапускается (деплой, падение), а человек в этот момент на третьем
    вопросе: если держать ход в памяти, прогресс пропадёт. Плюс порядок
    вариантов у каждого свой — он тоже тут, иначе ответ не с чем сверить.
    """

    __tablename__ = "test_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), nullable=False, index=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    full_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # Порядок вариантов и ответы сотрудника: [{"order": [2,0,1], "picked": 1}, …]
    answers_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    passed: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    task: Mapped[Task] = relationship("Task", back_populates="attempts")


class Review(Base):
    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    reviewer_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    verdict: Mapped[ReviewVerdict] = mapped_column(Enum(ReviewVerdict), nullable=False)
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    task: Mapped[Task] = relationship("Task", back_populates="reviews")
    reviewer: Mapped[User] = relationship("User", back_populates="reviews")


class RefItem(Base):
    """Исходник от заказчика: фото/видео продукции или текстовая пометка.

    Созвон 24.08: «банка то наша, то из подворотни» — заказчику нужно место,
    куда он заливает свои банки, чаши и угли, чтобы генерация повторяла их
    товар. Файл лежит в S3 (bucket raw, префикс refs/), здесь — только мета.
    Запись может быть и чисто текстовой («банки цилиндрические, не пухлые»).
    """

    __tablename__ = "ref_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    s3_key: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    mime: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    filename: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    caption: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
