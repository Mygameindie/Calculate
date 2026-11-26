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
