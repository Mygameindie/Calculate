import csv
import json
from datetime import date

import pytest
from openpyxl import load_workbook

from accountmanager import reports
from conftest import cat


@pytest.fixture
def data(ledger, thb_account, usd_account):
    inc, exp = cat(ledger, "income"), cat(ledger, "expense")
    for d, k, a, amt, c in [("2026-03-01", "income", thb_account, "1000.50", inc),
                            ("2026-03-01", "expense", thb_account, "200.25", exp),
                            ("2026-03-15", "expense", thb_account, "0.25", exp),
                            ("2026-04-01", "income", usd_account, "9.99", inc),
                            ("2025-12-31", "income", thb_account, "5", inc)]:
        ledger.create("transactions", {"kind": k, "date": d, "account_id": a, "amount": amt,
                                       "category_id": c})
    return ledger


def test_daily_monthly_yearly(data):
    d = reports.build_report(data, "daily", "2026-03-01")
    assert d["summary"] == [{"currency": "THB", "income": "1000.50", "expense": "200.25",
                             "net": "800.25", "transactions": 2, "transfers": 0}]
    m = reports.build_report(data, "monthly", "2026-03-20")
    assert (m["start"], m["end"]) == ("2026-03-01", "2026-03-31")
    assert m["summary"][0]["expense"] == "200.50" and len(m["breakdown"]) == 31
    y = reports.build_report(data, "yearly", "2026-06-01")
    by = {s["currency"]: s for s in y["summary"]}
    assert by["THB"]["income"] == "1000.50" and by["USD"]["income"] == "9.99"
    assert len([b for b in y["breakdown"] if b["currency"] == "THB"]) == 12


@pytest.mark.parametrize("fmt", ["csv", "xlsx", "json"])
def test_report_files(data, tmp_path, fmt):
    res = reports.generate(data, "monthly", "2026-03-10", fmt, tmp_path, lang="en")
    p = res["file"]
    if fmt == "json":
        assert json.loads(open(p, encoding="utf-8").read())["summary"][0]["net"] == "800.00"
    elif fmt == "csv":
        text = open(p, encoding="utf-8-sig").read()
        assert "Monthly report" in text and "800.00" in text
    else:
        wb = load_workbook(p)
        assert "Summary" in wb.sheetnames and "Transactions" in wb.sheetnames
    th = reports.write_report(res["report"], fmt, tmp_path / f"th.{fmt}", lang="th")
    if fmt == "csv":
        assert "รายงานรายเดือน" in open(th, encoding="utf-8-sig").read()


def test_schedules_run_and_catch_up(data, tmp_path):
    sid = data.create("report_schedules", {"name": "Monthly", "period": "monthly",
                                           "format": "json", "output_dir": str(tmp_path),
                                           "next_run": "2026-03-01"})
    done = reports.run_due_schedules(data, on=date(2026, 5, 2))
    # March 1st -> reports February, April 1st -> March, May 1st -> April
    assert len(done) == 3
    s = data.get("report_schedules", sid)
    assert s["next_run"] == "2026-06-01" and s["last_file"].endswith("2026-04-01.json")
    assert reports.run_due_schedules(data, on=date(2026, 5, 2)) == []
    assert data.audit_log(entity="report_schedules")[0]["action"] == "report_schedules.run"
