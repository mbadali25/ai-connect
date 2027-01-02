"""On PYTHONPATH in every Python a test starts: the network and home guards, when a test run asked for them."""
import os

import homeguard  # pylint: disable=import-error
import netguard  # pylint: disable=import-error

if os.environ.get(homeguard.DIRS_ENV):
    homeguard.install()

if os.environ.get(netguard.MARK_ENV):
    netguard.install()
