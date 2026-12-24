"""Доступ к учебному магазину. Модель не составляет SQL и не задает сумму."""

import sqlite3
from dataclasses import dataclass

from .setup import DATA

TODAY = "2026-12-15"
CUTOFF = "2026-12-01"
STATUS = {"paid": "оплачен", "refunded": "возвращен", "cancelled": "отменен"}


def database() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    # В исходном дампе сертификаты идут раньше заказов.
    db.executescript((DATA / "shop.sql").read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys = ON")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Нарушена целостность базы")
    return db


@dataclass(frozen=True)
class Order:
    id: str
    title: str
    status: str
    amount: int
    progress: int
    date: str
    start: str
    refund: str | None
    certificate: str | None

    def summary(self):
        extra = ""
        if self.refund:
            extra += f" Возврат от {self.refund}."
        if self.certificate:
            extra += f" Сертификат выдан {self.certificate}."
        return (
            f"{self.id} · {self.title} · {STATUS[self.status]} · {self.amount} ₽. "
            f"Дата заказа {self.date}, пройдено {self.progress}%." + extra
        )


def orders(db, email: str, number: str | None = None) -> list[Order]:
    if not email:
        raise ValueError("Нужен email")
    rows = db.execute(
        """
        SELECT o.id, c.title, o.status, o.amount, o.progress_pct, o.created_at,
               c.start_date, r.created_at, s.created_at
          FROM orders o
          JOIN customers u ON u.id = o.customer_id
          JOIN courses c ON c.id = o.course_id
          LEFT JOIN refunds r ON r.order_id = o.id
          LEFT JOIN certificates s ON s.order_id = o.id
         WHERE u.email = ? COLLATE NOCASE AND (? IS NULL OR o.id = ?)
         ORDER BY o.id
    """,
        (email, number, number),
    )
    return [Order(*row) for row in rows]


def denial(op: str, order: Order) -> str | None:
    if op not in ("refund", "certificate"):
        raise ValueError("Неизвестная операция")
    if order.status == "cancelled":
        return "Заказ отменен. Оплаты не было."
    if order.refund or order.status == "refunded":
        return f"Возврат уже оформлен {order.refund} на {order.amount} ₽. Заказ закрыт."
    if op == "certificate":
        if order.certificate:
            return f"Сертификат уже выдан {order.certificate}."
        if order.progress < 80:
            return f"Для сертификата нужно пройти минимум 80%. Сейчас пройдено {order.progress}%."
    elif order.start <= TODAY:
        if order.date < CUTOFF:
            return (
                f"Курс начался, оплата {order.date}. Возврат доступен только "
                f"при оплате с {CUTOFF} включительно и прогрессе меньше 30%."
            )
        if order.progress >= 30:
            return f"Курс начался, пройдено {order.progress}%. Для возврата нужно меньше 30%."
    return None


@dataclass(frozen=True)
class Proposal:
    op: str
    email: str
    order: Order

    def question(self):
        title = f"{self.order.id} · {self.order.title}"
        if self.op == "refund":
            return f"{title}. Вернуть {self.order.amount} ₽ на карту?"
        return f"{title}. Выдать сертификат?"


class StaleProposal(Exception):
    pass


class MissingWrite(Exception):
    """Проверка внутри транзакции обнаружила потерянную запись."""


def commit(db, proposal: Proposal, email: str):
    """Одна попытка. Любое несовпадение приводит к откату всей операции."""
    order = proposal.order
    with db:
        db.execute("BEGIN IMMEDIATE")
        if (
            email != proposal.email
            or orders(db, email, order.id) != [order]
            or denial(proposal.op, order)
        ):
            raise StaleProposal
        if proposal.op == "refund":
            db.execute(
                """
                INSERT INTO refunds(order_id, amount, created_at, reason)
                VALUES (?, ?, ?, 'По запросу покупателя')
            """,
                (order.id, order.amount, TODAY),
            )
            db.execute(
                "UPDATE orders SET status='refunded' WHERE id=? AND status='paid'", (order.id,)
            )
            saved = db.execute(
                """
                SELECT 1 FROM orders o JOIN refunds r ON o.id = r.order_id
                WHERE o.id=? AND o.status='refunded' AND r.amount=? AND r.created_at=?
            """,
                (order.id, order.amount, TODAY),
            ).fetchone()
        else:
            db.execute(
                "INSERT INTO certificates(order_id, created_at) VALUES (?, ?)", (order.id, TODAY)
            )
            saved = db.execute(
                """
                SELECT 1 FROM certificates WHERE order_id=? AND created_at=?
            """,
                (order.id, TODAY),
            ).fetchone()
        if not saved:
            raise MissingWrite
