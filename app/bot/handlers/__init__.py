from aiogram import Router

from app.bot.handlers import (
                              archive,
                              ask,
                              balance,
                              draft,
                              new_task,
                              queue,
                              quiz,
                              retry,
                              review,
                              script_review,
                              start,
                              status,
                              video_format,
)

router = Router()
# quiz идёт ПЕРВЫМ: ссылка `?start=test29` — это тоже /start, и общий
# обработчик справки перехватил бы её раньше.
router.include_router(quiz.router)
router.include_router(start.router)
router.include_router(new_task.router)
router.include_router(draft.router)
router.include_router(video_format.router)
router.include_router(ask.router)
router.include_router(balance.router)
router.include_router(script_review.router)
router.include_router(queue.router)
router.include_router(status.router)
router.include_router(retry.router)
router.include_router(archive.router)
router.include_router(review.router)

__all__ = ["router"]
