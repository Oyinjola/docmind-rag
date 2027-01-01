"""A hard monthly limit on what DocMind can spend at OpenAI.

See this month's spending with:  python -m docmind.budget
"""

import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from decimal import Decimal, InvalidOperation

import openai
import psycopg

DEFAULT_MONTHLY_USD = "5"

# US dollars per million tokens: (input, output). Checked December 30, 2026.
# gpt-6-luna is deliberately high: OpenAI's pages gave $0.10 to $0.20 for input
# ($0.25 allows for its cache fee) and $0.50 to $1.00 for output. Guessing high
# means the limit is reached early, never late.
PRICES = {
    "gpt-6-luna": (Decimal("0.25"), Decimal("1.00")),
    "text-embedding-3-small": (Decimal("0.02"), Decimal("0")),
}

_LOCK = 715_2027  # any fixed number; stops two calls claiming the same last cents
_THIS_MONTH = "created_at >= date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"


class BudgetError(Exception):
    """The call would go over the limit, so it wasn't made. Written for the user."""


class Budget:
    def __init__(self, connect: Callable[[], AbstractContextManager[psycopg.Connection]],
                 monthly_usd: Decimal):
        self._connect = connect
        self.monthly_usd = monthly_usd

    @contextmanager
    def spend(self, model: str, max_input: int, max_output: int = 0
              ) -> Iterator[Callable[[int, int], None]]:
        """Wrap one OpenAI call. Refuses it if its highest possible cost doesn't fit
        in what's left. Call the function it gives you with the tokens really used.

        If we never find out what a call cost, the highest cost stays counted.
        """
        with self._connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
            highest = cost(model, max_input, max_output)
            if self._spent(conn) + highest > self.monthly_usd:
                raise BudgetError("DocMind has reached its spending limit for this month,"
                                  " so it can't answer more questions until next month.")
            usage_id = conn.execute(
                "INSERT INTO api_usage (model, cost_usd) VALUES (%s, %s) RETURNING id",
                (model, highest)).fetchone()["id"]

        def used(input_tokens: int, output_tokens: int = 0) -> None:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE api_usage SET input_tokens = %s, output_tokens = %s, cost_usd = %s"
                    " WHERE id = %s",
                    (input_tokens, output_tokens, cost(model, input_tokens, output_tokens),
                     usage_id))

        try:
            yield used
        except openai.APIStatusError as e:
            if 400 <= e.status_code < 500:  # refused before doing any work, so free
                used(0)
            raise

    def spent(self) -> Decimal:
        with self._connect() as conn:
            return self._spent(conn)

    @staticmethod
    def _spent(conn) -> Decimal:
        return conn.execute(f"SELECT coalesce(sum(cost_usd), 0) AS total FROM api_usage"
                            f" WHERE {_THIS_MONTH}").fetchone()["total"]


def cost(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    if model not in PRICES:
        raise BudgetError(f"DocMind doesn't know the price of {model}, so it can't limit"
                          " spending on it. Add it to PRICES in docmind/budget.py.")
    input_price, output_price = PRICES[model]
    return (input_tokens * input_price + output_tokens * output_price) / 1_000_000


def monthly_limit() -> Decimal:
    value = os.getenv("MONTHLY_BUDGET_USD") or DEFAULT_MONTHLY_USD
    try:
        limit = Decimal(value)
    except InvalidOperation:
        limit = Decimal(-1)
    if not limit.is_finite() or limit < 0:
        raise RuntimeError(f"MONTHLY_BUDGET_USD must be a number like 5, not {value!r}.")
    return limit


if __name__ == "__main__":
    from docmind import db

    db.database_url()  # loads .env
    budget = Budget(db.connect, monthly_limit())
    print(f"Spent this month: ${budget.spent():.4f} of ${budget.monthly_usd:.2f}")
