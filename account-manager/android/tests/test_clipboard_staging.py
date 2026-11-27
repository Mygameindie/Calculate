"""Clipboard auto-clear ownership rules and per-operation picker staging."""

import json

import pytest

from accountmanager import backup
from accountmanager.i18n_catalog import TH
from accountmanager_mobile import platform
from accountmanager_mobile.app import AccountManagerApp


# ---------------------------------------------------------------- clipboard rules
@pytest.mark.parametrize("api, expected", [(26, "overwrite"), (27, "overwrite"),
                                           (28, "clear"), (34, "clear")])
def test_matching_clipboard_is_cleared_with_api_appropriate_call(api, expected):
    assert platform.clipboard_action(lambda: "s3cret", "s3cret", api) == expected


@pytest.mark.parametrize("api", [26, 34])
def test_changed_clipboard_is_left_alone(api):
    assert platform.clipboard_action(lambda: "something else", "s3cret", api) == "changed"


@pytest.mark.parametrize("api", [26, 34])
def test_unreadable_or_hidden_clipboard_counts_as_unknown(api):
    def boom():
        raise SecurityError("no focus")
    assert platform.clipboard_action(boom, "s3cret", api) == "unknown"
    assert platform.clipboard_action(lambda: None, "s3cret", api) == "unknown"


class SecurityError(Exception):
    pass


class FakeClipboard:
    """Simulates the Android clipboard as seen by clear_clipboard_if."""

    def __init__(self, api):
        self.api, self.content, self.readable, self.calls = api, None, True, []

    def __call__(self, app, text):
        def read():
            if not self.readable:
                raise SecurityError("background")
            return self.content
        action = platform.clipboard_action(read, text, self.api)
        if action == "clear":
            self.calls.append("clearPrimaryClip")
            self.content = None
        elif action == "overwrite":
            self.calls.append("setPrimaryClip(empty)")
            self.content = ""
        return action


@pytest.mark.parametrize("api, call", [(26, "setPrimaryClip(empty)"), (34, "clearPrimaryClip")])
def test_retry_until_readable_then_clear(h, api, call):
    clip = FakeClipboard(api)
    clip.content = "pw"
    h.app.clipboard_clear = clip
    h.app._clip_pending = "pw"
    clip.readable = False                      # app in background
    assert h.app.try_clear_clipboard() == "unknown"
    assert h.app._clip_pending == "pw" and clip.calls == []   # nothing touched
    clip.readable = True                       # user came back
    assert h.app.try_clear_clipboard() in ("clear", "overwrite")
    assert clip.calls == [call] and h.app._clip_pending is None


def test_user_copied_something_else_is_never_cleared(h):
    clip = FakeClipboard(34)
    clip.content = "user text"
    h.app.clipboard_clear = clip
    h.app._clip_pending = "pw"
    assert h.app.try_clear_clipboard() == "changed"
    assert clip.calls == [] and clip.content == "user text"
    assert h.app._clip_pending is None         # secret forgotten, no more retries


def test_scheduled_clear_retries_then_gives_up_and_forgets(h, monkeypatch):
    clip = FakeClipboard(34)
    clip.content, clip.readable = "pw", False
    h.app.clipboard_clear = clip
    monkeypatch.setattr(AccountManagerApp, "CLIP_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(AccountManagerApp, "CLIP_GIVE_UP_SECONDS", 0.03)
    h.app.schedule_clipboard_clear("pw", 0)
    h.app.loop.run_until_complete(__import__("asyncio").sleep(0.2))
    assert clip.calls == [] and clip.content == "pw"   # never cleared without ownership
    assert h.app._clip_pending is None                 # secret not kept in memory


def test_scheduled_clear_clears_matching_clipboard(h):
    clip = FakeClipboard(27)
    clip.content = "pw"
    h.app.clipboard_clear = clip
    h.app.schedule_clipboard_clear("pw", 0)
    h.app.loop.run_until_complete(__import__("asyncio").sleep(0.1))
    assert clip.calls == ["setPrimaryClip(empty)"]


def test_render_retries_pending_clear(h):
    clip = FakeClipboard(34)
    clip.content = "pw"
    h.app.clipboard_clear = clip
    h.app._clip_pending, h.app._clip_due = "pw", True
    h.app.open_root("accounts")
    assert clip.calls == ["clearPrimaryClip"]


# ---------------------------------------------------------------- staging
def staging_root(h):
    return platform.cache_dir(h.app)


def json_export(h, tmp_path):
    h.app.ledger.create("accounts", {"name": "Imported", "currency": "THB"})
    from accountmanager import io_formats
    src = tmp_path / "src.json"
    io_formats.export_data(h.app.ledger, src, "json", ["accounts"])
    return src


def test_each_operation_gets_its_own_folder_and_it_is_removed(h, tmp_path):
    src = json_export(h, tmp_path)
    h.picked, h.picked_name = src, "บัญชีของฉัน.json"
    h.app.open_root("import_export")
    h.press(TH["btn_import_file"])
    h.press(TH["btn_import_file"])
    assert not h.errors(), h.errors()
    a, b = h.op_dirs
    assert a != b and a.parent == b.parent == staging_root(h)
    assert not a.exists() and not b.exists()
    assert list(staging_root(h).iterdir()) == []
    # the display name reaches the message and the audit log
    assert any("บัญชีของฉัน.json" in m for k, m in h.dialogs if k == "info")
    audit = [r for r in h.app.ledger.audit_log() if r["action"] == "data.import"]
    assert audit and "บัญชีของฉัน.json" in (audit[0]["entity_id"] + audit[0]["details"])
    assert src.exists()   # user's file untouched


def test_staging_removed_when_user_cancels_confirmation(h, tmp_path):
    h.picked = json_export(h, tmp_path)
    h.confirm_answer = False
    h.app.open_root("import_export")
    h.press(TH["btn_import_file"])
    assert h.op_dirs and not h.op_dirs[0].exists()


def test_staging_removed_when_picker_is_cancelled(h):
    h.picked = None
    h.app.open_root("backup")
    h.press(TH["btn_restore_file"])
    assert h.op_dirs and not h.op_dirs[0].exists() and not h.errors()


def test_staging_removed_when_import_fails(h, tmp_path):
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", "utf-8")
    h.picked = bad
    h.app.open_root("import_export")
    h.press(TH["btn_import_file"])
    assert h.errors()
    assert not h.op_dirs[0].exists()


def test_staging_removed_when_restore_rejects_file(h, tmp_path):
    bad = tmp_path / "fake.db"
    bad.write_bytes(b"not a database")
    h.picked = bad
    h.app.open_root("backup")
    h.press(TH["btn_restore_file"])
    assert h.errors()
    assert not h.op_dirs[0].exists()
    assert list((h.app.ledger.paths.root / "staging").glob("*")) == []


def test_staging_removed_when_picker_raises(h):
    h.picked = OSError("provider crashed")
    h.app.open_root("accounts")
    h.press(TH["btn_sync_accounts"])
    assert h.errors() and not h.op_dirs[0].exists()


def test_sync_from_file_cleans_up_after_parse_error_and_success(h, tmp_path):
    bad = tmp_path / "sync.json"
    bad.write_text("[", "utf-8")
    h.picked = bad
    h.app.open_root("accounts")
    h.press(TH["btn_sync_accounts"])
    assert h.errors()
    good = tmp_path / "sync2.json"
    good.write_text(json.dumps([{"external_id": "x1", "name": "Synced", "currency": "THB",
                                 "balance": "10"}]), "utf-8")
    h.picked = good
    h.press(TH["btn_sync_accounts"])
    assert not any(d.exists() for d in h.op_dirs)
    assert list(staging_root(h).iterdir()) == []


def test_startup_purges_stale_staging_but_keeps_archives(h, tmp_path, monkeypatch):
    led = h.app.ledger
    stale = staging_root(h) / "deadbeef"
    stale.mkdir()
    (stale / "old.db").write_bytes(b"x")
    (led.paths.root / "staging").mkdir(exist_ok=True)
    (led.paths.root / "staging" / "abc.json").write_text("{}")
    b = backup.create_backup(led)
    report = led.paths.reports / "report.csv"
    report.write_text("x")
    export = led.paths.exports / "e.json"
    export.write_text("{}")
    led.close()
    from accountmanager_mobile.app import main
    app2 = main()
    try:
        assert not stale.exists()
        assert list((led.paths.root / "staging").iterdir()) == []
        assert report.exists() and export.exists()
        assert backup.list_backups(app2.ledger)
    finally:
        app2.ledger.close()


def test_recreated_activity_retires_previous_instance(h):
    """Android can rerun startup() in the same process; keep one of everything."""
    import logging
    first = h.app
    first.schedule_clipboard_clear("pw", 100)
    deadline = first._clip_deadline
    from accountmanager_mobile.app import main
    second = main()
    try:
        ours = [x for x in logging.getLogger("accountmanager").handlers
                if getattr(x, "_accountmanager", False)]
        assert len(ours) == 1
        assert first._hk_task.cancelling() or first._hk_task.done()   # loop stopped
        assert first._clip_pending is None and second._clip_pending == "pw"
        assert abs(second._clip_deadline - deadline) < 2   # remaining time kept, not 0
        try:
            first.ledger.conn.execute("SELECT 1")
            closed = False
        except Exception:
            closed = True
        assert closed                                  # old connection closed
        assert second.ledger.list("accounts") == []    # new one works
    finally:
        second.ledger.close()
