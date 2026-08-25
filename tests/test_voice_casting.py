from __future__ import annotations

from app.pipelines.dialog import CHARACTERS, voice_of
from app.voices import CATALOG, cast, name_of, traits


def test_traits_read_age_and_gender_from_description():
    assert traits("мужчина за пятьдесят, седеющая борода") == ("male", "old", "middle", "neutral")
    assert traits("молодой парень, энергичный")[:2] == ("male", "young")
    assert traits("женщина лет сорока, управляющая")[0] == "female"


def test_southern_look_gets_a_southern_voice():
    """Заказчик выбрал владельцу говор под внешность героя в кадре."""
    southern = next(v for v in CATALOG if v.voice_id == cast(CHARACTERS["owner"]))
    assert southern.accent == "south"
    # А без южной внешности говор не навязывается.
    plain = next(v for v in CATALOG
                 if v.voice_id == cast("мужчина за пятьдесят, седая борода, спокойный"))
    assert plain.accent == "neutral"


def test_years_in_text_beat_the_words():
    assert traits("мужчина, 25 лет")[1] == "young"
    assert traits("мужчина, 55 лет")[1] == "old"


def test_bearded_older_man_gets_a_mature_russian_voice():
    """Жалоба заказчика была именно про это: голос не совпадал с типажом."""
    voice_id = cast(CHARACTERS["owner"])
    picked = next(v for v in CATALOG if v.voice_id == voice_id)
    assert picked.russian and picked.gender == "male" and picked.age == "old"


def test_young_and_old_heroes_do_not_share_a_voice():
    owner = voice_of("owner")
    manager = voice_of("manager")
    assert owner != manager, (name_of(owner), name_of(manager))


def test_env_override_wins():
    assert cast(CHARACTERS["owner"], override="VOICE-FROM-ENV") == "VOICE-FROM-ENV"


def test_avoid_shifts_to_the_next_best_voice():
    first = cast(CHARACTERS["manager"])
    second = cast(CHARACTERS["manager"], avoid=first)
    assert second != first
