"""Command-line interface for automation (e.g. OpenBot) and power users.

Output is JSON: ``{"ok": true, "result": ...}`` or
``{"ok": false, "error": {"code", "message", "params"}}``.

Identity: with ``--token`` (or the ACCOUNTMANAGER_TOKEN environment
variable) the caller is a scoped automation; without one it is the local
Windows owner. Exit codes: 0 ok, 1 error, 2 permission denied,
3 human approval required, 4 not found, 5 validation error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import backup, io_formats, reports
from .entities import ENTITIES
from .errors import AppError, ApprovalRequired, PermissionDenied
from .identity import SCOPES
from .i18n import set_language
from .ledger import Ledger
from .version import __version__

ENV_TOKEN = "ACCOUNTMANAGER_TOKEN"


def _kv(pairs: list[str] | None) -> dict:
    out = {}
    for p in pairs or []:
        if "=" not in p:
            raise AppError("err_cli_kv", value=p)
        k, v = p.split("=", 1)
        out[k.strip()] = v
    return out


def _data(args) -> dict:
    data = {}
    if getattr(args, "data", None):
        raw = args.data
        if raw.startswith("@"):
            raw = Path(raw[1:]).read_text(encoding="utf-8-sig")
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise AppError("err_file_parse", file="--data", detail=str(exc)) from None
        if not isinstance(data, dict):
            raise AppError("err_file_parse", file="--data", detail="object expected")
    data.update(_kv(getattr(args, "set", None)))
    return data


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="AccountManagerCLI",
                                description="Account Manager automation interface")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--data-dir", help="data directory (default %%LOCALAPPDATA%%\\AccountManager)")
    p.add_argument("--token", help=f"automation token (or env {ENV_TOKEN})")
    p.add_argument("--approval", type=int, help="approved request id for a restricted operation")
    p.add_argument("--lang", choices=("th", "en"), help="message language")
    # the same global options are also accepted after the sub-command
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=argparse.SUPPRESS)
    common.add_argument("--token", default=argparse.SUPPRESS)
    common.add_argument("--approval", type=int, default=argparse.SUPPRESS)
    common.add_argument("--lang", choices=("th", "en"), default=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)
    _add = sub.add_parser

    def add_parser(name, **kw):
        return _add(name, parents=[common], **kw)
    sub.add_parser = add_parser

    sub.add_parser("info", help="version, data location and caller identity")

    ents = sorted(ENTITIES)
    s = sub.add_parser("list", help="list records")
    s.add_argument("entity", choices=ents)
    s.add_argument("--search", default="")
    s.add_argument("--filter", action="append", metavar="FIELD=VALUE")
    s.add_argument("--limit", type=int)
    s = sub.add_parser("get", help="get one record")
    s.add_argument("entity", choices=ents)
    s.add_argument("id", type=int)
    for name in ("create", "update"):
        s = sub.add_parser(name, help=f"{name} a record")
        s.add_argument("entity", choices=ents)
        if name == "update":
            s.add_argument("id", type=int)
        s.add_argument("--data", help="JSON object or @file.json")
        s.add_argument("--set", action="append", metavar="FIELD=VALUE")
    s = sub.add_parser("delete", help="delete a record (restricted)")
    s.add_argument("entity", choices=ents)
    s.add_argument("id", type=int)

    s = sub.add_parser("record", help="record a transaction idempotently (by external_id)")
    s.add_argument("--data")
    s.add_argument("--set", action="append", metavar="FIELD=VALUE")
    s = sub.add_parser("pay-subscription", help="record a subscription payment")
    s.add_argument("id", type=int)
    s.add_argument("--date")

    s = sub.add_parser("summary", help="per-currency balances, revenue, expenses, net")
    s.add_argument("--from", dest="date_from")
    s.add_argument("--to", dest="date_to")
    sub.add_parser("balances", help="account balances")
    s = sub.add_parser("budgets", help="budget status")
    s.add_argument("--date")
    s = sub.add_parser("renewals", help="upcoming subscription renewals")
    s.add_argument("--days", type=int, default=30)
    s = sub.add_parser("convert", help="convert totals with recorded exchange rates")
    s.add_argument("--base", required=True)
    s.add_argument("--metric", default="net_worth",
                   choices=("balance", "income", "expense", "net", "net_worth"))
    s.add_argument("--from", dest="date_from")
    s.add_argument("--to", dest="date_to")

    s = sub.add_parser("report", help="generate a report file")
    s.add_argument("--period", required=True, choices=("daily", "monthly", "yearly"))
    s.add_argument("--date")
    s.add_argument("--format", default="json", choices=("csv", "xlsx", "json"))
    s.add_argument("--out-dir")
    s = sub.add_parser("schedule", help="scheduled reports")
    s.add_argument("action", choices=("run-due", "list"))

    s = sub.add_parser("sync", help="synchronize accounts from an external JSON list")
    s.add_argument("--file", required=True)
    s.add_argument("--dry-run", action="store_true")

    s = sub.add_parser("backup", help="backup and restore")
    s.add_argument("action", choices=("create", "list", "verify", "restore", "auto"))
    s.add_argument("file", nargs="?")

    s = sub.add_parser("export", help="export data")
    s.add_argument("--format", required=True, choices=io_formats.FORMATS)
    s.add_argument("--out", required=True)
    s.add_argument("--entity", action="append", choices=ents)
    s = sub.add_parser("import", help="import data (restricted)")
    s.add_argument("--format", required=True, choices=io_formats.FORMATS)
    s.add_argument("--file", required=True)
    s.add_argument("--entity", choices=ents)

    s = sub.add_parser("audit", help="audit log")
    s.add_argument("action", choices=("list", "verify"))
    s.add_argument("--search", default="")
    s.add_argument("--actor-type", default="")
    s.add_argument("--entity", default="")
    s.add_argument("--limit", type=int, default=100)

    s = sub.add_parser("approvals", help="human approval requests")
    s.add_argument("action", choices=("list", "show", "approve", "deny"))
    s.add_argument("id", nargs="?", type=int)
    s.add_argument("--status", default="")
    s.add_argument("--note", default="")

    s = sub.add_parser("tokens", help="automation tokens (owner only)")
    s.add_argument("action", choices=("create", "list", "revoke", "scopes"))
    s.add_argument("id", nargs="?", type=int)
    s.add_argument("--name")
    s.add_argument("--scopes", help="comma separated")

    s = sub.add_parser("settings", help="application settings")
    s.add_argument("action", choices=("get", "set"))
    s.add_argument("key", nargs="?")
    s.add_argument("value", nargs="?")
    return p


def run(argv: list[str] | None = None, stdout=None, stdin=None) -> int:
    stdout = stdout or sys.stdout
    stdin = stdin or sys.stdin
    parser = build_parser()
    args = parser.parse_args(argv)
    token = args.token or os.environ.get(ENV_TOKEN)
    led = None
    lang = args.lang
    try:
        led = Ledger.open(args.data_dir, token=token)
        lang = lang or led.get_setting("language")
        set_language(lang)
        if led.actor.is_owner and needs_owner_confirm(args) and \
                led.get_setting("cli_owner_confirm"):
            from .i18n import tr
            if not confirm_owner(tr("cli_confirm_title"),
                                 tr("cli_confirm_text", command=describe_command(args))):
                raise PermissionDenied("err_owner_confirm_declined")
        result = dispatch(led, args, stdin, stdout)
        _emit(stdout, {"ok": True, "result": result})
        return 0
    except ApprovalRequired as exc:
        _emit(stdout, {"ok": False, "error": exc.to_dict(lang),
                       "approval_request_id": exc.request_id,
                       "next": f"ask the owner to approve request {exc.request_id}, then re-run "
                               f"the same command with --approval {exc.request_id}"})
        return exc.exit_code
    except AppError as exc:
        _emit(stdout, {"ok": False, "error": exc.to_dict(lang)})
        return exc.exit_code
    finally:
        if led:
            led.close()


def _emit(stdout, obj) -> None:
    text = json.dumps(obj, ensure_ascii=False, indent=2, default=str)
    try:
        stdout.write(text + "\n")
    except UnicodeEncodeError:
        stdout.write(json.dumps(obj, ensure_ascii=True, indent=2, default=str) + "\n")
    stdout.flush()


# Without a token the caller acts as the owner. Every such command - reads
# included - needs a human click on a Windows confirmation dialog, so an
# unattended process that simply omits --token cannot read or change data as
# the owner. Exceptions: harmless metadata, and approval decisions, which always
# show their own dialog with the exact operation.
OWNER_CONFIRM_EXEMPT = {"info", "tokens:scopes", "approvals:approve", "approvals:deny"}


def needs_owner_confirm(args) -> bool:
    return command_key(args) not in OWNER_CONFIRM_EXEMPT


def command_key(args) -> str:
    action = getattr(args, "action", None)
    return f"{args.cmd}:{action}" if action and args.cmd in (
        "approvals", "tokens", "settings", "backup") else args.cmd


def describe_command(args) -> str:
    parts = [args.cmd]
    for k in ("action", "entity", "id", "file", "key", "value", "name", "scopes"):
        v = getattr(args, k, None)
        if v not in (None, ""):
            parts.append(f"{k}={v}")
    d = getattr(args, "data", None)
    if d:
        parts.append(f"data={d}")
    for s in getattr(args, "set", None) or []:
        parts.append(s)
    return " ".join(str(p) for p in parts)


def _windows_confirm(title: str, text: str) -> bool:
    if sys.platform != "win32":
        if sys.stdin and sys.stdin.isatty():
            ans = input(f"{text} [y/N]: ").strip().lower()
            return ans in ("y", "yes")
        return False
    import ctypes
    MB_YESNO, MB_ICONWARNING, MB_TOPMOST, MB_SETFOREGROUND, MB_DEFBUTTON2 = (
        0x4, 0x30, 0x40000, 0x10000, 0x100)
    res = ctypes.windll.user32.MessageBoxW(
        None, text, title,
        MB_YESNO | MB_ICONWARNING | MB_TOPMOST | MB_SETFOREGROUND | MB_DEFBUTTON2)
    return res == 6  # IDYES


# replaced in tests
confirm_owner = _windows_confirm


def dispatch(led: Ledger, args, stdin, stdout):
    c = args.cmd
    ap = args.approval
    if c == "info":
        return {"version": __version__, "data_dir": str(led.paths.root),
                "database": str(led.paths.database),
                "actor": {"type": led.actor.type, "id": led.actor.id, "name": led.actor.name,
                          "scopes": sorted(led.actor.scopes) if not led.actor.is_owner
                          else ["*"]},
                "vault": led.secrets.backend_name()}
    if c == "list":
        return led.list(args.entity, args.search, _kv(args.filter), args.limit)
    if c == "get":
        return led.get(args.entity, args.id)
    if c == "create":
        rid = led.create(args.entity, _data(args), approval_id=ap)
        return led.get(args.entity, rid)
    if c == "update":
        led.update(args.entity, args.id, _data(args), approval_id=ap)
        return led.get(args.entity, args.id)
    if c == "delete":
        led.delete(args.entity, args.id, approval_id=ap)
        return {"deleted": args.id, "entity": args.entity}
    if c == "record":
        res = led.record_transaction(_data(args), approval_id=ap)
        res["transaction"] = led.get("transactions", res["id"])
        return res
    if c == "pay-subscription":
        tx = led.record_subscription_payment(args.id, args.date, approval_id=ap)
        return {"transaction": led.get("transactions", tx),
                "subscription": led.get("subscriptions", args.id)}
    if c == "summary":
        s = led.summary(args.date_from, args.date_to)
        return _plainify(led, s)
    if c == "balances":
        return [{"id": a["id"], "name": a["name"], "currency": a["currency"],
                 "balance": led.plain(a["balance"], a["currency"]),
                 "archived": bool(a["archived"])} for a in led.list("accounts")]
    if c == "budgets":
        led._require_read("budgets:read")
        from .dates import parse_date
        return [dict(b, amount=led.plain(b["amount"], b["currency"]),
                     spent=led.plain(b["spent"], b["currency"]),
                     remaining=led.plain(b["remaining"], b["currency"]))
                for b in led.budget_status(parse_date(args.date) if args.date else None)]
    if c == "renewals":
        led._require_read("subscriptions:read")
        return [dict(r, amount=led.plain(r["amount_minor"], r["currency"]))
                for r in led.upcoming_renewals(args.days)]
    if c == "convert":
        res = led.converted_summary(args.base, args.metric, args.date_from, args.date_to)
        res["total"] = led.plain(res["total"], res["base"])
        return res
    if c == "report":
        res = reports.generate(led, args.period, args.date, args.format, args.out_dir)
        return {"file": res["file"], "summary": res["report"]["summary"]}
    if c == "schedule":
        if args.action == "list":
            return led.list("report_schedules")
        return reports.run_due_schedules(led)
    if c == "sync":
        try:
            records = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise AppError("err_file_parse", file=args.file, detail=str(exc)) from None
        if isinstance(records, dict):
            records = records.get("accounts", [])
        if not isinstance(records, list):
            raise AppError("err_file_parse", file=args.file, detail="list expected")
        return {"dry_run": args.dry_run, "results": led.sync_accounts(records, args.dry_run)}
    if c == "backup":
        if args.action == "create":
            return backup.create_backup(led)
        if args.action == "auto":
            return backup.run_auto_backup(led) or {"skipped": True}
        if args.action == "list":
            return backup.list_backups(led)
        if not args.file:
            raise AppError("err_required", field="file")
        path = Path(args.file)
        if not path.exists():
            path = led.paths.backups / args.file
        if args.action == "verify":
            return backup.verify_backup(path)
        return backup.restore_backup(led, path, approval_id=ap)
    if c == "export":
        return io_formats.export_data(led, args.out, args.format, args.entity)
    if c == "import":
        return io_formats.import_data(led, args.file, args.format, args.entity, approval_id=ap)
    if c == "audit":
        if args.action == "verify":
            led._require_read("audit:read")
            return led.verify_audit()
        return led.audit_log(args.search, args.actor_type, args.entity, limit=args.limit)
    if c == "approvals":
        if args.action == "list":
            return led.list_approvals(args.status)
        if args.id is None:
            raise AppError("err_required", field="id")
        if args.action == "show":
            return led.get_approval(args.id)
        led._require_owner("approval.decide")
        req = led.get_approval(args.id)
        from .i18n import tr
        if not confirm_owner(tr("approval_confirm_title"), tr(
                "approval_confirm_text", verb=tr(f"btn_{args.action}"), id=req["id"],
                requester=req.get("token_name") or "", operation=req["operation"],
                params=json.dumps(req["params"], ensure_ascii=False)[:1500])):
            raise PermissionDenied("err_owner_confirm_declined")
        led.decide_approval(args.id, args.action == "approve", args.note)
        return led.get_approval(args.id)
    if c == "tokens":
        if args.action == "scopes":
            return list(SCOPES)
        if args.action == "list":
            return led.list_tokens()
        if args.action == "create":
            scopes = [s.strip() for s in (args.scopes or "").split(",") if s.strip()]
            return led.create_token(args.name or "", scopes)
        if args.id is None:
            raise AppError("err_required", field="id")
        led.revoke_token(args.id)
        return {"revoked": args.id}
    if c == "settings":
        if args.action == "get":
            led._require_read("settings:read")
            s = led.settings()
            return s.get(args.key) if args.key else s
        if not args.key or args.value is None:
            raise AppError("err_required", field="key value")
        val = args.value
        try:
            val = json.loads(val)
        except ValueError:
            pass
        led.set_setting(args.key, val, approval_id=ap)
        return {args.key: led.get_setting(args.key)}
    raise AppError("err_cli_unknown", command=c)  # pragma: no cover


def _plainify(led, s):
    out = dict(s)
    out["currencies"] = {c: {k: led.plain(v, c) for k, v in vals.items()}
                         for c, vals in s["currencies"].items()}
    return out


def main() -> None:
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(run())


if __name__ == "__main__":
    main()
