"""CSV, Excel (XLSX) and JSON import/export.

Exports use readable decimal amounts and stable record ``uid`` values for
references, so a file exported from one database imports into another with
the same meaning. Imports are all-or-nothing: any invalid row rolls back the
whole file and reports the row number.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import date, datetime
from pathlib import Path

from . import db
from .dates import now_iso
from .entities import ENTITIES, IO_ENTITIES
from .errors import AppError, PermissionDenied, ValidationError
from .money import to_plain
from .version import __version__

FORMATS = ("csv", "xlsx", "json")
DOC_FORMAT = "accountmanager-export"


def export_columns(entity: str) -> list[str]:
    ent = ENTITIES[entity]
    cols = ["uid"]
    for f in ent.fields:
        if not f.export:
            continue
        cols.append(f.io_name)
        if f.kind == "ref":
            cols.append(f"{f.io_name}_name")
    return cols


def export_rows(ledger, entity: str) -> list[dict]:
    ent = ENTITIES[entity]
    rows = ledger.list(entity)
    cur = ledger.currency_map()
    out = []
    for r in rows:
        d = {"uid": r["uid"]}
        for f in ent.fields:
            if not f.export:
                continue
            v = r.get(f.name)
            if f.kind == "money":
                code = ledger._money_currency(f, r)
                d[f.io_name] = "" if v is None or code is None else \
                    to_plain(v, cur[code]["decimals"])
            elif f.kind == "ref":
                d[f.io_name] = r.get(f"{f.io_name}_uid", "")
                d[f"{f.io_name}_name"] = r.get(f"{f.io_name}_name", "")
            elif f.kind == "bool":
                d[f.io_name] = "true" if v else "false"
            else:
                d[f.io_name] = "" if v is None else v
        out.append(d)
    return out


def _check_format(fmt: str) -> str:
    fmt = (fmt or "").lower().lstrip(".")
    if fmt not in FORMATS:
        raise ValidationError("err_format_unknown", format=fmt)
    return fmt


def export_data(ledger, path, fmt: str, entities: list[str] | None = None) -> dict:
    """Export the given entities (default: all) to one file.
    CSV holds one entity per file; with several entities, ``path`` is treated
    as a directory receiving ``<entity>.csv`` files."""
    fmt = _check_format(fmt)
    entities = list(entities or IO_ENTITIES)
    for e in entities:
        if e not in ENTITIES:
            raise ValidationError("err_entity_unknown", entity=e)
    data = {e: export_rows(ledger, e) for e in entities}
    path = Path(path)
    files = []
    if fmt == "json":
        doc = {"format": DOC_FORMAT, "version": 1, "app_version": __version__,
               "exported_at": now_iso(), "entities": data}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
        files.append(path)
    elif fmt == "xlsx":
        from openpyxl import Workbook
        wb = Workbook()
        wb.remove(wb.active)
        for e in entities:
            ws = wb.create_sheet(e)
            cols = export_columns(e)
            ws.append(cols)
            for row in data[e]:
                ws.append([_cell(row.get(c, "")) for c in cols])
        path.parent.mkdir(parents=True, exist_ok=True)
        wb.save(path)
        files.append(path)
    else:
        if len(entities) == 1 and path.suffix.lower() == ".csv":
            targets = {entities[0]: path}
        else:
            path.mkdir(parents=True, exist_ok=True)
            targets = {e: path / f"{e}.csv" for e in entities}
        for e, p in targets.items():
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.DictWriter(fh, fieldnames=export_columns(e))
                w.writeheader()
                for row in data[e]:
                    w.writerow({k: row.get(k, "") for k in export_columns(e)})
            files.append(p)
    with db.transaction(ledger.conn):
        ledger._audit("data.export", "data", fmt,
                      {"entities": {e: len(v) for e, v in data.items()},
                       "files": [f.name for f in files]})
    return {"files": [str(f) for f in files], "counts": {e: len(v) for e, v in data.items()}}


def _cell(v):
    # text stays text so amounts like "10.50" keep their exact representation
    return "" if v is None else str(v)


def read_file(path, fmt: str, entity: str | None = None) -> dict[str, list[dict]]:
    fmt = _check_format(fmt)
    path = Path(path)
    if not path.exists():
        raise ValidationError("err_file_missing", file=str(path))
    if fmt == "json":
        try:
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            raise ValidationError("err_file_parse", file=path.name, detail=str(exc)) from None
        if isinstance(doc, list):
            if not entity:
                raise ValidationError("err_import_entity_needed")
            return {entity: doc}
        if isinstance(doc, dict) and isinstance(doc.get("entities"), dict):
            ents = doc["entities"]
            if entity:
                return {entity: ents.get(entity, [])}
            return ents
        raise ValidationError("err_file_parse", file=path.name, detail="unexpected structure")
    if fmt == "xlsx":
        from openpyxl import load_workbook
        try:
            wb = load_workbook(path, read_only=True, data_only=True)
        except Exception as exc:
            raise ValidationError("err_file_parse", file=path.name, detail=str(exc)) from None
        out = {}
        for ws in wb.worksheets:
            name = ws.title
            if entity and len(wb.worksheets) == 1:
                name = entity
            elif entity and name != entity:
                continue
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                continue
            header = [str(h).strip() if h is not None else "" for h in rows[0]]
            items = []
            for r in rows[1:]:
                if r is None or all(v in (None, "") for v in r):
                    continue
                items.append({h: _xl_value(v) for h, v in zip(header, r) if h})
            out[name] = items
        wb.close()
        return out
    if not entity:
        stem = path.stem.lower()
        if stem in ENTITIES:
            entity = stem
        else:
            raise ValidationError("err_import_entity_needed")
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = [dict(r) for r in csv.DictReader(fh)]
    return {entity: rows}


def _xl_value(v):
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == datetime.min.time() else v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float):
        return repr(v)
    return v


def _find_existing(ledger, entity: str, row: dict):
    uid = str(row.get("uid") or "").strip()
    if uid:
        r = ledger.find_by_uid(entity, uid)
        if r:
            return r
    c = ledger.conn
    if entity == "currencies" and row.get("code"):
        r = c.execute("SELECT * FROM currencies WHERE code=?",
                      (str(row["code"]).strip().upper(),)).fetchone()
        return dict(r) if r else None
    if entity == "categories" and row.get("name") and row.get("kind"):
        r = c.execute("SELECT * FROM categories WHERE name=? AND kind=?",
                      (str(row["name"]).strip(), str(row["kind"]).strip().lower())).fetchone()
        return dict(r) if r else None
    if entity in ("accounts", "transactions") and str(row.get("external_id") or "").strip():
        r = c.execute(f"SELECT * FROM {entity} WHERE external_id=?",
                      (str(row["external_id"]).strip(),)).fetchone()
        return dict(r) if r else None
    return None


def import_data(ledger, path, fmt: str, entity: str | None = None,
                approval_id: int | None = None) -> dict:
    """Create or update records from a file. Restricted for automation.

    The file is read once into a private staging copy; the hash that the
    approval is bound to and the rows that are imported come from that copy."""
    from .backup import cleanup, stage_copy
    fmt = _check_format(fmt)
    path = Path(path)
    if fmt == "csv" and not entity and path.stem.lower() in ENTITIES:
        entity = path.stem.lower()
    staged = stage_copy(ledger, path)
    try:
        return _import_staged(ledger, staged, path.name, fmt, entity, approval_id)
    finally:
        cleanup(staged)


def _import_staged(ledger, staged: Path, name: str, fmt: str, entity: str | None,
                   approval_id: int | None) -> dict:
    if not ledger.actor.is_owner and not ledger.actor.has("import:write"):
        raise PermissionDenied("err_scope_missing", scope="import:write")
    raw_bytes = staged.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()
    data = read_file(staged, fmt, entity)
    for e in data:
        if e not in ENTITIES:
            raise ValidationError("err_entity_unknown", entity=e)
    path = Path(name)  # original file name, used in the approval and the audit log
    params = {"file": path.name, "sha256": sha, "format": fmt, "entity": entity or ""}
    appr = ledger._authorize("import:write", "data.import", params, True, approval_id)
    summary = {}
    ledger._importing = True
    ledger._bulk_approved = appr is not None
    ledger._uid_map = {}
    try:
        with db.transaction(ledger.conn):
            if appr:
                ledger._consume(appr)
            order = [e for e in IO_ENTITIES if e in data] + \
                [e for e in data if e not in IO_ENTITIES]
            for e in order:
                created = updated = 0
                ledger._uid_map.setdefault(e, {})
                for i, raw in enumerate(data[e], start=2 if fmt != "json" else 1):
                    if not isinstance(raw, dict):
                        raise ValidationError("err_import_row", entity=e, row=i,
                                              detail="not an object")
                    row = {k: v for k, v in raw.items()
                           if k and not (k.endswith("_name") and k != "group_name")}
                    # a reference uid from another database (e.g. a seeded category) falls
                    # back to the readable name exported next to it
                    for f in ENTITIES[e].fields:
                        if f.kind != "ref":
                            continue
                        ref_v = str(row.get(f.io_name) or "").strip()
                        name_v = str(raw.get(f"{f.io_name}_name") or "").strip()
                        if ref_v and name_v and \
                                ref_v not in ledger._uid_map.get(f.ref, {}) and \
                                ledger.find_by_uid(f.ref, ref_v) is None:
                            row[f.io_name] = name_v
                    for k in list(row):
                        if row[k] is None:
                            row[k] = ""
                    if e == "credentials":
                        row.pop("has_secret", None)
                    file_uid = str(row.get("uid") or "").strip()
                    try:
                        existing = _find_existing(ledger, e, row)
                        if existing:
                            row.pop("uid", None)
                            rid = existing["id"]
                            updated += int(ledger.update(e, rid, row))
                        else:
                            rid = ledger.create(e, row)
                            created += 1
                        if e == "credentials":
                            uid = ledger.conn.execute("SELECT uid FROM credentials WHERE id=?",
                                                      (rid,)).fetchone()[0]
                            has = ledger.secrets.get(ledger._secret_key(uid)) is not None
                            ledger.conn.execute("UPDATE credentials SET has_secret=? WHERE id=?",
                                                (int(has), rid))
                    except AppError as exc:
                        raise ValidationError("err_import_row", entity=e, row=i,
                                              detail=exc.message()) from None
                    if file_uid:
                        ledger._uid_map[e][file_uid] = int(rid)
                summary[e] = {"created": created, "updated": updated, "rows": len(data[e])}
            ledger._audit("data.import", "data", path.name,
                          {"format": fmt, "sha256": sha, "summary": summary}, appr)
    finally:
        ledger._importing = False
        ledger._bulk_approved = False
        ledger._uid_map = {}
    return {"file": path.name, "summary": summary}
