import json
import sqlite3
from datetime import date

import pytest

from accountmanager.errors import AppError, NotFound, ValidationError
from accountmanager.ledger import Ledger
from conftest import cat


def test_seed_defaults(ledger):
    codes = set(ledger.currency_map())
    assert {"THB", "USD", "JPY"} <= codes
    assert ledger.get_setting("language") == "th"
    assert ledger.list("categories", filters={"kind": "income"})
    assert ledger.list("transactions") == []  # no fake records
    assert ledger.list("accounts") == []


def test_account_crud_and_search(ledger):
    aid = ledger.create("accounts", {"name": "Savings", "type": "bank", "currency": "thb",
                                     "group_name": "Family", "tags": "a, b, a",
                                     "opening_balance": "10.50"})
    acc = ledger.get("accounts", aid)
    assert acc["currency"] == "THB" and acc["tags"] == "a,b"
    assert acc["opening_balance_minor"] == 1050 and acc["balance"] == 1050
    ledger.update("accounts", aid, {"name": "Savings 2", "archived": "yes"})
    assert ledger.get("accounts", aid)["archived"] == 1
    assert [a["id"] for a in ledger.list("accounts", search="Family")] == [aid]
    assert ledger.list("accounts", filters={"archived": False}) == []
    ledger.delete("accounts", aid)
    with pytest.raises(NotFound):
        ledger.get("accounts", aid)


@pytest.mark.parametrize("data,key", [
    ({"type": "bank", "currency": "THB"}, "err_required"),
    ({"name": "x", "type": "spaceship", "currency": "THB"}, "err_choice_invalid"),
    ({"name": "x", "type": "bank", "currency": "XXX"}, "err_currency_unknown"),
    ({"name": "x", "type": "bank", "currency": "THB", "opening_balance": "1.234"},
     "err_amount_precision"),
    ({"name": "x", "type": "bank", "currency": "THB", "bogus": 1}, "err_field_unknown"),
])
def test_validation_messages(ledger, data, key):
    with pytest.raises(AppError) as e:
        ledger.create("accounts", data)
    assert e.value.key == key
    assert e.value.message("th") and e.value.message("en")


def test_balances_and_per_currency_summary(ledger, thb_account, usd_account):
    inc, exp = cat(ledger, "income"), cat(ledger, "expense")
    ledger.create("transactions", {"kind": "income", "date": "2026-01-05",
                                   "account_id": thb_account, "amount": "5000",
                                   "category_id": inc})
    ledger.create("transactions", {"kind": "expense", "date": "2026-01-06",
                                   "account": "Main THB", "amount": "0.10", "category_id": exp})
    ledger.create("transactions", {"kind": "expense", "date": "2026-01-06",
                                   "account_id": thb_account, "amount": "0.20"})
    # cross-currency transfer requires the explicitly received amount
    with pytest.raises(AppError) as e:
        ledger.create("transactions", {"kind": "transfer", "date": "2026-01-07",
                                       "account_id": thb_account, "to_account_id": usd_account,
                                       "amount": "355"})
    assert e.value.key == "err_transfer_needs_conversion"
    ledger.create("transactions", {"kind": "transfer", "date": "2026-01-07",
                                   "account_id": thb_account, "to_account_id": usd_account,
                                   "amount": "355", "to_amount": "10.00"})
    bal = ledger.account_balances()
    assert bal[thb_account] == 100000 + 500000 - 10 - 20 - 35500
    assert bal[usd_account] == 5025 + 1000
    s = ledger.summary("2026-01-01", "2026-01-31")["currencies"]
    assert s["THB"]["income"] == 500000 and s["THB"]["expense"] == 30
    assert s["THB"]["net"] == 499970
    assert s["USD"]["income"] == 0 and s["USD"]["balance"] == 6025  # transfers aren't revenue


def test_same_currency_transfer_and_rules(ledger, thb_account):
    other = ledger.create("accounts", {"name": "Cash", "type": "cash", "currency": "THB"})
    tid = ledger.create("transactions", {"kind": "transfer", "date": "2026-02-01",
                                         "account_id": thb_account, "to_account_id": other,
                                         "amount": "100"})
    t = ledger.get("transactions", tid)
    assert t["to_amount_minor"] == 10000 and t["to_currency"] == "THB"
    with pytest.raises(AppError) as e:
        ledger.create("transactions", {"kind": "transfer", "date": "2026-02-01",
                                       "account_id": thb_account, "to_account_id": thb_account,
                                       "amount": "1"})
    assert e.value.key == "err_transfer_same_account"
    with pytest.raises(AppError) as e:
        ledger.create("transactions", {"kind": "income", "date": "2026-02-01",
                                       "account_id": thb_account, "amount": "1",
                                       "category_id": cat(ledger, "expense")})
    assert e.value.key == "err_category_kind"
    with pytest.raises(AppError) as e:
        ledger.create("transactions", {"kind": "income", "date": "2026-02-30",
                                       "account_id": thb_account, "amount": "1"})
    assert e.value.key == "err_date_invalid"
    # account with transactions cannot be deleted or change currency
    with pytest.raises(AppError) as e:
        ledger.delete("accounts", thb_account)
    assert e.value.key == "err_account_has_transactions"
    with pytest.raises(AppError) as e:
        ledger.update("accounts", thb_account, {"currency": "USD"})
    assert e.value.key == "err_account_currency_locked"


def test_jpy_zero_decimals(ledger):
    a = ledger.create("accounts", {"name": "Yen", "type": "cash", "currency": "JPY",
                                   "opening_balance": "1000"})
    assert ledger.get("accounts", a)["opening_balance_minor"] == 1000
    with pytest.raises(AppError):
        ledger.create("transactions", {"kind": "expense", "date": "2026-01-01",
                                       "account_id": a, "amount": "10.5"})


def test_budget_status(ledger, thb_account):
    food = cat(ledger, "expense", 0)
    other = cat(ledger, "expense", 1)
    bid = ledger.create("budgets", {"name": "Food", "category_id": food, "currency": "THB",
                                    "period": "monthly", "amount": "1000", "alert_percent": 80})
    d = date.today().replace(day=1).isoformat()
    ledger.create("transactions", {"kind": "expense", "date": d, "account_id": thb_account,
                                   "amount": "850", "category_id": food})
    ledger.create("transactions", {"kind": "expense", "date": d, "account_id": thb_account,
                                   "amount": "500", "category_id": other})
    st = {b["id"]: b for b in ledger.budget_status()}[bid]
    assert (st["spent"], st["remaining"], st["used_percent"], st["status"]) == \
        (85000, 15000, 85, "warning")
    ledger.create("transactions", {"kind": "expense", "date": d, "account_id": thb_account,
                                   "amount": "200", "category_id": food})
    assert ledger.get("budgets", bid)["status"] == "over"
    with pytest.raises(AppError):
        ledger.create("budgets", {"name": "bad", "category_id": cat(ledger, "income"),
                                  "currency": "THB", "period": "monthly", "amount": "1"})


def test_subscription_payment_advances_with_anchor(ledger, thb_account):
    sid = ledger.create("subscriptions", {"name": "Hosting", "amount": "299", "currency": "THB",
                                          "cycle": "monthly", "next_renewal": "2026-01-31",
                                          "account_id": thb_account})
    tx = ledger.record_subscription_payment(sid)
    t = ledger.get("transactions", tx)
    assert t["amount_minor"] == 29900 and t["kind"] == "expense" and t["subscription_id"] == sid
    assert t["date"] == "2026-01-31"
    assert ledger.get("subscriptions", sid)["next_renewal"] == "2026-02-28"
    ledger.record_subscription_payment(sid)
    assert ledger.get("subscriptions", sid)["next_renewal"] == "2026-03-31"  # anchor kept
    usd = ledger.create("accounts", {"name": "U", "type": "bank", "currency": "USD"})
    with pytest.raises(AppError) as e:
        ledger.update("subscriptions", sid, {"account_id": usd})
    assert e.value.key == "err_subscription_currency"


def test_renewals(ledger):
    today = date.today().isoformat()
    ledger.create("subscriptions", {"name": "Due", "amount": "1", "currency": "THB",
                                    "cycle": "yearly", "next_renewal": today})
    r = ledger.upcoming_renewals(30)
    assert r[0]["name"] == "Due" and r[0]["due"] and r[0]["days_left"] == 0


def test_assets_net_worth(ledger, thb_account):
    ledger.create("assets", {"kind": "asset", "name": "Car", "value": "500000", "currency": "THB"})
    ledger.create("assets", {"kind": "liability", "name": "Loan", "value": "200000",
                             "currency": "THB"})
    s = ledger.summary()["currencies"]["THB"]
    assert s["assets"] == 50000000 and s["liabilities"] == 20000000
    assert s["net_worth"] == 100000 + 50000000 - 20000000


def test_explicit_conversion_only(ledger, thb_account, usd_account):
    res = ledger.converted_summary("THB", "net_worth")
    assert res["missing"] == ["USD"] and res["total"] == 100000   # no implied FX
    ledger.create("exchange_rates", {"from_currency": "USD", "to_currency": "THB",
                                     "rate": "35.5", "as_of": "2020-01-01"})
    res = ledger.converted_summary("THB", "net_worth")
    assert res["missing"] == [] and res["total"] == 100000 + 178388  # 50.25*35.5=1783.875
    res = ledger.converted_summary("USD", "balance")       # inverse rate
    assert res["rates"]["THB"]["inverse"] is True


def test_audit_chain_and_append_only(ledger, thb_account):
    ledger.update("accounts", thb_account, {"name": "Renamed"})
    log = ledger.audit_log(entity="accounts")
    assert log[0]["action"] == "accounts.update" and log[0]["actor_type"] == "owner"
    assert json.loads(log[0]["details"])["changes"]["name"] == ["Main THB", "Renamed"]
    assert ledger.verify_audit()["ok"]
    with pytest.raises(sqlite3.DatabaseError):
        ledger.conn.execute("UPDATE audit_log SET actor_name='x'")
    with pytest.raises(sqlite3.DatabaseError):
        ledger.conn.execute("DELETE FROM audit_log")
    # tampering outside the app (dropping the trigger) is detected by the hash chain
    ledger.conn.execute("DROP TRIGGER audit_no_update")
    ledger.conn.execute("UPDATE audit_log SET details='{}' WHERE id=2")
    res = ledger.verify_audit()
    assert not res["ok"] and res["first_bad_id"] == 2


def test_data_persists_after_restart(tmp_path, secrets):
    from accountmanager.paths import get_paths
    paths = get_paths(tmp_path / "p")
    a = Ledger(paths, secret_store=secrets)
    aid = a.create("accounts", {"name": "Keep", "type": "cash", "currency": "THB",
                                "opening_balance": "12.34"})
    a.set_setting("theme", "dark")
    a.close()
    b = Ledger(paths, secret_store=secrets)
    assert b.get("accounts", aid)["opening_balance_minor"] == 1234
    assert b.get_setting("theme") == "dark"
    assert b.verify_audit()["ok"]
    b.close()


def test_failed_write_rolls_back_audit(ledger, thb_account):
    n = len(ledger.audit_log())
    with pytest.raises(ValidationError):
        ledger.create("accounts", {"name": "dup", "type": "bank", "currency": "THB",
                                   "external_id": "X1"}) and \
            ledger.create("accounts", {"name": "dup2", "type": "bank", "currency": "THB",
                                       "external_id": "X1"})
    assert len(ledger.audit_log()) == n + 1   # only the successful create


def test_sync_accounts(ledger):
    recs = [{"external_id": "bank-1", "name": "Bank one", "type": "bank", "currency": "THB",
             "reported_balance": "1500.00"},
            {"external_id": "bank-2", "name": "Bank two", "type": "bank", "currency": "USD"}]
    dry = ledger.sync_accounts(recs, dry_run=True)
    assert [r["action"] for r in dry] == ["created", "created"]
    assert ledger.list("accounts") == []
    res = ledger.sync_accounts(recs)
    assert res[0]["difference"] == "1500.00"
    again = ledger.sync_accounts(recs)
    assert [r["action"] for r in again] == ["unchanged", "unchanged"]
    recs[1]["name"] = "Bank 2"
    assert ledger.sync_accounts(recs)[1]["action"] == "updated"
    with pytest.raises(AppError):
        ledger.sync_accounts([{"name": "no id"}])


def test_record_transaction_idempotent(ledger, thb_account):
    data = {"kind": "expense", "date": "2026-03-01", "account_id": thb_account,
            "amount": "12.00", "external_id": "inv-1"}
    first = ledger.record_transaction(data)
    second = ledger.record_transaction(data)
    assert first["created"] and not second["created"] and first["id"] == second["id"]
    with pytest.raises(AppError) as e:
        ledger.record_transaction(dict(data, amount="13.00"))
    assert e.value.key == "err_external_id_conflict"
