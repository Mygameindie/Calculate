import os
import sys
from pathlib import Path

os.environ.setdefault("TOGA_BACKEND", "toga_dummy")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))          # accountmanager_mobile
sys.path.insert(0, str(HERE.parent.parent))           # shared accountmanager package

import pytest  # noqa: E402
import toga  # noqa: E402


class Harness:
    """Runs the real Android UI code on Toga's dummy backend."""

    def __init__(self, app):
        self.app = app
        self.dialogs = []          # (kind, message)
        self.confirm_answer = True
        self.picked = None         # Path returned by the file picker
        self.saved = []            # files "saved to device"

        async def info(msg, title=None):
            self.dialogs.append(("info", msg))

        async def error(msg, title=None):
            self.dialogs.append(("error", msg))

        async def confirm(msg, title=None):
            self.dialogs.append(("confirm", msg))
            return self.confirm_answer

        self.op_dirs = []          # staging folders the app created
        self.picked_name = None    # display name the "user" picked

        async def picker(app_, suffixes, op_dir):
            # like platform.pick_file: copy the chosen file once into op_dir
            self.op_dirs.append(Path(op_dir))
            if isinstance(self.picked, Exception):
                raise self.picked
            if self.picked is None:
                return None
            target = Path(op_dir) / (self.picked_name or Path(self.picked).name)
            target.write_bytes(Path(self.picked).read_bytes())
            return target

        async def save_copy(path):
            self.saved.append(Path(path))
            return Path(path).name

        app.info, app.error, app.confirm = info, error, confirm
        app.picker, app.save_copy = picker, save_copy

    # widget tree -----------------------------------------------------
    def widgets(self, root=None):
        root = root or self.app.main_window.content
        out = [root]
        content = getattr(root, "content", None)
        if isinstance(content, toga.Widget):
            out += self.widgets(content)
        for c in getattr(root, "children", []) or []:
            out += self.widgets(c)
        return out

    def texts(self):
        return [w.text for w in self.widgets() if isinstance(w, (toga.Label, toga.Button))]

    def all_text(self):
        return "\n".join(self.texts())

    def button(self, text, exact=False):
        for w in self.widgets():
            if isinstance(w, toga.Button) and (w.text == text if exact else text in w.text):
                return w
        raise AssertionError(f"button {text!r} not found in {self.texts()}")

    def press(self, text, exact=False):
        b = self.button(text, exact)
        assert b.enabled, f"button {text!r} is disabled"
        self.run(b.on_press())

    def run(self, result):
        if hasattr(result, "__await__"):
            return self.app.loop.run_until_complete(result)
        return result

    def errors(self):
        return [m for k, m in self.dialogs if k == "error"]


@pytest.fixture
def h(tmp_path, monkeypatch):
    monkeypatch.setenv("ACCOUNTMANAGER_HOME", str(tmp_path / "data" / "AccountManager"))
    from accountmanager_mobile.app import main
    app = main()
    harness = Harness(app)
    yield harness
    app.ledger.close()
