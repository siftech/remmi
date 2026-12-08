"""GLEIF, the Global Legal Entity Identifier Foundation: legal entities by
LEI (ISO 17442), with who owns whom, as a remmi knowledge source.

    gleif = GleifSource(user_agent="my-app/1.0 (you@example.org)")
    pulled = gleif.pull(["lei:5493001KJTIIGC8Y1R12"])   # or the bare LEI
    gleif.search("Siemens", country="DE")   # GLEIF's full-text search
    gleif.fuzzy("Siemns Aktiengesellshaft")  # forgiving of misspellings

Records become Entities named urn:lei:<LEI> (shown lei:<LEI>):

* labels: the legal name, language-neutral ("") and in its language;
  names in other languages as labels in theirs; trading, previous, and
  transliterated names as aliases;
* a description remmi composes ("legal entity in Munich, DE");
* types: GLEIF's category (legal entity, branch, fund, sole proprietor,
  ...) as org:type:<kind>;
* statements: status, LEI registration status, legal form (ISO 20275's
  ELF, as urn:remmi:org:legal-form:<code>), jurisdiction, country, state or
  province, city, legal and headquarters addresses, registration authority
  and number, date established, previous and trading names, BICs, MIC,
  OpenCorporates id, successors, and the LEI itself;
* who owns whom (GLEIF's level 2 data, accounting consolidation): the direct
  and ultimate parent, and direct children. A parent the entity declined to
  report is a statement too, its value unknown (or none, for "no known
  person"), with GLEIF's reason as a qualifier;
* same_as: its OpenCorporates company, when GLEIF names one.

A full pull costs, per entity: its record (batched, 100 to a request), and
with relationships=True, a request each for its direct parent, ultimate
parent, and first page of direct children, when it has them. Parents and
children come back as whole records, so their stubs need no requests.

GLEIF's terms, followed:
* GLEIF asks for at most 60 requests a minute; remmi keeps to 50, one at a
  time, for every GleifSource in the process.
* Retry-After and 429s are obeyed (remmi's ServiceClient).
* Records, relationships, and searches are cached for max_age (7 days by
  default; GLEIF's data changes daily, so pass less for fresher records).
* For the whole index, GLEIF publishes its golden copy files daily; that's
  the route past a few thousand records.
The data is CC0: no attribution required.
"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any
from urllib.parse import urlencode

from ..cache import TimedReplies
from ..client import ServiceClient, ServiceError, batched
from ..knowledge.model import Entity, PropertyInfo, Statement, Stub
from ..knowledge.places import (
    country,
    is_place,
    place_code,
    place_name,
    subdivision,
)
from ..knowledge.source import KnowledgeSource
from ..knowledge.values import (
    ExternalId,
    NoValue,
    Resource,
    SomeValue,
    Time,
    Value,
    register_prefix,
)
from .common import (
    field,
    field_label,
    legal_form,
    legal_form_code,
    org_type,
    type_label,
)

BASE = "https://api.gleif.org/api/v1"
LEI_URN = "urn:lei:"
OPENCORPORATES = "https://opencorporates.com/companies/"
MAX_AGE = 7 * 86400
RATE_LIMITS = {60.0: 50}  # GLEIF asks for at most 60 a minute
BATCH = 100  # LEIs per filter[lei] request (keeps URLs short)
PAGE_SIZE = 200  # GLEIF's largest page
MEMO_SIZE = 4096  # records kept in memory, most recently seen
ACCEPT = "application/vnd.api+json"

register_prefix(LEI_URN, "lei:")

_LEI = re.compile(r"^[0-9A-Z]{18}[0-9]{2}$")
_OPENCORPORATES_ID = re.compile(r"^[a-z]{2}(_[a-z]{2})?/\S+$")

# GLEIF's categories, as kinds.
CATEGORIES = {
    "GENERAL": "legal entity",
    "BRANCH": "branch",
    "FUND": "fund",
    "SOLE_PROPRIETOR": "sole proprietor",
    "RESIDENT_GOVERNMENT_ENTITY": "government entity",
    "INTERNATIONAL_ORGANIZATION": "international organization",
}
# Other names: which become statements as well as aliases.
NAME_FIELDS = {
    "PREVIOUS_LEGAL_NAME": "previous_name",
    "TRADING_OR_OPERATING_NAME": "trading_name",
}
# Parent links in a record, as fields.
PARENTS = {"direct-parent": "direct_parent", "ultimate-parent": "ultimate_parent"}


def lei_resource(id: Resource | str) -> Resource:
    """A legal entity's Resource from its LEI ("5493001KJTIIGC8Y1R12", any
    case), "lei:<LEI>", or "urn:lei:<LEI>"."""
    if isinstance(id, Resource):
        return id
    text = str(id).strip()
    for prefix in (LEI_URN, "lei:"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
            break
    text = text.strip().upper()
    if not _LEI.match(text):
        raise ValueError(f"not an LEI: {id!r}")
    return Resource(LEI_URN + text)


def lei_of(resource: Resource) -> str | None:
    """An LEI Resource's code; None for anything else."""
    if resource.iri.startswith(LEI_URN):
        return resource.iri[len(LEI_URN) :]
    return None


def gleif_entity(
    record: Mapping[str, Any],
    related: Mapping[str, Any] | None = None,
) -> Entity:
    """A GLEIF lei-records resource (JSON:API's data object) as an Entity,
    with what was fetched of its relationships (see GleifSource._related)."""
    attributes = record.get("attributes") or {}
    entity_data = attributes.get("entity") or {}
    registration = attributes.get("registration") or {}
    subject = lei_resource(attributes.get("lei") or record.get("id", ""))
    claims: dict[Resource, list[Statement]] = {}

    def add(
        name: str,
        value: Value | None,
        qualifiers: tuple[tuple[Resource, Value], ...] = (),
    ) -> None:
        if value is None or value == "":
            return
        prop = field(name)
        claims.setdefault(prop, []).append(
            Statement(subject, prop, value, qualifiers=qualifiers),
        )

    labels, aliases = _names(entity_data)
    for other in entity_data.get("otherNames") or []:
        name = NAME_FIELDS.get(str(other.get("type") or ""))
        if name:
            add(name, str(other.get("name") or "").strip())
    add("status", str(entity_data.get("status") or "").lower())
    add("registration_status", str(registration.get("status") or "").lower())
    form = entity_data.get("legalForm") or {}
    form_id = str(form.get("id") or "").strip()
    # "8888" is the ELF list's "no code yet": the text in `other` says more.
    if form_id and form_id != "8888":
        add("legal_form", legal_form(form_id))
    elif form.get("other"):
        add("legal_form", str(form["other"]).strip())
    jurisdiction = str(entity_data.get("jurisdiction") or "")
    add("jurisdiction", subdivision(jurisdiction) or country(jurisdiction))
    address = entity_data.get("legalAddress") or {}
    add("country", country(address.get("country")))
    add("subdivision", subdivision(address.get("region")))
    add("city", str(address.get("city") or "").strip())
    add("legal_address", _address(address))
    add("headquarters_address", _address(entity_data.get("headquartersAddress")))
    registered = entity_data.get("registeredAt") or {}
    add("registration_authority", _id(registered.get("id") or registered.get("other")))
    add("registration_number", _id(entity_data.get("registeredAs")))
    created = str(entity_data.get("creationDate") or "")
    if re.match(r"^\d{4}-\d{2}-\d{2}", created):
        add("established", Time(created[:10], precision="day"))
    for code in attributes.get("bic") or []:
        add("bic", _id(code))
    for code in _listed(attributes.get("mic")):
        add("mic", _id(code))
    add("opencorporates_id", _id(attributes.get("ocid")))
    for successor in _successors(entity_data):
        add("successor", successor)
    add("lei", ExternalId(lei_of(subject)))

    for link, name in PARENTS.items():
        found = (related or {}).get(link) or {}
        if found.get("lei"):
            add(name, lei_resource(found["lei"]))
        elif found.get("reason"):
            reason = str(found["reason"])
            unknown = NoValue() if reason == "NO_KNOWN_PERSON" else SomeValue()
            add(name, unknown, ((field("exception_reason"), reason),))
    for child in (related or {}).get("direct-children") or []:
        add("direct_child", lei_resource(child))

    category = str(entity_data.get("category") or "").upper()
    kind = CATEGORIES.get(category) or (category.lower() if category else "")
    return Entity(
        subject,
        labels=labels,
        descriptions=_description(kind, address, entity_data),
        aliases=aliases,
        types=[org_type(kind)] if kind else [],
        claims=claims,
        modified=registration.get("lastUpdateDate"),
        raw={"record": dict(record), "related": dict(related or {})},
    )


def _names(
    entity_data: Mapping[str, Any],
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Labels (the legal name under "" and its language; alternative-
    language legal names under theirs) and aliases by language (other and
    transliterated names)."""
    labels: dict[str, str] = {}
    aliases: dict[str, list[str]] = {}
    legal = entity_data.get("legalName") or {}
    name = str(legal.get("name") or "").strip()
    if name:
        labels[""] = name
        if legal.get("language"):
            labels[str(legal["language"]).lower()] = name
    others = list(entity_data.get("otherNames") or []) + list(
        entity_data.get("transliteratedOtherNames") or [],
    )
    for other in others:
        value = str(other.get("name") or "").strip()
        language = str(other.get("language") or "").lower()
        if not value:
            continue
        if other.get("type") == "ALTERNATIVE_LANGUAGE_LEGAL_NAME" and (
            language and language not in labels
        ):
            labels[language] = value
        elif value not in labels.values():
            aliases.setdefault(language, [])
            if value not in aliases[language]:
                aliases[language].append(value)
    return labels, aliases


def _address(address: Mapping[str, Any] | None) -> str:
    """An address on one line: its lines, city, region and postal code, and
    country, each part once."""
    if not address:
        return ""
    lines = [str(line).strip() for line in address.get("addressLines") or []]
    region = " ".join(
        str(part).strip()
        for part in (address.get("region"), address.get("postalCode"))
        if part
    )
    parts = [*lines, address.get("city"), region, address.get("country")]
    shown: list[str] = []
    for part in parts:
        text = str(part or "").strip()
        if text and text not in shown:
            shown.append(text)
    return ", ".join(shown)


def _description(
    kind: str,
    address: Mapping[str, Any],
    entity_data: Mapping[str, Any],
) -> dict[str, str]:
    """remmi's description: its kind and where it's registered, with its
    status if not active ("legal entity in Munich, DE")."""
    text = kind or "legal entity"
    where = ", ".join(
        str(part).strip()
        for part in (address.get("city"), address.get("country"))
        if part
    )
    if where:
        text += f" in {where}"
    status = str(entity_data.get("status") or "ACTIVE").lower()
    if status != "active":
        text += f" ({status})"
    return {"en": text}


def _successors(entity_data: Mapping[str, Any]) -> list[Resource]:
    """Successor entities with LEIs (GLEIF's list, and its older single
    field)."""
    found = []
    candidates = list(entity_data.get("successorEntities") or [])
    if entity_data.get("successorEntity"):
        candidates.append(entity_data["successorEntity"])
    for successor in candidates:
        try:
            resource = lei_resource(str(successor.get("lei") or ""))
        except ValueError:
            continue
        if resource not in found:
            found.append(resource)
    return found


def _id(value: Any) -> ExternalId | None:
    text = str(value or "").strip()
    return ExternalId(text) if text else None


def _listed(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


class GleifSource(KnowledgeSource):
    """GLEIF's LEI records as a knowledge source, with search (see the
    module's notes).

    user_agent: your tool and how to reach you (optional, but kind). cache:
    a remmi ResponseCache. relationships: whether pulled entities get their
    parents and children (a request each; see the notes). max_children: the
    most direct children fetched per entity (GLEIF pages them, 200 a page;
    one page is fetched). timeout, retries, max_wait: as for remmi's
    ServiceClient."""

    name = "gleif"

    def __init__(
        self,
        *,
        user_agent: str | None = None,
        cache: Any = None,
        max_age: float = MAX_AGE,
        relationships: bool = True,
        max_children: int = PAGE_SIZE,
        timeout: tuple[float, float] = (10.0, 60.0),
        retries: int = 2,
        max_wait: float = 120.0,
        base: str = BASE,
    ) -> None:
        super().__init__(cache=cache, max_age=max_age)
        self._client = ServiceClient(
            base,
            headers={"Accept": ACCEPT},
            user_agent=user_agent,
            timeout=timeout,
            retries=retries,
            max_wait=max_wait,
            rate_limits=RATE_LIMITS,
            max_concurrent=1,
            label="GLEIF",
        )
        self._replies = TimedReplies(
            cache,
            self.name,
            kind="gleif",
            purpose="legal entity registry",
        )
        self.relationships = relationships
        self.max_children = max(0, min(int(max_children), PAGE_SIZE))
        # Records seen in this process, by LEI, most recent last.
        self._memo: OrderedDict[str, dict[str, Any]] = OrderedDict()
        # Legal forms' names, by ELF code.
        self._forms: dict[str, str] = {}

    def __repr__(self) -> str:
        return f"GleifSource({self._client.base_url!r})"

    # ----------------------------------------------------------- lookups

    def resource(self, id: Resource | str) -> Resource:
        """A legal entity by LEI ("lei:<LEI>", "urn:lei:<LEI>", or bare); a
        Resource, or another IRI, as it is."""
        if isinstance(id, Resource):
            return id
        text = str(id).strip()
        if text.startswith(("http://", "https://")) or (
            text.startswith("urn:") and not text.lower().startswith(LEI_URN)
        ):
            return Resource(text)
        return lei_resource(text)

    def search(
        self,
        text: str,
        *,
        legal_name_only: bool = False,
        country: str | None = None,
        status: str | None = None,
        category: str | None = None,
        limit: int = 20,
    ) -> list[Entity]:
        """Legal entities matching text, by GLEIF's full-text search (names,
        addresses, ids), or legal names only. country: an ISO 3166-1 alpha-2
        code (of the legal address). status: "active" or "inactive".
        category: GLEIF's ("GENERAL", "BRANCH", "FUND", ...). limit: at
        most this many (up to 200 a request).

        Entities as found, without parents and children (pull them for
        those: their records are already in hand)."""
        params = {
            "filter[entity.legalName]" if legal_name_only else "filter[fulltext]": text,
        }
        if country:
            params["filter[entity.legalAddress.country]"] = country.upper()
        if status:
            params["filter[entity.status]"] = status.upper()
        if category:
            params["filter[entity.category]"] = category.upper()
        found: list[Entity] = []
        page = 1
        size = max(1, min(limit, PAGE_SIZE))
        while len(found) < limit:
            reply = self._get_json(
                "/lei-records",
                {**params, "page[size]": str(size), "page[number]": str(page)},
            )
            records = reply.get("data") or []
            for record in records:
                self._remember(record)
                found.append(gleif_entity(record))
            pagination = (reply.get("meta") or {}).get("pagination") or {}
            if not records or page >= int(pagination.get("lastPage") or page):
                break
            page += 1
        return found[:limit]

    def fuzzy(self, text: str, *, limit: int = 10) -> list[Entity]:
        """Legal entities whose legal names are close to text, misspellings
        and all (GLEIF's fuzzy completions), best first: a request for the
        suggestions, and one for their records."""
        reply = self._get_json(
            "/fuzzycompletions",
            {"field": "entity.legalName", "q": text},
        )
        leis: list[str] = []
        for suggestion in reply.get("data") or []:
            data = (
                (suggestion.get("relationships") or {}).get("lei-records") or {}
            ).get(
                "data",
            ) or {}
            lei = str(data.get("id") or "").upper()
            if _LEI.match(lei) and lei not in leis:
                leis.append(lei)
        records = self._records(leis[:limit])
        return [gleif_entity(records[lei]) for lei in leis[:limit] if lei in records]

    # ----------------------------------------------------------- for pulls

    def fetch_entities(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Entity]:
        leis = [lei for lei in map(lei_of, resources) if lei]
        records = self._records(leis)
        found = []
        for lei in leis:
            if lei in records:
                record = records[lei]
                related = self._related(record) if self.relationships else {}
                found.append(gleif_entity(record, related))
        return found

    def fetch_stubs(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Stub]:
        records = self._records([lei for lei in map(lei_of, resources) if lei])
        stubs = []
        for resource in resources:
            lei = lei_of(resource)
            code = legal_form_code(resource)
            if lei is not None:
                if lei in records:
                    stubs.append(gleif_entity(records[lei]).stub())
            elif code is not None:
                name = self._legal_form_name(code)
                stubs.append(Stub(resource, labels={"": name or code}))
            elif is_place(resource):
                name = place_name(resource) or place_code(resource)
                stubs.append(Stub(resource, labels={"": name}))
            elif type_label(resource) is not None:
                stubs.append(Stub(resource, labels={"en": type_label(resource)}))
        return stubs

    def fetch_properties(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[PropertyInfo]:
        found = []
        for resource in resources:
            label = field_label(resource)
            if label is not None:
                found.append(PropertyInfo(resource, labels={"en": label}))
        return found

    def entity_to_cache(self, entity: Entity) -> Any:
        return entity.raw

    def entity_from_cache(self, data: Any) -> Entity:
        return gleif_entity(data["record"], data.get("related"))

    def same_as_of(self, entity: Entity) -> set[Resource]:
        """Its OpenCorporates company, when GLEIF names one ("gb/00102498")."""
        found = set()
        for value in entity.values(field("opencorporates_id")):
            text = str(value).strip().lower()
            if _OPENCORPORATES_ID.match(text):
                found.add(Resource(OPENCORPORATES + text))
        return found

    # ----------------------------------------------------------- requests

    def _records(self, leis: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Records by LEI, from memory or GLEIF (BATCH to a request); LEIs
        GLEIF doesn't know are left out."""
        wanted = list(dict.fromkeys(lei.upper() for lei in leis))
        found = {lei: self._memo[lei] for lei in wanted if lei in self._memo}
        missing = [lei for lei in wanted if lei not in found]
        for batch in batched(missing, BATCH):
            reply = self._client.request(
                "GET",
                "/lei-records",
                params={
                    "filter[lei]": ",".join(batch),
                    "page[size]": str(len(batch)),
                },
                use_cache=False,  # the source's cache holds entities
            )
            for record in reply.get("data") or []:
                lei = self._remember(record)
                if lei:
                    found[lei] = record
        return found

    def _related(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """What a record's relationship links lead to: each parent's LEI
        (its record remembered) or reporting exception's reason, and the
        first page of direct children's LEIs, with GLEIF's total."""
        links = record.get("relationships") or {}
        related: dict[str, Any] = {}
        for link in PARENTS:
            targets = (links.get(link) or {}).get("links") or {}
            if targets.get("lei-record"):
                reply = self._follow(targets["lei-record"])
                parent = (reply or {}).get("data") or {}
                lei = self._remember(parent) if parent else None
                if lei:
                    related[link] = {"lei": lei}
            elif targets.get("reporting-exception"):
                reply = self._follow(targets["reporting-exception"])
                attributes = ((reply or {}).get("data") or {}).get("attributes") or {}
                if attributes.get("reason"):
                    related[link] = {"reason": str(attributes["reason"])}
        children = ((links.get("direct-children") or {}).get("links") or {}).get(
            "related",
        )
        if children and self.max_children:
            reply = self._follow(
                children,
                {"page[size]": str(self.max_children), "page[number]": "1"},
            )
            leis = [self._remember(child) for child in (reply or {}).get("data") or []]
            related["direct-children"] = [lei for lei in leis if lei]
            pagination = ((reply or {}).get("meta") or {}).get("pagination") or {}
            related["direct-children-total"] = int(
                pagination.get("total") or len(related["direct-children"]),
            )
        return related

    def _follow(
        self,
        url: str,
        params: Mapping[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """A relationship link's reply; None when it leads nowhere (a 404)
        or away from GLEIF's API."""
        if not url.startswith(self._client.base_url):
            return None
        try:
            return self._client.request(
                "GET",
                url,
                params=dict(params or {}),
                use_cache=False,
            )
        except ServiceError as error:
            if error.status == 404:
                return None
            raise

    def _remember(self, record: Mapping[str, Any]) -> str | None:
        """Keep a record in memory; its LEI (None for anything else)."""
        attributes = record.get("attributes") or {}
        lei = str(attributes.get("lei") or record.get("id") or "").upper()
        if not _LEI.match(lei):
            return None
        self._memo[lei] = dict(record)
        self._memo.move_to_end(lei)
        while len(self._memo) > MEMO_SIZE:
            self._memo.popitem(last=False)
        return lei

    def _legal_form_name(self, code: str) -> str | None:
        """A legal form's name (in English where GLEIF has it, else its
        first), from GLEIF's ELF list; None when GLEIF doesn't know it."""
        if code not in self._forms:
            reply = self._follow(f"{self._client.base_url}/entity-legal-forms/{code}")
            attributes = ((reply or {}).get("data") or {}).get("attributes") or {}
            names = []
            for entry in attributes.get("names") or []:
                name = entry.get("localName") or entry.get("name") or ""
                language = str(entry.get("languageCode") or entry.get("language") or "")
                if name:
                    names.append((language.lower(), str(name)))
            english = [name for language, name in names if language.startswith("en")]
            chosen = english[0] if english else (names[0][1] if names else "")
            self._forms[code] = chosen
        return self._forms[code] or None

    def _get_json(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        """A search's reply, cached for max_age."""
        address = f"{self._client.url(path)}?{urlencode(sorted(params.items()))}"

        def fetch() -> str:
            reply = self._client.request("GET", path, params=params, use_cache=False)
            return json.dumps(reply)

        return json.loads(self._replies.get(address, self.max_age, fetch))
