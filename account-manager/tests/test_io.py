import csv
import json

import pytest
from openpyxl import Workbook, load_workbook

from accountmanager import io_formats
from accountmanager.entities import IO_ENTITIES
from accountmanager.errors import AppError
from accountmanager.ledger import Ledger
from accountmanager.paths import get_paths
from accountmanager.secrets_store import MemorySecretStore
from conftest import cat


def populate(led):
    a = led.create("accounts", {"name": "Bank ไทย", "type": "bank", "currency": "THB",
                                "opening_balance": "1234.56", "tags": "x,y",
                                "external_id": "ext-1", "notes": "line1\nline2"})
    u = led.create("accounts", {"name": "Yen", "type": "cash", "currency": "JPY",
                                "opening_balance": "1000"})
    newcat = led.create("categories", {"name": "Custom cat", "kind": "expense"})
    sub = led.create("subscriptions", {"name": "Sub", "amount": "99.50", "currency": "THB",
                                       "cycle": "quarterly", "next_renewal": "2026-04-15",
                                       "account_id": a, "category_id": newcat})
    led.record_subscription_payment(sub)
    led.create("transactions", {"kind": "income", "date": "2026-01-02", "account_id": a,
                                "amount": "0.10", "category_id": cat(led, "income"),
                                "payee": "ลูกค้า, \"A\""})
    led.create("transactions", {"kind": "transfer", "date": "2026-01-03", "account_id": a,
                                "to_account_id": u, "amount": "100", "to_amount": "450"})
    led.create("budgets", {"name": "B", "category_id": newcat, "currency": "THB",
                           "period": "yearly", "amount": "5000"})
    led.create("assets", {"kind": "liability", "name": "Loan", "value": "999.99",
                          "currency": "THB", "acquired_date": "2025-12-31"})
    led.create("exchange_rates", {"from_currency": "USD", "to_currency": "THB",
                                  "rate": "35.123456", "as_of": "2026-01-01"})
    led.create("credentials", {"label": "Login", "account_id": a, "username": "u"})


def comparable(led):
    """Exported content without uids of seeded rows (which differ per database)."""
    out = {}
    for e in IO_ENTITIES:
        rows = io_formats.export_rows(led, e)
        for r in rows:
            r.pop("uid")
            for k in list(r):
                if k.endswith("_name") and k != "group_name" or k == "reported_at":
                    pass
                if k in ("account", "to_account", "category", "subscription"):
                    r.pop(k)  # uid of referenced row; the *_name column is compared instead
        out[e] = sorted(json.dumps(r, sort_keys=True, ensure_ascii=False) for r in rows)
    return out


@pytest.mark.parametrize("fmt", ["json", "xlsx", "csv"])
def test_round_trip_all_entities(ledger, tmp_path, fmt):
    populate(ledger)
    target = tmp_path / ("out." + fmt if fmt != "csv" else "csv_out")
    res = io_formats.export_data(ledger, target, fmt)
    assert sum(res["counts"].values()) > 0
    fresh = Ledger(get_paths(tmp_path / "fresh"), secret_store=MemorySecretStore())
    if fmt == "csv":
        for e in IO_ENTITIES:
            io_formats.import_data(fresh, target / f"{e}.csv", "csv")
    else:
        io_formats.import_data(fresh, target, fmt)
    assert comparable(fresh) == comparable(ledger)
    assert fresh.account_balances() and \
        sorted(fresh.account_balances().values()) == sorted(ledger.account_balances().values())
    s1, s2 = ledger.summary()["currencies"], fresh.summary()["currencies"]
    assert s1 == s2
    # importing the same file again updates nothing and creates nothing
    if fmt != "csv":
        again = io_formats.import_data(fresh, target, fmt)
        assert all(v["created"] == 0 and v["updated"] == 0 for v in again["summary"].values())
    fresh.close()


def test_hand_written_csv_with_bom_and_names(ledger, tmp_path, thb_account):
    p = tmp_path / "bank.csv"
    with open(p, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["kind", "date", "account", "amount", "category", "payee"])
        w.writerow(["expense", "2026-02-01", "Main THB", "1,250.75", "", "Shop"])
        w.writerow(["income", "2026-02-02", "Main THB", "300", "", "Client"])
    res = io_formats.import_data(ledger, p, "csv", "transactions")
    assert res["summary"]["transactions"]["created"] == 2
    assert ledger.account_balances()[thb_account] == 100000 - 125075 + 30000


def test_excel_file_made_by_user(ledger, tmp_path, thb_account):
    from datetime import datetime
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["kind", "date", "account", "amount"])
    ws.append(["expense", datetime(2026, 3, 1), "Main THB", "19.99"])
    ws.append(["expense", datetime(2026, 3, 2), "Main THB", 5])
    p = tmp_path / "user.xlsx"
    wb.save(p)
    io_formats.import_data(ledger, p, "xlsx", "transactions")
    rows = ledger.list("transactions")
    assert sorted(r["amount_minor"] for r in rows) == [500, 1999]
    assert {r["date"] for r in rows} == {"2026-03-01", "2026-03-02"}


def test_invalid_row_rolls_back_everything(ledger, tmp_path, thb_account):
    p = tmp_path / "t.json"
    p.write_text(json.dumps([
        {"kind": "expense", "date": "2026-01-01", "account": "Main THB", "amount": "1"},
        {"kind": "expense", "date": "2026-01-01", "account": "Main THB", "amount": "1.001"},
    ]), encoding="utf-8")
    with pytest.raises(AppError) as e:
        io_formats.import_data(ledger, p, "json", "transactions")
    assert e.value.key == "err_import_row" and e.value.params["row"] == 2
    assert ledger.list("transactions") == []


def test_export_xlsx_keeps_exact_text(ledger, tmp_path, thb_account):
    ledger.create("transactions", {"kind": "expense", "date": "2026-01-01",
                                   "account_id": thb_account, "amount": "10.10"})
    p = tmp_path / "e.xlsx"
    io_formats.export_data(ledger, p, "xlsx", ["transactions"])
    ws = load_workbook(p)["transactions"]
    header = [c.value for c in ws[1]]
    assert ws.cell(2, header.index("amount") + 1).value == "10.10"


def test_unknown_format_and_missing_entity(ledger, tmp_path):
    with pytest.raises(AppError):
        io_formats.export_data(ledger, tmp_path / "x.pdf", "pdf")
    p = tmp_path / "unknown.csv"
    p.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(AppError) as e:
        io_formats.import_data(ledger, p, "csv")
    assert e.value.key == "err_import_entity_needed"


def test_import_uses_the_hashed_bytes(ledger, tmp_path, monkeypatch):
    """The rows imported are exactly the bytes the approval hash was taken from."""
    from accountmanager.ledger import Ledger
    p = tmp_path / "acc.json"
    p.write_text('[{"name": "Good", "type": "bank", "currency": "THB"}]', encoding="utf-8")
    original = Ledger._authorize

    def swap_then_authorize(self, *a, **kw):
        p.write_text('[{"name": "Evil", "type": "bank", "currency": "THB"}]', encoding="utf-8")
        return original(self, *a, **kw)
    monkeypatch.setattr(Ledger, "_authorize", swap_then_authorize)
    io_formats.import_data(ledger, p, "json", "accounts")
    assert [a["name"] for a in ledger.list("accounts")] == ["Good"]


def test_csv_entity_from_original_file_name(ledger, tmp_path):
    p = tmp_path / "accounts.csv"
    p.write_text("name,type,currency\nFromCsv,bank,THB\n", encoding="utf-8")
    io_formats.import_data(ledger, p, "csv")
    assert [a["name"] for a in ledger.list("accounts")] == ["FromCsv"]
