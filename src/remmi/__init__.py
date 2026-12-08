"""remmi: remote model interface.

Clients for models and other remote services, built on one piece of shared
machinery (remmi.client.ServiceClient): sessions per thread, retries that
honor the server, politeness for public endpoints, errors that say what the
server said, and batching with progress. remmi knows models and the wire;
domain libraries build their own clients on it, and remmi depends on none
of them.
"""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _installed_version

from .cache import ResponseCache
from .client import Progress, ServiceClient, ServiceError, batched

try:  # the version in pyproject.toml, from the installed package's metadata
    __version__ = _installed_version("remmi")
except PackageNotFoundError:  # running from a source tree that isn't installed
    # No "+": Dash builds asset URLs from the version, and "+" breaks them.
    __version__ = "0.0.0.dev0"

__all__ = ["Progress", "ResponseCache", "ServiceClient", "ServiceError", "batched"]
