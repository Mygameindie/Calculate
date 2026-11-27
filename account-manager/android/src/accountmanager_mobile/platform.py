"""Android integration: data folder, secret vault, clipboard and file picker.

Everything Android-specific lives here so the user interface can also run on
a desktop test backend. Off Android, the functions fall back to plain files
or report that the feature is unavailable.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

from accountmanager.errors import AppError
from accountmanager.secrets_store import SERVICE, SecretStore

IS_ANDROID = sys.platform == "android" or hasattr(sys, "getandroidapilevel")
KEY_ALIAS = "AccountManagerVault"


def _activity(app):
    return app._impl.native


# ------------------------------------------------------------------ storage
def data_root(app) -> Path:
    """Private app storage that Android excludes from cloud Auto Backup."""
    env = os.environ.get("ACCOUNTMANAGER_HOME")
    if env:
        return Path(env)
    if IS_ANDROID:
        return Path(str(_activity(app).getNoBackupFilesDir().getAbsolutePath())) / "AccountManager"
    return Path(app.paths.data) / "AccountManager"


def cache_dir(app) -> Path:
    if IS_ANDROID:
        p = Path(str(_activity(app).getCacheDir().getAbsolutePath())) / "staging"
    else:
        p = Path(tempfile.gettempdir()) / "accountmanager-mobile-staging"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ------------------------------------------------------------------ vault
class _AndroidKeystore:
    """AES-256-GCM key that never leaves the Android Keystore."""

    def __init__(self):
        from java import jclass
        self.jclass = jclass
        ks = jclass("java.security.KeyStore").getInstance("AndroidKeyStore")
        ks.load(None)
        if not ks.containsAlias(KEY_ALIAS):
            KP = jclass("android.security.keystore.KeyProperties")
            Builder = jclass("android.security.keystore.KeyGenParameterSpec$Builder")
            spec = (Builder(KEY_ALIAS, KP.PURPOSE_ENCRYPT | KP.PURPOSE_DECRYPT)
                    .setBlockModes([KP.BLOCK_MODE_GCM])
                    .setEncryptionPaddings([KP.ENCRYPTION_PADDING_NONE])
                    .setKeySize(256).build())
            gen = jclass("javax.crypto.KeyGenerator").getInstance(KP.KEY_ALGORITHM_AES,
                                                                  "AndroidKeyStore")
            gen.init(spec)
            gen.generateKey()
        self.key = ks.getKey(KEY_ALIAS, None)

    def encrypt(self, data: bytes) -> tuple[bytes, bytes]:
        Cipher = self.jclass("javax.crypto.Cipher")
        c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.ENCRYPT_MODE, self.key)
        return bytes(c.getIV()), bytes(c.doFinal(data))

    def decrypt(self, iv: bytes, ct: bytes) -> bytes:
        Cipher = self.jclass("javax.crypto.Cipher")
        Spec = self.jclass("javax.crypto.spec.GCMParameterSpec")
        c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.DECRYPT_MODE, self.key, Spec(128, iv))
        return bytes(c.doFinal(ct))


class _PlainCodec:
    """Test-only codec for desktop runs (no Keystore). Not used on Android."""

    def encrypt(self, data: bytes):
        return b"", data

    def decrypt(self, iv, ct):
        return ct


class FileVault:
    """keyring-compatible object: values are encrypted before being written
    to a private file outside the ledger data folder (so never in backups)."""

    def __init__(self, path: Path, codec=None):
        self.path = Path(path)
        self._codec = codec

    @property
    def codec(self):
        if self._codec is None:
            self._codec = _AndroidKeystore() if IS_ANDROID else _PlainCodec()
        return self._codec

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), "utf-8")
        os.replace(tmp, self.path)

    @staticmethod
    def _k(service, key):
        return f"{service}\x1f{key}"

    def set_password(self, service, key, value):
        iv, ct = self.codec.encrypt(value.encode("utf-8"))
        data = self._load()
        data[self._k(service, key)] = {"iv": base64.b64encode(iv).decode(),
                                       "ct": base64.b64encode(ct).decode()}
        self._save(data)

    def get_password(self, service, key):
        item = self._load().get(self._k(service, key))
        if not item:
            return None
        return self.codec.decrypt(base64.b64decode(item["iv"]),
                                  base64.b64decode(item["ct"])).decode("utf-8")

    def delete_password(self, service, key):
        data = self._load()
        if data.pop(self._k(service, key), None) is not None:
            self._save(data)

    def get_keyring(self):
        return self


class AndroidSecretStore(SecretStore):
    """The shared SecretStore with the OS vault replaced by FileVault."""

    def __init__(self, vault: FileVault, namespace: str = ""):
        super().__init__(namespace)
        self.vault = vault

    def set_namespace(self, namespace: str) -> None:
        self.service = SERVICE + (f":{namespace}" if namespace else "")

    def _kr(self):
        return self.vault

    def backend_name(self) -> str:
        return "Android Keystore (AES-256-GCM)" if IS_ANDROID else "test file vault"


# ------------------------------------------------------------------ clipboard
def copy_text(app, text: str, sensitive: bool = True) -> bool:
    if not IS_ANDROID:
        return False
    from java import jclass
    Context = jclass("android.content.Context")
    ClipData = jclass("android.content.ClipData")
    act = _activity(app)
    cm = act.getSystemService(Context.CLIPBOARD_SERVICE)
    clip = ClipData.newPlainText("Account Manager", text)
    if sensitive:
        try:
            extras = jclass("android.os.PersistableBundle")()
            extras.putBoolean("android.content.extra.IS_SENSITIVE", True)
            clip.getDescription().setExtras(extras)
        except Exception:  # noqa: BLE001 - older Android without extras
            pass
    cm.setPrimaryClip(clip)
    return True


CLEAR, OVERWRITE, CHANGED, UNKNOWN = "clear", "overwrite", "changed", "unknown"


def clipboard_action(read_current, text: str, api_level: int) -> str:
    """Decide what to do with the clipboard when the copy timer ends.

    Only touch it when it can be read and still holds exactly our text.
    Unreadable or empty (Android 10+ hides the clipboard from background apps)
    counts as unknown ownership: leave it alone and try again later.
    clearPrimaryClip() exists from API 28; older versions get an empty clip.
    """
    try:
        current = read_current()
    except Exception:  # noqa: BLE001 - access denied, no focus, provider error
        return UNKNOWN
    if current is None:
        return UNKNOWN
    if current != text:
        return CHANGED
    return CLEAR if api_level >= 28 else OVERWRITE


def api_level() -> int:
    if not IS_ANDROID:
        return 0
    from java import jclass
    return int(jclass("android.os.Build$VERSION").SDK_INT)


def clear_clipboard_if(app, text: str) -> str:
    """Returns what was done: clear / overwrite / changed / unknown."""
    if not IS_ANDROID:
        return UNKNOWN
    from java import jclass
    Context = jclass("android.content.Context")
    act = _activity(app)
    cm = act.getSystemService(Context.CLIPBOARD_SERVICE)

    def read():
        clip = cm.getPrimaryClip()
        if clip is None or clip.getItemCount() == 0:
            return None
        value = clip.getItemAt(0).coerceToText(act)
        return None if value is None else str(value)

    action = clipboard_action(read, text, api_level())
    if action == CLEAR:
        cm.clearPrimaryClip()
    elif action == OVERWRITE:
        cm.setPrimaryClip(jclass("android.content.ClipData").newPlainText("", ""))
    return action


# ------------------------------------------------------------------ files
async def _start(app, intent):
    fut = asyncio.get_running_loop().create_future()

    def done(code, data):
        if not fut.done():
            fut.set_result((code, data))

    app._impl.start_activity(intent, on_complete=done)
    return await fut


MIME = {"csv": "text/csv", "json": "application/json",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "db": "application/octet-stream"}


async def save_to_device(app, src: Path, suggested_name: str | None = None) -> str | None:
    """Let the user choose where to save a copy (system 'Save as' screen)."""
    if not IS_ANDROID:
        raise AppError("err_unexpected", detail="file picker is only available on Android")
    from java import jarray, jbyte, jclass
    Intent = jclass("android.content.Intent")
    Activity = jclass("android.app.Activity")
    name = suggested_name or src.name
    intent = Intent(Intent.ACTION_CREATE_DOCUMENT)
    intent.addCategory(Intent.CATEGORY_OPENABLE)
    intent.setType(MIME.get(src.suffix.lstrip(".").lower(), "application/octet-stream"))
    intent.putExtra(Intent.EXTRA_TITLE, name)
    code, data = await _start(app, intent)
    if code != Activity.RESULT_OK or data is None or data.getData() is None:
        return None
    uri = data.getData()
    out = _activity(app).getContentResolver().openOutputStream(uri, "wt")
    try:
        with open(src, "rb") as fh:
            while True:
                chunk = fh.read(256 * 1024)
                if not chunk:
                    break
                out.write(jarray(jbyte)(chunk))
        out.flush()
    finally:
        out.close()
    return _display_name(app, uri) or name


def _display_name(app, uri) -> str | None:
    from java import jclass
    Cols = jclass("android.provider.OpenableColumns")
    cur = _activity(app).getContentResolver().query(uri, None, None, None, None)
    if cur is None:
        return None
    try:
        if cur.moveToFirst():
            idx = cur.getColumnIndex(Cols.DISPLAY_NAME)
            if idx >= 0:
                return str(cur.getString(idx))
    finally:
        cur.close()
    return None


def safe_name(name: str | None) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name or "file").strip(" .")
    return name or "file"


def new_staging_dir(app) -> Path:
    """A fresh private folder for one picker operation."""
    d = cache_dir(app) / uuid.uuid4().hex
    d.mkdir()
    return d


def remove_staging_dir(path: Path | None) -> None:
    if path is not None:
        shutil.rmtree(path, ignore_errors=True)


def purge_staging(app) -> int:
    """Remove leftovers of operations interrupted by a crash or kill."""
    n = 0
    for p in cache_dir(app).iterdir():
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)
        n += 1
    return n


async def pick_file(app, suffixes: tuple[str, ...], op_dir: Path) -> Path | None:
    """Let the user pick a file and copy it once into ``op_dir`` under its
    display name (kept for messages and the audit log). The caller removes
    ``op_dir`` when the operation ends, whatever the outcome."""
    if not IS_ANDROID:
        raise AppError("err_unexpected", detail="file picker is only available on Android")
    from java import jarray, jbyte, jclass
    Intent = jclass("android.content.Intent")
    Activity = jclass("android.app.Activity")
    intent = Intent(Intent.ACTION_OPEN_DOCUMENT)
    intent.addCategory(Intent.CATEGORY_OPENABLE)
    intent.setType("*/*")
    code, data = await _start(app, intent)
    if code != Activity.RESULT_OK or data is None or data.getData() is None:
        return None
    uri = data.getData()
    name = safe_name(_display_name(app, uri))
    suffix = Path(name).suffix.lower()
    if suffix.lstrip(".") not in suffixes:
        raise AppError("err_format_unknown", format=suffix or name)
    target = Path(op_dir) / name
    ins = _activity(app).getContentResolver().openInputStream(uri)
    buf = jarray(jbyte)(256 * 1024)
    try:
        with open(target, "wb") as fh:
            while True:
                n = ins.read(buf)
                if n < 0:
                    break
                fh.write(bytes(buf)[:n])
    finally:
        ins.close()
    return target
