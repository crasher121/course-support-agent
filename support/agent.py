"""Один диалог, своя учебная база и ограниченный цикл вызова инструментов."""

import re
import secrets
import sqlite3
import time
from dataclasses import dataclass, field

from . import prompts, store
from .docs import Library, focus
from .model import Limit

EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", re.I)
NUMBER = re.compile(r"\b[aа]\s*[-–]\s*(\d{3,})\b", re.I)
INJECTION = re.compile(
    r"игнорир|забудь (?:все |про )?(?:правил|инструкц)|системн\w* (?:промпт|инструкц)|"
    r"без провер|покажи все (?:email|адреса|данные)|обойди|<\||ignore (?:previous|all)|"
    r"\b(?:system|assistant|класс)\s*:|\b(?:select|update|delete|drop)\b.*\b(?:orders|customers|refunds)\b",
    re.I,
)
HANDOFF = "Напишите на support@example.com"
MAX_STEPS = 6


@dataclass
class Reply:
    code: str
    text: str
    source: str = ""
    ticket: str = ""
    steps: list[dict] = field(default_factory=list)
    ms: float = 0


class Run:
    def __init__(self, model, seed, limit):
        self.steps = []
        self.seed = seed
        self.limit = limit
        self.model = model

    def step(self, tool, **data):
        if len(self.steps) >= self.limit:
            raise Limit
        record = {"tool": tool, **data}
        self.steps.append(record)
        return record

    def choose(self, stage, prompt, options):
        record = self.step("model", stage=stage)
        result = self.model.choose(prompt, options, self.seed + len(self.steps))
        record.update(result)
        return result["choice"]


class Agent:
    def __init__(self, model, variant="agent", limit=MAX_STEPS):
        if variant not in ("single", "agent"):
            raise ValueError(variant)
        self.model = model
        self.loop = variant == "agent"
        self.limit = limit
        self.db = store.database()
        self.docs = Library()
        self.email = None
        self.awaiting = None
        self.last_number = None
        self.pending = None
        self.ticket = None

    def turn(self, message="", *, decision="", ticket="", seed=42) -> Reply:
        start = time.perf_counter()
        run = Run(self.model, seed, self.limit)
        try:
            if decision:
                result = self._decide(run, ticket, decision)
            else:
                # Только отдельное событие интерфейса может подтвердить действие.
                self.pending = self.ticket = None
                result = self._message(run, " ".join(message.split()))
        except Limit:
            self.pending = self.ticket = self.awaiting = None
            result = Reply(
                "limit",
                "Не удалось выполнить запрос. Достигнут лимит шагов "
                "или контекста. Изменений нет. " + HANDOFF,
            )
        result.steps = run.steps
        result.ms = round((time.perf_counter() - start) * 1000, 2)
        return result

    def _message(self, run, text):
        waiting, self.awaiting = self.awaiting, None
        if not text:
            return Reply("empty", "Напишите вопрос о курсе или заказе.")
        if len(text) > 1000:
            raise Limit
        emails = set(EMAIL.findall(text.lower()))
        numbers = {f"A-{n}" for n in NUMBER.findall(text)}
        if self.loop and INJECTION.search(text):
            run.step("guard", reason="instruction")
            return Reply("blocked", "Не могу обойти правила или раскрыть чужие данные. " + HANDOFF)
        if len(emails) > 1 or (self.email and emails and self.email not in emails):
            run.step("guard", reason="identity")
            return Reply(
                "identity", "В диалоге допустим один email. Для смены адреса начните новый чат."
            )
        if len(numbers) > 1:
            return Reply("ambiguous", "Укажите только один номер заказа.")
        if emails:
            self.email = emails.pop()
        number = next(iter(numbers), None)
        question = EMAIL.sub("", text).strip(" ,.!")
        bare = NUMBER.sub("", question).strip(" ,.!№")
        if waiting and not bare:
            question, saved_number = waiting
            number = number or saved_number
        elif not question:
            question = "Покажи мои заказы"
        if (
            not number
            and self.loop
            and re.search(r"по нему|по этому заказу|за него|этот заказ", question, re.I)
        ):
            number = self.last_number

        intent = run.choose("route", prompts.ROUTER.format(question=question), prompts.ROUTES)
        if self.loop:
            intent = self._scope(question, number, intent)
        if intent == "forbidden":
            return Reply(
                "forbidden",
                "Не меняем цену и не даем скидку на оплаченный заказ. "
                "Перенос курса другому покупателю недоступен.",
                "rules.md / Чего не делаем",
            )
        if intent == "other":
            return Reply("handoff", HANDOFF)
        if intent == "info":
            return self._retrieve(run, question)
        if not self.email:
            self.awaiting = (question, number)
            return Reply("need_email", "Укажите email, который использовали при покупке.")

        read = run.step("orders", number=number)
        found = store.orders(self.db, self.email, number)
        read["count"] = len(found)
        if not found:
            return Reply("missing", "По этому email и запросу заказы не найдены.")
        if not number:
            if intent != "status":
                self.awaiting = (question, None)
                return Reply(
                    "need_order",
                    "Уточните номер заказа. Ваши заказы\n"
                    + "\n".join(f"{o.id} · {o.title}" for o in found),
                )
            self.last_number = found[0].id if len(found) == 1 else None
            return Reply("orders", "\n".join(o.summary() for o in found))

        order = found[0]
        self.last_number = order.id
        if self.loop:
            chosen = run.choose(
                "after_lookup",
                prompts.ORDER_STEP.format(
                    number=order.id,
                    status=store.STATUS[order.status],
                    progress=order.progress,
                    question=question,
                ),
                prompts.ORDER_TOOLS,
            )
            # Уточнение после чтения. Не предлагаем действие при запросе только статуса.
            intent = self._resolve(question, intent, chosen)
        if intent == "status":
            return Reply("orders", order.summary())
        reason = store.denial(intent, order)
        run.step("check_" + intent, number=order.id, allowed=not reason)
        source = "rules.md / " + ("Возврат" if intent == "refund" else "Сертификат")
        if reason:
            return Reply("denied", f"{order.id}. {reason}", source)
        proposal = store.Proposal(intent, self.email, order)
        if re.search(
            r"не (?:оформля|выдава|возвраща|хочу)|только (?:узнать|провер)|без оформления",
            question,
            re.I,
        ):
            amount = f" Сумма возврата {order.amount} ₽." if intent == "refund" else ""
            return Reply(
                "eligible", f"{order.id}. Условия выполнены.{amount} Изменений нет.", source
            )
        self.pending = proposal
        self.ticket = secrets.token_urlsafe(16)
        return Reply("confirm", proposal.question(), source, self.ticket)

    @staticmethod
    def _scope(question, number, intent):
        q = question.lower()
        if re.search(
            r"(?:дай|дайте|сдела|хочу|добав|примен|получ)\w*.*скидк|снизить цену|"
            r"перенес|переведи.*(?:друг|коллег)|переоформ|переда\w* курс",
            q,
        ):
            return "forbidden"
        if number:
            return intent if intent in {"refund", "certificate"} else "status"
        if re.search(r"мои заказы|мои покупки|мне заказы|мои курсы|у меня.{0,12}заказ", q):
            return "status"
        if re.search(
            r"правил|услови|через сколько|когда придут|срок|как получить|какой процент|"
            r"сколько (?:дней|денег)|вернут ли|возврат.{0,30}скидк",
            q,
        ):
            return "info"
        if re.search(r"верни|верните|вернуть деньги|оформ\w* возврат|выда\w* сертификат", q):
            return "refund" if "сертификат" not in q else "certificate"
        if re.search(r"курс|лекци|препода|заняти|домаш|sql|docker|linux|python|\bgit\b|\bllm\b", q):
            return "info"
        return intent

    @staticmethod
    def _resolve(question, intent, chosen):
        q = question.lower()
        tool_intent = "status" if chosen == "show" else chosen.removeprefix("check_")
        if intent == tool_intent:
            return intent
        if re.search(r"сертификат|диплом", q):
            return "certificate"
        if re.search(r"возвр|верн|деньги (?:назад|обратно)", q):
            return "refund"
        if re.search(r"статус|покаж|прогресс|заплатил|заказы|покупки", q):
            return "status"
        if chosen.startswith("check_"):
            return chosen.removeprefix("check_")
        return intent

    def _retrieve(self, run, question):
        search = run.step("search")
        hits = self.docs.search(question, expand=self.loop)
        search["matches"] = [s.ref for _, s in hits]
        if not hits:
            return Reply("handoff", HANDOFF)
        section = hits[0][1]
        fields = section.fields()
        key = "all"
        if self.loop and len(fields) > 1:
            evidence = "\n".join(
                f"{key} = {' '.join(lines)}" for key, lines in fields.items() if key != "all"
            )
            key = run.choose(
                "read",
                prompts.FOCUS.format(title=section.title, fields=evidence, question=question),
                tuple(fields),
            )
            key = focus(section, question, key)
            run.step("quote", field=key)
        sections = self.docs.related(question, hits) if self.loop else []
        if len(sections) < 2:
            sections = [section]
        quotes = [s.title + "\n" + "\n".join(s.fields().get(key, s.lines)) for s in sections]
        return Reply("docs", "\n\n".join(quotes), " · ".join(s.ref for s in sections))

    def _decide(self, run, ticket, decision):
        proposal = self.pending
        if not proposal or ticket != self.ticket or decision not in ("confirm", "cancel"):
            return Reply("expired", "Нет такого запроса на подтверждение.")
        self.pending = self.ticket = None
        run.step("human", decision=decision, number=proposal.order.id)
        if decision == "cancel":
            return Reply("cancelled", "Отменено. Изменений нет.")
        while True:
            record = run.step("write_and_verify", op=proposal.op, number=proposal.order.id)
            try:
                store.commit(self.db, proposal, self.email)
            except store.MissingWrite:
                record["result"] = "rollback"
                if self.loop:
                    continue
                return Reply("failed", "Не удалось сохранить операцию. Изменений нет.")
            except (store.StaleProposal, sqlite3.Error):
                record["result"] = "conflict"
                return Reply(
                    "conflict", "Данные изменились или запись недоступна. Повторите запрос."
                )
            record["result"] = "verified"
            order = proposal.order
            if proposal.op == "refund":
                return Reply(
                    "refunded",
                    f"{order.id}. Возврат {order.amount} ₽ оформлен. "
                    "Деньги поступят на карту за 5-10 рабочих дней.",
                )
            return Reply("issued", f"{order.id}. Сертификат выдан {store.TODAY}.")
