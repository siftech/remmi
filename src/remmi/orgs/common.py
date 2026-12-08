"""What remmi's organization registries share: the names of their fields
(properties) and of organization kinds, source-neutral where the registries
mean the same thing, so ROR and GLEIF read alike.

    urn:remmi:org:parent, ...     fields, as properties (shown org:parent)
    urn:remmi:org:type:funder     a kind of organization
    urn:remmi:org:legal-form:XTIQ an entity legal form (ISO 20275's ELF code)

Places (countries, GeoNames places) are remmi.knowledge.places' names.
"""

from __future__ import annotations

from urllib.parse import unquote

from ..knowledge.values import Resource, register_prefix

ORG = "urn:remmi:org:"
ORG_TYPE = ORG + "type:"
LEGAL_FORM = ORG + "legal-form:"
WIKIDATA = "http://www.wikidata.org/entity/"
DBPEDIA = "http://dbpedia.org/resource/"
ENGLISH_WIKIPEDIA = ("https://en.wikipedia.org/wiki/", "http://en.wikipedia.org/wiki/")

register_prefix(ORG, "org:")

# Each field's label, for PropertyInfo (and so for naming edges).
FIELD_LABELS: dict[str, str] = {
    ORG + "acronym": "acronym",
    ORG + "status": "status",
    ORG + "established": "established",
    ORG + "location": "location",
    ORG + "coordinates": "coordinates",
    ORG + "country": "country",
    ORG + "subdivision": "state or province",
    ORG + "parent": "parent organization",
    ORG + "child": "child organization",
    ORG + "related": "related organization",
    ORG + "predecessor": "predecessor",
    ORG + "successor": "successor",
    ORG + "website": "website",
    ORG + "wikipedia": "Wikipedia article",
    ORG + "domain": "web domain",
    ORG + "ror_id": "ROR ID",
    ORG + "isni": "ISNI",
    ORG + "fundref": "Crossref Funder ID",
    ORG + "wikidata": "Wikidata ID",
    ORG + "grid": "GRID ID",
    ORG + "lei": "LEI",
    ORG + "previous_name": "previous legal name",
    ORG + "trading_name": "trading name",
    ORG + "registration_status": "LEI registration status",
    ORG + "legal_form": "legal form",
    ORG + "jurisdiction": "legal jurisdiction",
    ORG + "city": "city",
    ORG + "legal_address": "legal address",
    ORG + "headquarters_address": "headquarters address",
    ORG + "registration_authority": "registration authority",
    ORG + "registration_number": "registration number",
    ORG + "bic": "BIC",
    ORG + "mic": "MIC",
    ORG + "opencorporates_id": "OpenCorporates ID",
    ORG + "direct_parent": "direct parent (accounting consolidation)",
    ORG + "ultimate_parent": "ultimate parent (accounting consolidation)",
    ORG + "direct_child": "direct child (accounting consolidation)",
    ORG + "exception_reason": "reason not reported",
    ORG + "sector": "sector",
    ORG + "dissolved": "dissolved",
    ORG + "gcat_code": "GCAT organization code",
    ORG + "gcat_unified_code": "GCAT unified organization code",
}


def field(name: str) -> Resource:
    """A field's Resource: field("parent") is org:parent."""
    return Resource(ORG + name)


def org_type(name: str) -> Resource:
    """A kind of organization's Resource: org_type("funder"),
    org_type("sole proprietor") (spaces and underscores as hyphens)."""
    slug = "-".join(name.strip().lower().replace("_", " ").split())
    return Resource(ORG_TYPE + slug)


def type_label(resource: Resource) -> str | None:
    """A kind's label (its name: "education", "sole proprietor"), None if
    not a kind."""
    if resource.iri.startswith(ORG_TYPE):
        return resource.iri[len(ORG_TYPE) :].replace("-", " ")
    return None


def legal_form(code: str | None) -> Resource | None:
    """An entity legal form's Resource from its ELF code ("XTIQ"); None
    without one."""
    text = (code or "").strip().upper()
    return Resource(LEGAL_FORM + text) if text else None


def legal_form_code(resource: Resource) -> str | None:
    """A legal form Resource's ELF code; None for anything else."""
    if resource.iri.startswith(LEGAL_FORM):
        return resource.iri[len(LEGAL_FORM) :]
    return None


def field_label(resource: Resource) -> str | None:
    """A field's label; for a field no table names (an identifier type a
    registry added since), its name with spaces."""
    if resource.iri in FIELD_LABELS:
        return FIELD_LABELS[resource.iri]
    rest = resource.iri[len(ORG) :] if resource.iri.startswith(ORG) else ":"
    if ":" in rest:  # not a field: a kind, a legal form, or another name
        return None
    return rest.replace("_", " ")


def dbpedia_of(article: str) -> Resource | None:
    """The DBpedia resource for an English Wikipedia article's URL, as
    WikidataSource's same_as gives it; None for any other URL."""
    for prefix in ENGLISH_WIKIPEDIA:
        if article.startswith(prefix):
            title = unquote(article[len(prefix) :].split("#", 1)[0])
            return Resource(DBPEDIA + title.replace(" ", "_")) if title else None
    return None
