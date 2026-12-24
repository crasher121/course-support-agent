"""Небольшой лексический индекс разделов Markdown, с указанием источника."""

import math
import re
from collections import Counter
from dataclasses import dataclass

from .setup import DATA

STOP = set(
    """
    как мне что это про для где кто чем еще мой мои есть весь можно какая какие когда сколько какой
    сегодня один ваше может быть хочу нужна какие курс курсы курса курсе курсов обучение
    на по до от не во за со из вы при ли если об или бы да уже узнать
    этого там без
""".split()
)
# Словарь терминов поиска, без цен, дат и других ответов.
EXPAND = {
    r"возвр|верн|деньг|на карт": "возврат",
    r"сертиф": "сертификат",
    r"запис|дедлайн|домаш|длится|лекци": "устроены",
    r"скидк|перен|переда": "скидку переносим",
    r"почт|email": "email покупателя",
    r"агент|\brag\b": "агентов",
    r"кубер|докер|k8s": "docker kubernetes",
    r"\bml\b|машинн": "машинное",
    r"питон|пайтон": "python",
    r"линукс": "linux",
    r"статист": "статистика",
    r"продвин": "продвинутый",
}


def terms(text):
    words = re.findall(r"[a-zа-я0-9]+", text.lower().replace("ё", "е"))
    return {w[:5] for w in words if len(w) > 1 and w not in STOP}


@dataclass(frozen=True)
class Section:
    source: str
    title: str
    lines: tuple[str, ...]

    @property
    def ref(self):
        return f"{self.source} / {self.title}"

    def fields(self):
        if self.source == "rules.md" or self.title.startswith("Как устроены"):
            return {"all": self.lines}
        fields = {}
        for line in self.lines:
            key = next(
                (
                    name
                    for prefix, name in (
                        ("Старт", "dates"),
                        ("Цена", "price"),
                        ("Преподаватель", "teacher"),
                        ("Для кого", "level"),
                        ("Нужно заранее", "level"),
                        ("Программа", "program"),
                    )
                    if line.startswith(prefix)
                ),
                "details",
            )
            fields.setdefault(key, []).append(line)
        return {**fields, "all": self.lines}


class Library:
    def __init__(self):
        self.sections = []
        self.index = []
        counts = Counter()
        for source in ("rules.md", "courses.md"):
            md = (DATA / source).read_text(encoding="utf-8")
            for part in re.split(r"^## ", md, flags=re.M)[1:]:
                title, *body = part.splitlines()
                lines = tuple(line[2:] for line in body if line.startswith("- "))
                self.sections.append(Section(source, title, lines))
                title_words, words = terms(title), terms(part)
                self.index.append((title_words, words))
                counts.update(words)
        self.idf = {w: math.log(1 + len(self.sections) / df) for w, df in counts.items()}

    def related(self, question, hits):
        """При сравнении берем только явно названные курсы."""
        if not re.search(r"сравни|дешевле|дороже|разниц|кажд", question, re.I):
            return []
        query = terms(question)
        return [s for _, s in hits if "price" in s.fields() and query & terms(s.title)]

    def search(self, question, expand=True):
        query = terms(question)
        if expand:
            for pattern, extra in EXPAND.items():
                if re.search(pattern, question, re.I):
                    query.update(terms(extra))
        scored = []
        for section, (title, words) in zip(self.sections, self.index, strict=True):
            score = sum(
                self.idf[word] * (5 if word in title else 1) for word in sorted(query & words)
            )
            if score:
                scored.append((score, section))
        return sorted(scored, key=lambda x: -x[0])[:3]


def focus(section, question, predicted):
    """Сверяем выбор модели с прямым совпадением в тексте карточки."""
    attrs = section.fields()
    query = terms(question) - terms(section.title)
    if re.search(r"нагруз|часов|цен[ауые]|стоит", question, re.I):
        query.add("цена")
    if re.search(r"препода|читает|вед[её]т", question, re.I):
        query.add("препо")
    if re.search(r"надо знать|нужно знать|требован|заранее", question, re.I):
        query.add("заран")
    if re.search(r"старт|начина|начнет|законч|оконч", question, re.I):
        query.add("старт")
    if re.search(r"видеокарт|\bgpu\b", question, re.I):
        query.add("видео")
    if re.search(r"расскажи|весь курс|подробно", question, re.I):
        return "all"
    scores = {
        key: len(query & terms(" ".join(lines))) for key, lines in attrs.items() if key != "all"
    }
    best = max(scores.values())
    winners = [k for k, score in scores.items() if score == best]
    if best and len(winners) == 1:
        return winners[0]
    return predicted
