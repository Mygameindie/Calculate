"""Declarative description of every record type.

The same specification drives validation, the GUI forms and tables, and
CSV/XLSX/JSON import/export, so a field added here is handled everywhere.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

ACCOUNT_TYPES = ("bank", "cash", "credit_card", "e_wallet", "investment", "loan",
                 "online_service", "other")
TX_KINDS = ("income", "expense", "transfer")
CATEGORY_KINDS = ("income", "expense")
CYCLES = ("weekly", "monthly", "quarterly", "yearly")
BUDGET_PERIODS = ("monthly", "yearly")
ASSET_KINDS = ("asset", "liability")
REPORT_PERIODS = ("daily", "monthly", "yearly")
REPORT_FORMATS = ("csv", "xlsx", "json")


@dataclass(frozen=True)
class Field:
    name: str
    kind: str  # text longtext int money date bool choice ref currency tags rate
    required: bool = False
    choices: tuple = ()
    ref: str | None = None
    currency_from: str | None = None
    default: Any = None
    editable: bool = True
    inline: bool = True
    export: bool = True
    allow_negative: bool = False
    min_value: int | None = None
    max_value: int | None = None

    @property
    def io_name(self) -> str:
        """Name used in import/export files and high-level APIs."""
        if self.kind == "money" and self.name.endswith("_minor"):
            return self.name[: -len("_minor")]
        if self.kind == "ref" and self.name.endswith("_id"):
            return self.name[: -len("_id")]
        return self.name

    @property
    def label_key(self) -> str:
        return f"f_{self.io_name}"


@dataclass(frozen=True)
class Entity:
    name: str
    fields: tuple[Field, ...]
    display: str
    scope: str
    search: tuple[str, ...] = ()
    order: str = "id DESC"
    natural_key: str | None = None
    extra_columns: tuple[str, ...] = field(default_factory=tuple)

    def f(self, name: str) -> Field:
        for fl in self.fields:
            if fl.name == name or fl.io_name == name:
                return fl
        raise KeyError(name)

    @property
    def label_key(self) -> str:
        return f"ent_{self.name}"


E = Entity
F = Field

ENTITIES: dict[str, Entity] = {}


def _reg(e: Entity) -> Entity:
    ENTITIES[e.name] = e
    return e


_reg(E("currencies", (
    F("code", "text", required=True),
    F("name", "text", required=True),
    F("symbol", "text"),
    F("decimals", "int", required=True, default=2, min_value=0, max_value=8),
    F("approval_threshold_minor", "money", currency_from="code"),
    F("active", "bool", default=True),
), display="code", scope="settings", search=("code", "name"), order="code",
    natural_key="code"))

_reg(E("exchange_rates", (
    F("from_currency", "currency", required=True),
    F("to_currency", "currency", required=True),
    F("rate", "rate", required=True),
    F("as_of", "date", required=True),
    F("notes", "text"),
), display="rate", scope="settings", search=("from_currency", "to_currency", "notes"),
    order="as_of DESC, id DESC"))

_reg(E("accounts", (
    F("name", "text", required=True),
    F("type", "choice", required=True, choices=ACCOUNT_TYPES, default="bank"),
    F("group_name", "text"),
    F("currency", "currency", required=True, default="THB"),
    F("opening_balance_minor", "money", currency_from="currency", allow_negative=True,
      default=0),
    F("institution", "text"),
    F("account_number", "text"),
    F("external_id", "text"),
    F("tags", "tags"),
    F("notes", "longtext", inline=False),
    F("archived", "bool", default=False),
    F("reported_balance_minor", "money", currency_from="currency", allow_negative=True,
      editable=False),
    F("reported_at", "text", editable=False),
), display="name", scope="accounts",
    search=("name", "group_name", "institution", "account_number", "tags", "notes",
            "external_id"),
    order="archived, group_name, name", extra_columns=("balance",)))

_reg(E("categories", (
    F("name", "text", required=True),
    F("kind", "choice", required=True, choices=CATEGORY_KINDS, default="expense"),
    F("archived", "bool", default=False),
), display="name", scope="accounts", search=("name",), order="kind, name"))

_reg(E("credentials", (
    F("label", "text", required=True),
    F("account_id", "ref", ref="accounts"),
    F("username", "text"),
    F("url", "text"),
    F("api_reference", "text"),
    F("notes", "longtext", inline=False),
    F("has_secret", "bool", editable=False, export=True, default=False),
), display="label", scope="credentials",
    search=("label", "username", "url", "api_reference", "notes"), order="label"))

_reg(E("transactions", (
    F("kind", "choice", required=True, choices=TX_KINDS, default="expense",
      inline=False),
    F("date", "date", required=True),
    F("account_id", "ref", ref="accounts", required=True, inline=False),
    F("amount_minor", "money", required=True, currency_from="account_id"),
    F("currency", "currency", editable=False),
    F("category_id", "ref", ref="categories"),
    F("to_account_id", "ref", ref="accounts", inline=False),
    F("to_amount_minor", "money", currency_from="to_account_id", inline=False),
    F("to_currency", "currency", editable=False),
    F("payee", "text"),
    F("description", "text"),
    F("reference", "text"),
    F("tags", "tags"),
    F("external_id", "text"),
    F("subscription_id", "ref", ref="subscriptions", editable=False),
), display="description", scope="transactions",
    search=("payee", "description", "reference", "tags", "external_id"),
    order="date DESC, id DESC"))

_reg(E("budgets", (
    F("name", "text", required=True),
    F("category_id", "ref", ref="categories"),
    F("currency", "currency", required=True, default="THB"),
    F("period", "choice", required=True, choices=BUDGET_PERIODS, default="monthly"),
    F("amount_minor", "money", required=True, currency_from="currency"),
    F("alert_percent", "int", default=80, min_value=1, max_value=100),
    F("active", "bool", default=True),
    F("notes", "longtext", inline=False),
), display="name", scope="budgets", search=("name", "notes"), order="name",
    extra_columns=("spent", "remaining", "used_percent", "status")))

_reg(E("subscriptions", (
    F("name", "text", required=True),
    F("vendor", "text"),
    F("amount_minor", "money", required=True, currency_from="currency"),
    F("currency", "currency", required=True, default="THB"),
    F("cycle", "choice", required=True, choices=CYCLES, default="monthly"),
    F("next_renewal", "date", required=True),
    F("account_id", "ref", ref="accounts"),
    F("category_id", "ref", ref="categories"),
    F("remind_days", "int", default=3, min_value=0, max_value=365),
    F("active", "bool", default=True),
    F("notes", "longtext", inline=False),
), display="name", scope="subscriptions", search=("name", "vendor", "notes"),
    order="active DESC, next_renewal"))

_reg(E("assets", (
    F("kind", "choice", required=True, choices=ASSET_KINDS, default="asset"),
    F("name", "text", required=True),
    F("category", "text"),
    F("value_minor", "money", required=True, currency_from="currency"),
    F("currency", "currency", required=True, default="THB"),
    F("acquired_date", "date"),
    F("notes", "longtext", inline=False),
), display="name", scope="assets", search=("name", "category", "notes"),
    order="kind, name"))

_reg(E("report_schedules", (
    F("name", "text", required=True),
    F("period", "choice", required=True, choices=REPORT_PERIODS, default="monthly"),
    F("format", "choice", required=True, choices=REPORT_FORMATS, default="xlsx"),
    F("output_dir", "text"),
    F("next_run", "date", required=True),
    F("active", "bool", default=True),
    F("last_run", "text", editable=False),
    F("last_file", "text", editable=False),
), display="name", scope="reports", search=("name",), order="next_run"))

# Entities that can be imported/exported as whole files, in dependency order.
IO_ENTITIES = ("currencies", "exchange_rates", "accounts", "categories", "subscriptions",
               "transactions", "budgets", "assets", "credentials")
