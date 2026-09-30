"""Несостоявшаяся проверка кадра не считается пройденной.

Замер 28.09 на готовом кадре story_66: `logic_ok` вернула
`passed=True | no json` — модель ответила, ответ обрезался на `max_tokens=128`,
JSON не закрылся, и проверка пространственной логики НЕ выполнилась. Кадр при
этом был признан годным. Таких ветвей в `visual_qc` было 22 штуки: исключение,
отсутствие JSON, битый JSON, JSON без поля `passed` — все возвращали
`passed=True`. При `scene_reviewer_min_score = 1.0` это значит, что отвалившаяся
модель делает годным любой кадр.
"""
from __future__ import annotations

from app.agents.scene_reviewer import _score
from app.visual_qc import CheckResult


def test_errored_is_not_passed() -> None:
    """Третье состояние существует и по умолчанию выключено."""
    assert CheckResult(passed=True).errored is False
    assert CheckResult(passed=False, errored=True).errored is True


NAMES = ("matches_speech", "brand", "jar_authentic", "numbers",
         "atmosphere", "quality", "logic")


def _all_ok() -> list[CheckResult]:
    return [CheckResult(passed=True, comment="всё в порядке", name=n) for n in NAMES]


def test_errored_check_does_not_add_score() -> None:
    """Несостоявшаяся проверка не повышает оценку кадра."""
    assert _score(_all_ok()) == 1.0

    broken = _all_ok()
    broken[2] = CheckResult(passed=False, comment="ответ без JSON",
                            errored=True, name=NAMES[2])
    assert _score(broken) < 1.0, "сбой проверки не должен зачисляться как успех"


def test_errored_weighs_same_as_failure() -> None:
    """«Не проверено» и «не прошло» одинаково не дают веса."""
    failed = _all_ok()
    failed[1] = CheckResult(passed=False, comment="в кадре нет банки", name=NAMES[1])
    errored = _all_ok()
    errored[1] = CheckResult(passed=False, comment="битый JSON",
                             errored=True, name=NAMES[1])
    assert _score(failed) == _score(errored)


def test_skipped_check_still_free() -> None:
    """Пропущенная проверка не штрафуется.

    Так помечаются проверки, которых в сцене не было — нет речи, нет жанра,
    бренд не требуется, чисел в тексте нет. Важно, КАК они помечены:
    `passed=True` с пустым комментарием (см. `numbers_shown_ok` без чисел).
    """
    checks = _all_ok()
    checks[3] = CheckResult(passed=True, comment="", model="", name=NAMES[3])
    assert _score(checks) == 1.0


def test_failure_without_comment_still_costs_weight() -> None:
    """Провал с пустым комментарием тоже роняет оценку.

    Раньше `_score` прощал вес по условию `or not c.comment`, и ответ модели
    `{"passed": false, "comment": ""}` давал score=1.0. Если такая проверка не
    в `scene_reviewer_hard_fail` (атмосфера, качество, логика, числа), кадр
    проходил ворота с проваленной проверкой — при пороге 1.0 это единственная
    дыра, через которую брак уезжал в ролик.
    """
    checks = _all_ok()
    checks[3] = CheckResult(passed=False, comment="", model="", name=NAMES[3])
    assert _score(checks) < 1.0


# --- Ворота: непроверенный кадр не идёт в ролик ---

def test_frame_not_clean_exists() -> None:
    """Отдельное исключение, чтобы отличать «кадр не вышел» от «упал API»."""
    from app.agents.scene_reviewer import FrameNotClean
    assert issubclass(FrameNotClean, RuntimeError)


def test_visual_strict_on() -> None:
    """Ворота включены: кадр либо проходит проверки, либо задача падает.

    Решение заказчика 28.09: «нужно чтобы если проверка передавала сломанный
    кадр, то был пересъём пока не будет правильного кадра».
    """
    from app.config import settings
    assert settings.visual_strict is True


def test_errored_only_distinguishes_broken_check_from_broken_frame() -> None:
    """Сбой проверки и брак кадра лечатся по-разному.

    Настоящее замечание → перегенерировать картинку. Несостоявшаяся проверка →
    повторить проверку на том же кадре: картинка тут ни при чём, а её
    перегенерация стоит кредиты.
    """
    from app.agents.scene_reviewer import SceneReviewReport
    ok = _all_ok()[:4]
    only_errors = SceneReviewReport(
        checks=ok + [CheckResult(passed=False, comment="ответ без JSON",
                                 errored=True, name="logic")])
    real_issue = SceneReviewReport(
        checks=ok + [CheckResult(passed=False, comment="в кадре нет банки", name="brand")])
    mixed = SceneReviewReport(checks=ok[:3] + [
        CheckResult(passed=False, comment="в кадре нет банки", name="brand"),
        CheckResult(passed=False, comment="битый JSON", errored=True, name="logic")])
    assert only_errors.errored_only is True
    assert real_issue.errored_only is False
    assert mixed.errored_only is False, "есть настоящий брак — нужен пересъём"
    assert SceneReviewReport(checks=ok).errored_only is False


# --- Берём чистый кадр, а не «лучший» ---

def _report(checks: list[CheckResult]) -> "SceneReviewReport":
    from app.agents.scene_reviewer import SceneReviewReport
    from app.agents.scene_reviewer import _score
    r = SceneReviewReport(checks=checks)
    r.score = _score(checks)
    return r


def test_clean_beats_higher_score() -> None:
    """Высокая оценка не делает кадр годным — берём именно чистого кандидата.

    Замечание заказчика 28.09: «ты не должен брать лучший, а чистый и
    правильный кадр, даже сломанный кадр может быть лучшим». Кандидат может
    набрать полную оценку и всё равно не пройти — если проверка не отработала
    или сработал hard-fail.
    """
    from app.agents.scene_reviewer import CandidateResult, select_best_candidate
    ok = _all_ok()
    # Первый: оценка высокая, но одна проверка не отработала — НЕ годен.
    broken = CandidateResult(still=b"broken", report=_report(
        ok[:6] + [CheckResult(passed=False, comment="ответ без JSON",
                              errored=True, name=NAMES[6])]))
    clean = CandidateResult(still=b"clean", report=_report(ok))
    assert broken.ok is False
    assert clean.ok is True
    assert select_best_candidate([broken, clean]).still == b"clean"


def test_no_clean_candidate_is_not_ok() -> None:
    """Если чистого нет — возвращённый кандидат помечен как непрошедший.

    Pipeline пишет кадр в ролик только под `if best.ok`, поэтому «наименее
    плохой» служит лишь для решения о пересъёме и для nudge.
    """
    from app.agents.scene_reviewer import CandidateResult, select_best_candidate
    ok = _all_ok()
    a = CandidateResult(still=b"a", report=_report(
        ok[:6] + [CheckResult(passed=False, comment="в кадре нет банки", name=NAMES[6])]))
    b = CandidateResult(still=b"b", report=_report(
        ok[:5] + [CheckResult(passed=False, comment="нет банки", name=NAMES[5]),
                  CheckResult(passed=False, comment="кальян висит", name=NAMES[6])]))
    best = select_best_candidate([a, b])
    assert best is not None
    assert best.ok is False, "непрошедший кадр не должен выглядеть годным"


# --- Требования заказчика 28.09 в проверках ---

def test_weights_cover_all_checks() -> None:
    """У каждой проверки есть вес, иначе она не влияет на оценку."""
    from app.agents.scene_reviewer import _WEIGHTS
    assert set(_WEIGHTS) == {
        "matches_speech", "brand", "jar_authentic", "numbers",
        "atmosphere", "quality", "logic",
    }
    assert round(sum(_WEIGHTS.values()), 2) == 1.0


def test_score_uses_names_not_positions() -> None:
    """Вес берётся по имени проверки, а не по её месту в списке.

    Проверки добавляются условно: нет речи — нет проверки соответствия, бренд
    не требуется — нет проверки бренда. При сопоставлении по позиции вердикт по
    бренду получал вес соответствия сценарию, а заодно и hard-fail.
    """
    from app.agents.scene_reviewer import _score, _WEIGHTS
    only_brand_failed = [CheckResult(passed=False, comment="нет банки", name="brand")]
    assert _score(only_brand_failed) == 0.0
    speech_ok_brand_bad = [
        CheckResult(passed=True, comment="ок", name="matches_speech"),
        CheckResult(passed=False, comment="нет банки", name="brand"),
    ]
    want = _WEIGHTS["matches_speech"] / (_WEIGHTS["matches_speech"] + _WEIGHTS["brand"])
    # Допуск 1e-6, а не 1e-9: `_score` округляет итог до шести знаков, иначе
    # сумма долей чистого кадра даёт 0.9999999999999999 и порог 1.0 отвергает
    # годную картинку.
    assert abs(_score(speech_ok_brand_bad) - want) < 1e-6


def test_jar_authenticity_is_hard_fail() -> None:
    """Чужой логотип на банке блокирует кадр независимо от оценки.

    Требование заказчика 28.09: «все банки наши должны быть в точь-точь как
    оригинал». Alexey 16.09: «не должны искажать названия». Замер 28.09 дал
    банку с консервированными овощами и этикетку «GENERIC TOBACCO».
    """
    from app.config import settings
    assert "jar_authentic" in settings.scene_reviewer_hard_fail


def test_numbers_extracted_from_speech_for_frame_check() -> None:
    """Числа из речи ищутся в кадре — требование Alexey 16.09 о дублировании.

    В сценарии числа словами, в кадре цифрами, поэтому берём значения через
    разбор числительных из voice_qc.
    """
    from app.agents.scene_reviewer import _numbers_in
    assert _numbers_in("двадцать три грамма обойдётся в двести девяносто девять рублей") == ["23", "299"]
    # «втрое» — не цифра для показа на флип-чарте.
    assert _numbers_in("чистая прибыль втрое выше") == []
    assert _numbers_in("") == []


# --- Ошибки, найденные замером 28.09 ---

def test_jar_check_does_not_demand_presence() -> None:
    """Проверка подлинности НЕ требует банки в кадре.

    Промпт `_AUTH_QUESTION` отвечал «нет», если банки нет вовсе, и это
    противоречило докстрингу `matches_reference`. Функция лежала мёртвой,
    поэтому противоречие не всплывало; при подключении она уронила все восемь
    кадров замера — включая калькулятор, диаграмму и мужчину с блокнотом.
    """
    from app.visual_qc import _AUTH_QUESTION
    assert "НЕТ ВОВСЕ" in _AUTH_QUESTION, "случай «банки нет» должен проходить"
    assert "ТОЛЬКО если предмет в кадре есть" in _AUTH_QUESTION


def test_only_significant_numbers_required_in_frame() -> None:
    """Писать в кадре надо ключевую цифру, а не каждое числительное.

    Замер 28.09, кадр 6: проверка потребовала надписи сразу для 20, 2, 3, 4400
    и 6600 — такой кадр не прошёл бы никогда. Смысл требования Alexey в том,
    чтобы зритель успел схватить цену или сумму, а не «две чаши».
    """
    from app.visual_qc import significant_numbers
    assert significant_numbers(["23", "299", "8", "248"]) == ["299", "248"]
    assert significant_numbers(["20", "2", "3", "4400", "6600"]) == ["6600", "4400"]
    # Проценты и штуки писать не требуем.
    assert significant_numbers(["10", "15"]) == []
    assert significant_numbers([]) == []


def test_bowl_judged_as_strictly_as_jar() -> None:
    """Чаша сверяется с эталоном так же строго, как банка.

    Требование заказчика 28.09: «чаша должна быть тоже точь-в-точь как
    оригинальная». До этого проверка сравнивала кадр только с эталоном банки и
    валила кадр с чашей просто потому, что чаша — не банка (замер, кадр 3).
    """
    from app.visual_qc import _AUTH_QUESTION
    assert "эталон нашей ЗАБИВОЧНОЙ ЧАШИ" in _AUTH_QUESTION
    assert "Чаша судится так же строго" in _AUTH_QUESTION
    assert "без золотого декора" in _AUTH_QUESTION
    # Но строгость не распространяется на то, чего ракурс не показывает:
    # роспись идёт по ножке, и кадр сверху её показать не может.
    assert "СУДИ ТОЛЬКО ТО, ЧТО ВИДНО В КАДРЕ" in _AUTH_QUESTION


def test_both_references_are_sent() -> None:
    """В модель уходят оба эталона — банки и чаши."""
    import inspect
    from app.visual_qc import jar_authentic_ok
    src = inspect.getsource(jar_authentic_ok)
    assert "bowl_reference" in inspect.signature(jar_authentic_ok).parameters
    assert src.count("_small(Path(") == 2, "должны передаваться две картинки эталонов"


def test_brand_check_expects_latin_marking_not_cyrillic() -> None:
    """На банке латиница, а не «В Т О» — проверка не должна требовать кириллицу.

    Замер 28.09 на настоящем пути генерации (с референсами): банка совпала с
    эталоном — `jar_authentic` прошла, — и та же банка забракована проверкой
    бренда за «нет бренда В Т О: текст на этикетке CIGAR TOBACCO MEXICO».
    «В Т О» это то, как бренд произносится в закадровом голосе; на упаковке
    медальон «WORLD TOBACCO ORIGINAL MEXICO» и «CIGAR TOBACCO MEXICO».
    Проверка была hard-fail, то есть требовала невозможного намертво.
    """
    from app.visual_qc import BRAND_ON_PACK, _BRAND_QUESTION, brand_visible_ok
    import inspect
    assert BRAND_ON_PACK == "WORLD TOBACCO ORIGINAL"
    assert inspect.signature(brand_visible_ok).parameters["brand_name"].default == BRAND_ON_PACK
    assert "Кириллического «В Т О» на упаковке быть НЕ должно" in _BRAND_QUESTION
    # Искажения, которые встречались в замерах, перечислены явно.
    for distortion in ("WTO", "BTO", "V.TO", "WORLD TOBACC"):
        assert distortion in _BRAND_QUESTION


def test_generic_competitor_pack_is_not_a_violation() -> None:
    """Безымянная упаковка конкурента в кадре сравнения — не брак.

    Кадр 2 сценария v13 — сплит «обычный табак против нашего». Проверка
    требовала бренд на обеих упаковках и валила кадр за «слева безликая
    крафт-коробка без бренда».
    """
    from app.visual_qc import _BRAND_QUESTION
    assert "НАМЕРЕННО безымянная упаковка конкурента" in _BRAND_QUESTION
    assert "суди только наш продукт" in _BRAND_QUESTION


# --- Сбой проверки чисел и проверки лица (28.09) ---------------------------

def test_numbers_result_errored_is_not_ok() -> None:
    """Несостоявшийся OCR — не «все числа на месте».

    `NumbersResult.ok` определялся как `not missing`, а при падении модели,
    отсутствии JSON или битом JSON возвращался пустой `missing`. То есть
    требование заказчика дублировать цифры отключалось молча ровно в тот
    момент, когда модель недоступна.
    """
    from app.visual_qc import NumbersResult
    assert NumbersResult(expected=["299"]).ok is True
    assert NumbersResult(expected=["299"], errored=True).ok is False


def test_numbers_check_reports_error_not_success(monkeypatch) -> None:
    """`numbers_shown_ok` при сбое OCR отдаёт errored, а не passed."""
    import asyncio

    from app import visual_qc

    async def _broken(still, expected):
        return visual_qc.NumbersResult(expected=list(expected), errored=True,
                                       notes="проверка не отработала: 402")

    monkeypatch.setattr(visual_qc, "numbers_visible", _broken)
    result = asyncio.run(visual_qc.numbers_shown_ok(b"\x00", ["299", "248"]))
    assert result.passed is False
    assert result.errored is True
    assert result.name == "numbers"


def test_numbers_ocr_gets_the_same_token_budget_as_other_checks() -> None:
    """128 токенов не хватало на JSON с двумя списками и русским `notes`."""
    import inspect

    from app import visual_qc
    src = inspect.getsource(visual_qc.numbers_visible)
    assert "_JSON_TOKENS" in src
    assert "_MAX_TOKENS * 2" not in src


def _png() -> bytes:
    """Настоящий крошечный PNG: `_small()` разбирает байты до вызова модели."""
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "black").save(buf, format="PNG")
    return buf.getvalue()


def test_face_check_errors_are_not_a_clean_frame(monkeypatch) -> None:
    """Сбой проверки лица — не «лица нет».

    Запрет заказчика на крупный план (ломает lip-sync, задача 62) стерегут
    единственные ворота: пропущенный тут кадр дальше на лицо никто не
    проверяет. Раньше при падении модели функция возвращала False — «ок».
    """
    import asyncio

    from app import visual_qc
    from app.agents import llm

    async def _boom(*a, **kw):
        raise RuntimeError("402 in_flight_budget_exhausted")

    monkeypatch.setattr(llm, "complete_with_images", _boom)
    result = asyncio.run(visual_qc.face_ok(_png()))
    assert result.passed is False
    assert result.errored is True
    assert result.name == "face"


def test_face_check_passes_when_no_close_up(monkeypatch) -> None:
    """Нет крупного плана — кадр годен, errored не выставлен."""
    import asyncio

    from app import visual_qc
    from app.agents import llm

    async def _no(*a, **kw):
        return "нет"

    monkeypatch.setattr(llm, "complete_with_images", _no)
    result = asyncio.run(visual_qc.face_ok(_png()))
    assert result.passed is True
    assert result.errored is False


# --- Параллельность проверок и Retry-After (28.09) --------------------------

def test_vlm_requests_are_capped() -> None:
    """Пачка проверок не должна упираться в in-flight-бюджет счёта.

    Замер 28.09: 2 кандидата × 6 проверок = 12 параллельных запросов →
    `402 in_flight_budget_exhausted` на годных кадрах.
    """
    from app.agents import llm
    from app.config import settings
    assert settings.vlm_max_parallel >= 1
    assert llm._IMAGES._value == settings.vlm_max_parallel
    import inspect
    assert "async with _IMAGES:" in inspect.getsource(llm.complete_with_images)


def test_retry_after_is_taken_from_the_server() -> None:
    """Сервер сказал «через 120 с» — ждём столько, а не свою лестницу 1-2-3."""
    from app.agents.llm import _RETRY_AFTER_CAP, _retry_after
    err = RuntimeError(
        "Error code: 402 - {'error': {'metadata': {'headers': "
        "{'Retry-After': '120'}}}}"
    )
    assert _retry_after(err) == 120.0
    assert _retry_after(RuntimeError("boom")) is None

    class _Resp:
        headers = {"retry-after": "7"}

    class _Exc(Exception):
        response = _Resp()

    assert _retry_after(_Exc("rate limited")) == 7.0
    huge = RuntimeError("{'Retry-After': '99999'}")
    assert _retry_after(huge) == _RETRY_AFTER_CAP


# --- Бренд и подлинность судят разное (28.09) -------------------------------

def test_brand_check_no_longer_judges_spelling() -> None:
    """Искажения написания — дело `jar_authentic`, у брендовой проверки свой вопрос.

    Обе проверки в `scene_reviewer_hard_fail` и обе весят 0.18, а судили одну и
    ту же этикетку: один дефект наказывался дважды (кадр 2 замера 28.09).
    """
    from app.visual_qc import _AUTH_QUESTION, _BRAND_QUESTION
    assert "название не читается" in _BRAND_QUESTION
    assert "проверка подлинности по эталону" in _BRAND_QUESTION
    assert "перевранное или латинское написание" in _AUTH_QUESTION


# --- Отказы по счёту и безымянный конкурент (29.09) -------------------------

def test_out_of_credits_is_not_retried() -> None:
    """«Нет денег» — не «подожди»: повтор тут только тратит время.

    Замер 29.09 при пустом счёте: `Prompt tokens limit exceeded: 2028 > 1694`
    повторялся трижды с паузой 120 с по `Retry-After`, кадр 3 занял 564 с
    вместо 94 и всё равно упал.
    """
    from app.agents.llm import _is_out_of_credits
    assert _is_out_of_credits(RuntimeError(
        "Error code: 402 - {'error': {'message': \"This request's maximum cost "
        "exceeds your available credits.\"}}"))
    assert _is_out_of_credits(RuntimeError(
        "Prompt tokens limit exceeded: 2028 > 1694"))
    assert _is_out_of_credits(RuntimeError("'limit_source': 'openrouter_credits'"))
    # Перегрузка по темпу — наоборот, лечится ожиданием.
    assert not _is_out_of_credits(RuntimeError("in_flight_budget_exhausted"))


def test_out_of_credits_raises_immediately(monkeypatch) -> None:
    """Из цикла повторов выходим сразу, без пауз."""
    import asyncio

    from app.agents import llm

    calls = {"n": 0}

    class _Boom(Exception):
        pass

    async def _create(**kwargs):
        calls["n"] += 1
        raise _Boom("Error code: 402 - Prompt tokens limit exceeded: 2028 > 1694")

    async def _no_sleep(_):
        raise AssertionError("при пустом счёте ждать нечего")

    monkeypatch.setattr(llm._client.chat.completions, "create", _create)
    monkeypatch.setattr(llm.asyncio, "sleep", _no_sleep)
    try:
        asyncio.run(llm.complete_with_images("q", [b"x"], max_tokens=64))
    except _Boom:
        pass
    else:  # pragma: no cover
        raise AssertionError("ошибка должна была всплыть наружу")
    assert calls["n"] == 1, "повторов быть не должно"


def test_authenticity_ignores_the_nameless_competitor_pack() -> None:
    """Безымянная банка конкурента в сплит-кадре — не брак.

    У брендовой проверки это исключение было с самого начала, у проверки
    подлинности — нет. Пока обе судили одну этикетку, это не всплывало; после
    разделения проверок кадр 2 замера 29.09 упал на «левая банка чужая,
    безымянная GENERIC TOBACCO».
    """
    from app.visual_qc import _AUTH_QUESTION
    assert "НАМЕРЕННО безымянная упаковка конкурента" in _AUTH_QUESTION
    assert "суди только НАШ предмет" in _AUTH_QUESTION


# --- Цифры в кадре: только вне товарных планов (29.09) ----------------------

def test_numbers_not_required_in_product_shots(monkeypatch) -> None:
    """Кадр не спрашивают за цифру, которую он рисовать не обязан.

    Было два слоя истории. 29.09: в товарном плане надписи запрещены — модель
    пишет на табличках по-английски и с ошибками рядом с нашей этикеткой, и
    кадры 2 и 6 падали на требовании, которое сценаристу запрещено выполнять.
    30.09: числа вообще ушли из кадра в слой поверх картинки
    (`app/montage/titles.py`), и пока `story_titles` включён, спрашивать кадр
    не за что вовсе.
    """
    import asyncio

    from app.agents import scene_reviewer

    called = {"numbers": 0}

    async def _ok(*a, **kw):
        return CheckResult(passed=True, comment="", model="mock")

    async def _numbers(*a, **kw):
        called["numbers"] += 1
        return CheckResult(passed=True, comment="", model="mock")

    for name in ("matches_speech", "brand_visible_ok", "atmosphere_ok",
                 "jar_authentic_ok", "quality_ok", "logic_ok"):
        monkeypatch.setattr(scene_reviewer, name, _ok)
    monkeypatch.setattr(scene_reviewer, "numbers_shown_ok", _numbers)

    speech = "Обойдётся в двести девяносто девять рублей сырья."

    # Слой надписей включён — цифру рисует код, кадр за неё не отвечает.
    asyncio.run(scene_reviewer.review_scene(
        b"\x00", speech=speech, visual_prompt="chalkboard", requires_brand=False))
    assert called["numbers"] == 0, "со слоем надписей цифра в кадре не нужна"

    # Слой выключен — возвращается прежнее поведение: вне товарного плана
    # цифра обязана быть в кадре, в товарном по-прежнему запрещена.
    monkeypatch.setattr(scene_reviewer.settings, "story_titles", False)
    asyncio.run(scene_reviewer.review_scene(
        b"\x00", speech=speech, visual_prompt="jar", requires_brand=True))
    assert called["numbers"] == 0, "в товарном плане надпись с цифрой запрещена"

    asyncio.run(scene_reviewer.review_scene(
        b"\x00", speech=speech, visual_prompt="chalkboard", requires_brand=False))
    assert called["numbers"] == 1, "без слоя надписей цифра обязана быть в кадре"


def test_story_prompt_forbids_numbers_drawn_inside_the_frame() -> None:
    """Сценарист больше не заказывает цифру в кадре — её рисует слой поверх.

    Правило живёт в `story.md`: именно этот промпт читает story-пайплайн,
    `illustrator.md` обслуживает аватарные сцены. Заказчик 30.09 назвал
    прежнюю подачу несовременной — «244000» от руки в блокноте, мел на доске.
    """
    from app.agents._utils import load_prompt
    prompt = load_prompt("story")
    assert "Цифры в кадре не пишем" in prompt
    assert "Не проси модель писать числа в кадре" in prompt
    assert "разводить банку и цифру по разным планам" in prompt
    assert "Ключевая цифра — написана в кадре" not in prompt


def test_matches_speech_judges_measurable_claims() -> None:
    """Измеримый довод в речи кадр обязан показывать.

    Заказчик 29.09 на готовом ролике: на 26–33 секундах коробки, а диктор в это
    время говорит «из килограмма выходит сорок три чаши» и «сто двадцать пять
    чаш». Проверка промолчала — она сверяла кадр с промптом, а коробки в
    промпте были: правило `_MANY` вырезало из него стопки чаш, оставив хвост
    фразы про коробки вокруг полки.
    """
    from app.visual_qc import (
        _MATCH_SPEECH_QUESTION, _MEASURABLE_STRICT, _MEASURABLE_WITH_TITLES,
    )
    # Правило живёт в двух редакциях и подставляется в вопрос при вызове.
    assert "{measurable}" in _MATCH_SPEECH_QUESTION
    assert "ИЗМЕРИМЫЙ довод" in _MEASURABLE_STRICT
    assert "две стопки" in _MEASURABLE_STRICT
    assert "коробки, полка, интерьер" in _MEASURABLE_STRICT
    # Со слоем надписей число рисует графика поверх кадра, и требовать его от
    # самого кадра нельзя — но противоречить доводу кадр по-прежнему не вправе.
    assert "НЕ обязан" in _MEASURABLE_WITH_TITLES
    assert "НЕ ПРОТИВОРЕЧИТ" in _MEASURABLE_WITH_TITLES
    # Смягчение для абстрактных кадров остаётся, но теперь с оговоркой.
    assert "речь в этом месте не приводит измеримый довод" in _MATCH_SPEECH_QUESTION
