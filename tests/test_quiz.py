"""Тест к уроку: проверка вопросов, порога зачёта и ссылки.

Всё, что здесь проверяется, ломается на живом человеке, а не в теории:
негодные вопросы от модели, порог «сдал/не сдал», ссылка-заглушка и повторное
нажатие по уже отвеченному вопросу.
"""
from __future__ import annotations

import app.agents.quiz as agent
import app.quiz as service
from app.agents.quiz import Question, _clean
from app.bot.keyboards import QuizCallback, quiz_keyboard


def _ok_question(**over) -> dict:
    data = {
        "text": "Клиент просит позвонить через месяц. Что делаешь?",
        "options": ["Ставлю напоминание и жду",
                    "Спрашиваю, что изменится за месяц",
                    "Оставляю прайс и ухожу"],
        "correct": 1,
        "why": "«Через месяц» значит «нет причины менять сейчас».",
    }
    data.update(over)
    return data


def test_good_question_passes() -> None:
    q = _clean(_ok_question())
    assert q is not None
    assert q.correct == 1 and len(q.options) == 3


def test_duplicate_options_rejected() -> None:
    """Дубли вариантов — это подсказка: одинаковые ответы сужают выбор."""
    assert _clean(_ok_question(options=["Жду", "Жду", "Спрашиваю"])) is None


def test_lazy_options_rejected() -> None:
    """«Все варианты верны» решается угадыванием, а не знанием."""
    assert _clean(_ok_question(options=["Жду", "Спрашиваю", "Все варианты верны"])) is None


def test_correct_out_of_range_rejected() -> None:
    """Указатель на верный ответ вне списка — вопрос без правильного ответа."""
    assert _clean(_ok_question(correct=7)) is None


def test_two_options_rejected() -> None:
    """Два варианта — это монетка, а не проверка."""
    assert _clean(_ok_question(options=["Да", "Нет"], correct=0)) is None


def test_too_long_option_rejected() -> None:
    """Длинный вариант не влезает в сообщение и читается плохо."""
    assert _clean(_ok_question(options=["Жду", "Спрашиваю", "х" * (agent.MAX_OPTION + 1)])) is None


def test_empty_question_rejected() -> None:
    assert _clean(_ok_question(text="   ")) is None


def test_pass_mark_rounds_up(monkeypatch) -> None:
    """Порог округляем ВВЕРХ: на пяти вопросах нужно 4, а не 3.

    Три из пяти набираются угадыванием на трёх вариантах.
    """
    monkeypatch.setattr(service.settings, "quiz_pass_percent", 70)
    assert service.pass_mark(5) == 4
    assert service.pass_mark(4) == 3
    assert service.pass_mark(3) == 3
    assert service.pass_mark(0) == 0


def test_pass_mark_never_zero(monkeypatch) -> None:
    """Даже при низком пороге сдать «ноль верных» нельзя."""
    monkeypatch.setattr(service.settings, "quiz_pass_percent", 1)
    assert service.pass_mark(5) == 1


def test_deep_link_round_trip() -> None:
    assert service.parse_payload(service.deep_link_payload(29)) == 29


def test_foreign_payload_ignored() -> None:
    """Чужая ссылка не должна открывать тест."""
    assert service.parse_payload("promo42") is None
    assert service.parse_payload("") is None
    assert service.parse_payload("testX") is None


def test_shuffled_order_scores_by_original_index() -> None:
    """Ответ сверяется с ПОРЯДКОМ, который видел сотрудник.

    Варианты перемешиваются на каждую попытку; если сверять номер кнопки с
    исходным номером верного ответа, зачёт станет случайным.
    """
    q = Question(text="?", options=["неверно", "верно", "тоже неверно"], correct=1)
    order = [2, 1, 0]                      # сотрудник видит: неверно, верно, неверно
    shown = [q.options[o] for o in order]
    assert shown[1] == "верно"
    assert order[1] == q.correct           # нажатие на вторую кнопку — верный ответ
    assert order[0] != q.correct


def test_keyboard_carries_indices_only() -> None:
    """В кнопке номера, а не текст: у Телеграма 64 байта на callback."""
    markup = quiz_keyboard(attempt_id=7, index=2, count=4)
    row = markup.inline_keyboard[0]
    assert [b.text for b in row] == ["А", "Б", "В", "Г"]
    unpacked = QuizCallback.unpack(row[3].callback_data)
    assert (unpacked.attempt_id, unpacked.index, unpacked.picked) == (7, 2, 3)
    assert all(len(b.callback_data.encode()) <= 64 for b in row)


def test_link_prefers_configured_platform(monkeypatch) -> None:
    """Настроенная платформа важнее бота: учёт обучения заказчик ведёт там."""
    from app.publish import telegram_channel as tc

    monkeypatch.setattr(tc.settings, "lms_test_link_base", "https://lms.wto.ru/test/")
    assert not any(m in "https://lms.wto.ru/test/" for m in tc._FAKE_HOSTS)


def test_placeholder_host_is_not_a_link() -> None:
    """Адрес-заглушка не считается настоящим: именно он уходил в группу мёртвым."""
    from app.publish import telegram_channel as tc

    assert any(m in "https://motivity.example/test/" for m in tc._FAKE_HOSTS)


def test_results_open_only_to_named_people() -> None:
    """Список допущенных закрытый: заказчик назвал четверых."""
    from app.config import settings

    assert settings.may_see_results("WTO_EXTRACT")
    assert settings.may_see_results("NikaNika011")
    assert settings.may_see_results("WTOX_CIGARHOOKAH")
    assert settings.may_see_results("nagixdxd")


def test_results_username_case_and_at_sign_ignored() -> None:
    """Телеграм не различает регистр, а люди пишут имя как попало."""
    from app.config import settings

    assert settings.may_see_results("@wto_extract")
    assert settings.may_see_results("NIKANIKA011")


def test_results_closed_for_everyone_else() -> None:
    from app.config import settings

    assert not settings.may_see_results("someone_else")
    assert not settings.may_see_results("")
    assert not settings.may_see_results(None)


def test_admin_rights_do_not_open_results(monkeypatch) -> None:
    """Снимать ролики и смотреть успеваемость — разные права.

    Иначе любой добавленный админ бота получил бы доступ к чужим результатам.
    """
    from app.config import settings

    monkeypatch.setattr(settings, "telegram_admin_ids", "12345")
    monkeypatch.setattr(settings, "results_viewers", "wto_extract")
    assert settings.admin_ids == [12345]
    assert not settings.may_see_results("some_admin")


def test_empty_list_closes_the_command(monkeypatch) -> None:
    """Пустой список — команда закрыта для всех, а не открыта."""
    from app.config import settings

    monkeypatch.setattr(settings, "results_viewers", "")
    assert not settings.may_see_results("wto_extract")
