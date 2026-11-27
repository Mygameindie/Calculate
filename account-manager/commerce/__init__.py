"""Customer & order management shared by Customer Manager, the Calculate App
(Account Manager desktop and Android) and the sync server.

Kept import-light: importing the package does not import the ledger, Qt or
Toga, so `accountmanager.i18n_catalog` can merge `commerce.strings` safely.
"""

API_VERSION = "1"
__version__ = "1.1.0"
