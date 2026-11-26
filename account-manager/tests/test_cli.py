"""CLI: automation tokens, owner confirmation and the approval round trip."""

import io
import json

import pytest

from accountmanager import cli


@pytest.fixture
def run(tmp_path, monkeypatch):
    data = str(tmp_path / "data")
    confirmations = []
    answer = {"value": True}

    def fake_confirm(title, text):
        confirmations.append(text)
        return answer["value"]
    monkeypatch.setattr(cli, "confirm_owner", fake_confirm)
    monkeypatch.delenv(cli.ENV_TOKEN, raising=False)

    def _run(*args, token=None):
        out = io.StringIO()
        argv = ["--data-dir", data, "--lang", "en"]
        if token:
            argv += ["--token", token]
        code = cli.run(argv + list(args), stdout=out)
        return code, json.loads(out.getvalue())
    _run.confirmations = confirmations
    _run.answer = answer
    return _run


def test_info_and_owner_confirmation(run):
    code, out = run("info")
    assert code == 0 and out["result"]["actor"]["type"] == "owner"
    assert run.confirmations == []           # read-only: no prompt
    run.answer["value"] = False
    code, out = run("create", "accounts", "--set", "name=A", "--set", "type=bank",
                    "--set", "currency=THB")
    assert code == 2 and out["error"]["code"] == "err_owner_confirm_declined"
    assert "create" in run.confirmations[-1]
    run.answer["value"] = True
    code, out = run("create", "accounts", "--set", "name=A", "--set", "type=bank",
                    "--set", "currency=THB", "--set", "opening_balance=10.5")
    assert code == 0 and out["result"]["opening_balance_minor"] == 1050


def test_automation_round_trip(run, tmp_path):
    run("create", "accounts", "--data", json.dumps(
        {"name": "Ops", "type": "bank", "currency": "THB"}))
    code, out = run("tokens", "create", "--name", "openbot", "--scopes",
                    "accounts:read,transactions:read,transactions:write,reports:read")
    assert code == 0
    token = out["result"]["token"]
    n_confirm = len(run.confirmations)
    # automated transaction recording (idempotent) needs no owner prompt
    args = ["record", "--set", "kind=expense", "--set", "date=2026-05-01",
            "--set", "account=Ops", "--set", "amount=42.10", "--set", "external_id=bill-7"]
    code, out = run(*args, token=token)
    assert code == 0 and out["result"]["created"] is True
    tid = out["result"]["id"]
    code, out = run(*args, token=token)
    assert code == 0 and out["result"]["created"] is False
    assert len(run.confirmations) == n_confirm
    code, out = run("summary", token=token)
    assert out["result"]["currencies"]["THB"]["expense"] == "42.10"
    # restricted: delete -> approval required (exit 3)
    code, out = run("delete", "transactions", str(tid), token=token)
    assert code == 3
    rid = out["approval_request_id"]
    # a token can never approve
    code, out = run("approvals", "approve", str(rid), token=token)
    assert code == 2
    # the owner approves (Windows confirmation dialog, mocked)
    code, out = run("approvals", "approve", str(rid))
    assert code == 0 and out["result"]["status"] == "approved"
    assert "openbot" in run.confirmations[-1]
    code, out = run("delete", "transactions", str(tid), "--approval", str(rid), token=token)
    assert code == 0
    code, out = run("audit", "list", "--entity", "transactions")
    entry = [e for e in out["result"] if e["action"] == "transactions.delete"][0]
    assert entry["actor_type"] == "automation" and entry["approval_id"] == rid
    # missing scope
    code, out = run("export", "--format", "json", "--out", str(tmp_path / "x.json"),
                    "--entity", "assets", token=token)
    assert code == 2 and out["error"]["code"] == "err_scope_missing"
    # bad token
    code, out = run("info", token="am_wrong")
    assert code == 2 and out["error"]["code"] == "err_token_invalid"


def test_cli_owner_declines_approval(run):
    run("create", "accounts", "--data", json.dumps(
        {"name": "Ops", "type": "bank", "currency": "THB"}))
    _, out = run("tokens", "create", "--name", "b", "--scopes", "accounts:write")
    token = out["result"]["token"]
    code, out = run("delete", "accounts", "1", token=token)
    rid = out["approval_request_id"]
    run.answer["value"] = False
    code, out = run("approvals", "approve", str(rid))
    assert code == 2
    run.answer["value"] = True
    code, out = run("approvals", "deny", str(rid))
    assert out["result"]["status"] == "denied"


def test_cli_backup_sync_report_export_import(run, tmp_path):
    f = tmp_path / "accounts.json"
    f.write_text(json.dumps([{"external_id": "k1", "name": "K", "type": "bank",
                              "currency": "THB", "reported_balance": "10"}]), encoding="utf-8")
    code, out = run("sync", "--file", str(f), "--dry-run")
    assert code == 0 and out["result"]["results"][0]["action"] == "created"
    code, out = run("sync", "--file", str(f))
    assert out["result"]["results"][0]["difference"] == "10.00"
    code, out = run("backup", "create")
    assert code == 0
    name = out["result"]["file"]
    code, out = run("backup", "verify", name)
    assert out["result"]["ok"]
    code, out = run("report", "--period", "monthly", "--format", "xlsx",
                    "--out-dir", str(tmp_path))
    assert code == 0 and out["result"]["file"].endswith(".xlsx")
    code, out = run("export", "--format", "csv", "--out", str(tmp_path / "acc.csv"),
                    "--entity", "accounts")
    assert code == 0
    code, out = run("import", "--format", "csv", "--file", str(tmp_path / "acc.csv"),
                    "--entity", "accounts")
    assert code == 0 and out["result"]["summary"]["accounts"]["created"] == 0
    code, out = run("backup", "restore", name)
    assert code == 0
    code, out = run("settings", "set", "language", "en")
    assert code == 0 and out["result"]["language"] == "en"
    code, out = run("settings", "set", "language", "fr")
    assert code == 5
    code, out = run("tokens", "scopes")
    assert "transactions:write" in out["result"]


def test_tokenless_reads_need_owner_confirmation(run):
    run.answer["value"] = False
    for args in (["list", "accounts"], ["summary"], ["audit", "list"], ["tokens", "list"],
                 ["backup", "create"], ["export", "--format", "json", "--out", "x.json"],
                 ["settings", "get"]):
        code, out = run(*args)
        assert code == 2 and out["error"]["code"] == "err_owner_confirm_declined", args
    code, out = run("info")
    assert code == 0
    code, out = run("tokens", "scopes")
    assert code == 0


def test_release_workflow_does_not_interpolate_inputs_into_scripts():
    from pathlib import Path
    wf = Path(__file__).resolve().parents[2] / ".github" / "workflows" / \
        "account-manager-release.yml"
    text = wf.read_text(encoding="utf-8")
    for line in text.splitlines():
        if "${{" in line and "inputs." in line:
            assert line.strip().startswith(("AM_VERSION:", "AM_CONFIRM:", "AM_PRERELEASE:")), line
    assert "^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$" in text
    assert "default_branch" in text
