# Данные для расстановки ударений

Использует `app/stress.py` перед синтезом речи (ElevenLabs понимает метку
U+0301 после ударной гласной).

## Файлы

- `stress_ru.tsv.gz` — 526 тыс. словоформ с ударениями: `форма<TAB>форма с
  меткой`. Собран из дампа словаря [OpenRussian.org](https://openrussian.org)
  ([github.com/Badestrand/russian-dictionary](https://github.com/Badestrand/russian-dictionary)),
  лицензия данных **CC BY-SA 4.0**. Словоформы с двумя возможными ударениями
  (омографы) намеренно исключены на этапе сборки.
- `omographs_ru.tsv` — те самые 6 тыс. омографов (`форма<TAB>вариант1|вариант2`).
  Справочный файл: по нему удобно смотреть, какое слово не размечается
  автоматически и почему. Контекстные правила для пойманных на приёмке
  омографов живут в коде: `_OMOGRAPH_RULES` в `app/stress.py`.
- `stress_extra.tsv` — ручное дополнение: предметный жаргон (маржа, забивка)
  и заимствования, которых в OpenRussian нет. Правится руками.

## Пересборка словаря

```bash
mkdir -p /tmp/rusdict && cd /tmp/rusdict
for f in nouns verbs adjectives others; do
  curl -O "https://cdn.jsdelivr.net/gh/Badestrand/russian-dictionary@master/$f.csv"
done
cd - && python scripts/build_stress_dict.py --src /tmp/rusdict
```

Сырой дамп (23 МБ) в репозиторий не кладём — только результат сборки.
