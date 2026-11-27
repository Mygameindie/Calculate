import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from accountmanager.ledger import Ledger  # noqa: E402
from accountmanager.paths import get_paths  # noqa: E402
from accountmanager.secrets_store import MemorySecretStore  # noqa: E402


@pytest.fixture
def secrets():
    return MemorySecretStore()


@pytest.fixture
def ledger(tmp_path, secrets):
    led = Ledger(get_paths(tmp_path / "data"), secret_store=secrets)
    yield led
    led.close()


def make_bot(ledger, scopes, secrets=None):
    """A second connection acting as an automation token."""
    tok = ledger.create_token("test-bot", scopes)
    bot = Ledger(ledger.paths, secret_store=secrets or ledger.secrets)
    bot.actor = bot.authenticate(tok["token"])
    return bot, tok


@pytest.fixture
def thb_account(ledger):
    return ledger.create("accounts", {"name": "Main THB", "type": "bank", "currency": "THB",
                                      "opening_balance": "1000.00"})


@pytest.fixture
def usd_account(ledger):
    return ledger.create("accounts", {"name": "Wallet USD", "type": "e_wallet",
                                      "currency": "USD", "opening_balance": "50.25"})


def cat(ledger, kind, idx=0):
    return ledger.list("categories", filters={"kind": kind})[idx]["id"]


# ---------------------------------------------------------------- commerce
os.environ.setdefault("COMMERCE_PBKDF2_ITERATIONS", "1000")   # fast hashing in tests only


@pytest.fixture(scope="session")
def tls_cert(tmp_path_factory):
    from commerce_server.tls import generate
    d = tmp_path_factory.mktemp("tls")
    fp = generate(d / "server.crt", d / "server.key", ["127.0.0.1"])
    return {"cert": str(d / "server.crt"), "key": str(d / "server.key"), "fp": fp}


def _db_urls():
    urls = ["sqlite"]
    if os.environ.get("COMMERCE_TEST_PG_URL"):
        urls.append("postgres")
    return urls


@pytest.fixture(params=_db_urls())
def server(request, tmp_path, tls_cert):
    """A real HTTPS sync server on a free localhost port (disposable database)."""
    from commerce_server.api import make_server, serve_in_thread
    from commerce_server.service import Service
    if request.param == "postgres":
        import psycopg
        base = os.environ["COMMERCE_TEST_PG_URL"]
        name = "t_" + os.urandom(6).hex()
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(f"CREATE DATABASE {name}")
        url = base.rsplit("/", 1)[0] + "/" + name
    else:
        url = f"sqlite:///{(tmp_path / 'server.db').as_posix()}"
    svc = Service(url, backup_dir=tmp_path / "server-backups")
    admin = svc.create_user("admin", "admin-pass-1", "admin")
    svc.create_user("manager", "manager-pass-1", "manager")
    svc.create_user("sales", "sales-pass-1", "sales")
    svc.create_user("viewer", "viewer-pass-1", "viewer")
    srv = make_server(svc, "127.0.0.1", 0, tls_cert["cert"], tls_cert["key"])
    serve_in_thread(srv)
    port = srv.server_address[1]
    yield {"svc": svc, "url": f"https://127.0.0.1:{port}", "fp": tls_cert["fp"],
           "admin": admin, "kind": request.param, "db_url": url}
    srv.shutdown()
    srv.server_close()
    svc.db.close()
    if request.param == "postgres":
        import psycopg
        with psycopg.connect(os.environ["COMMERCE_TEST_PG_URL"], autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def make_client(tmp_path, server, name, user, password):
    from commerce.local_store import LocalStore
    from commerce.sync_client import SyncClient
    store = LocalStore(tmp_path / f"{name}.db")
    cli = SyncClient(store, MemorySecretStore())
    cli.configure(server["url"], pin=server["fp"])
    cli.login(user, password)
    return cli


@pytest.fixture(autouse=True)
def _isolated_commerce_homes(tmp_path_factory, monkeypatch):
    """Never look at a real Customer Manager 1.1.0 profile or server setup."""
    monkeypatch.setenv("CUSTOMERMANAGER_HOME", str(tmp_path_factory.mktemp("legacy-cm")))
    monkeypatch.setenv("COMMERCE_SERVER_HOME", str(tmp_path_factory.mktemp("server-home")))
