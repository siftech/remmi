"""Places: OpenStreetMap's Nominatim geocoder as a knowledge source, within
its usage policy (https://operations.osmfoundation.org/policies/nominatim/).
See docs/GEO.md."""

from .nominatim import (
    ATTRIBUTION,
    NominatimSource,
    RequestCapReached,
    osm_resource,
)

__all__ = ["ATTRIBUTION", "NominatimSource", "RequestCapReached", "osm_resource"]
