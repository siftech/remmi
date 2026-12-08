"""Space-object catalogs: Space-Track (with an account), CelesTrak
(without), and GCAT (Jonathan McDowell's catalog, from its published
tables), as DataFrames and as knowledge-source entities named the same way
(urn:norad:25544) by all three, and by Wikidata. See docs/SPACE.md."""

from .celestrak import CelesTrakClient
from .common import NORAD, norad
from .gcat import GcatSource, vague_date
from .spacetrack import SpaceTrackClient

__all__ = [
    "NORAD",
    "CelesTrakClient",
    "GcatSource",
    "SpaceTrackClient",
    "norad",
    "vague_date",
]
