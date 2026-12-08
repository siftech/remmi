"""CelesTrak and Space-Track against fakes: queries, CSV as frames, catalog
records as entities, caching as long as data stays current, and each
service's rules (CelesTrak's: never repeat a refusal, rest after server
errors; Space-Track's: one login, its budget, sessions renewed)."""

import pytest

pytest.importorskip("pandas")

from remmi import ResponseCache, ServiceError  # noqa: E402
from remmi.knowledge import ExternalId, Quantity, Resource, Time  # noqa: E402
from remmi.space import CelesTrakClient, SpaceTrackClient, norad  # noqa: E402
from remmi.space.common import COUNTRY, DEGREE, MINUTE, SITE, SPACE  # noqa: E402
from remmi.space.spacetrack import query_path  # noqa: E402

GP_CSV = (
    "OBJECT_NAME,OBJECT_ID,EPOCH,MEAN_MOTION,ECCENTRICITY,INCLINATION,NORAD_CAT_ID\n"
    "ISS (ZARYA),1998-067A,2026-12-05T08:00:00.000000,15.5,0.0005,51.64,25544\n"
)
CELESTRAK_SATCAT_CSV = (
    "OBJECT_NAME,OBJECT_ID,NORAD_CAT_ID,OBJECT_TYPE,OPS_STATUS_CODE,OWNER,"
    "LAUNCH_DATE,LAUNCH_SITE,DECAY_DATE,PERIOD,INCLINATION,APOGEE,PERIGEE,RCS\n"
    "ISS (ZARYA),1998-067A,25544,PAY,+,ISS,1998-11-20,TYMSC,,92.9,51.64,422,416,399.05\n"
)


class Reply:
    def __init__(self, text, status=200, headers=None):
        self.text, self.status_code, self.headers = text, status, headers or {}
        self.content = text.encode()

    def json(self):
        raise ValueError("not JSON")


class Fake:
    """A session answering by path with scripted replies (the last one
    repeats), recording what was sent."""

    def __init__(self, routes):
        self.routes = {path: list(replies) for path, replies in routes.items()}
        self.sent = []

    def _answer(self, method, url, options):
        self.sent.append((method, url, options))
        for path, replies in self.routes.items():
            if path in url:
                reply = replies[0] if len(replies) == 1 else replies.pop(0)
                return reply if isinstance(reply, Reply) else Reply(reply)
        return Reply("", 404)

    def get(self, url, **options):
        return self._answer("GET", url, options)

    def post(self, url, **options):
        return self._answer("POST", url, options)


class Clock:
    def __init__(self):
        self.now, self.waits = 1000.0, []

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


def wire(client, fake, clock, wall=None):
    """Point a catalog client's ServiceClient at a fake, on a fake clock;
    wall: a fake wall clock for its cache's ages."""
    client._client._session = lambda: fake
    client._client._sleep = clock.sleep
    client._client._clock = lambda: clock.now
    client._client._random = lambda: 0.0
    if wall is not None:
        client._replies.clock = lambda: wall[0]
        client._clock = lambda: wall[0]


# ----------------------------------------------------------- CelesTrak


def celestrak(routes, cache=None, wall=None):
    client = CelesTrakClient(user_agent="remmi-tests/1.0", cache=cache)
    fake, clock = Fake(routes), Clock()
    wire(client, fake, clock, wall)
    return client, fake, clock


def test_celestrak_gp_as_a_frame_one_request_per_number():
    client, fake, _ = celestrak({"gp.php": [GP_CSV]})
    table = client.gp([25544, 25545])
    assert len(fake.sent) == 2  # CelesTrak takes one CATNR per request
    params = fake.sent[0][2]["params"]
    assert params == {"CATNR": "25544", "FORMAT": "csv"}  # CSV: a third of JSON's size
    assert table["MEAN_MOTION"].dtype.kind == "f"
    assert str(table["EPOCH"].dt.tz) == "UTC"
    assert table["OBJECT_ID"][0] == "1998-067A"  # ids stay text
    client.gp(group="stations")
    assert fake.sent[-1][2]["params"] == {"GROUP": "stations", "FORMAT": "csv"}
    with pytest.raises(ValueError, match="exactly one"):
        client.gp(25544, group="stations")


def test_celestrak_replies_are_kept_until_the_next_update(tmp_path):
    wall = [1_000_000.0]
    client, fake, _ = celestrak(
        {"gp.php": [GP_CSV]},
        cache=ResponseCache(tmp_path / "cache.sqlite"),
        wall=wall,
    )
    client.gp(group="stations")
    client.gp(group="stations")
    assert len(fake.sent) == 1  # within the 2-hour update: not asked again
    wall[0] += 2 * 3600 + 1
    client.gp(group="stations")
    assert len(fake.sent) == 2


def test_celestrak_refusals_are_never_repeated_and_server_errors_pause_it():
    client, fake, clock = celestrak({"gp.php": [Reply("Forbidden", 403)]})
    with pytest.raises(ServiceError, match="403"):
        client.gp(group="active")
    assert len(fake.sent) == 1  # no retry
    client, fake, clock = celestrak({"gp.php": [Reply("down", 503)]})
    with pytest.raises(ServiceError, match="503"):
        client.gp(group="active")
    assert len(fake.sent) == 1
    with pytest.raises(ServiceError, match="asked to wait 900s") as raised:
        client.gp(group="active")  # 15 minutes' rest, as CelesTrak asks
    assert raised.value.retry_after == 900 and len(fake.sent) == 1


def test_celestrak_messages_and_nothing_found():
    client, _, _ = celestrak({"gp.php": ["No GP data found"]})
    assert client.gp(name="NOTHING").empty
    client, _, _ = celestrak({"gp.php": ["Invalid query: GROUP"]})
    with pytest.raises(ServiceError, match="Invalid query"):
        client.gp(group="?")


def test_catalog_records_become_entities_with_typed_values():
    client, _, _ = celestrak({"records.php": [CELESTRAK_SATCAT_CSV]})
    pulled = client.pull([25544])
    iss = pulled.entity(25544)
    assert iss.resource == Resource("urn:norad:25544") == norad("norad:25544")
    assert iss.label() == "ISS (ZARYA)" and iss.id == "norad:25544"
    assert (
        iss.value(SPACE + "object_type") == "PAYLOAD"
    )  # CelesTrak's PAY, in one vocabulary
    assert iss.value(SPACE + "cospar_id") == ExternalId("1998-067A")
    assert iss.value(SPACE + "launch_date") == Time("1998-11-20", precision="day")
    assert iss.value(SPACE + "period").unit == MINUTE
    assert iss.value(SPACE + "inclination") == Quantity(
        type(iss.value(SPACE + "period").amount)("51.64"),
        unit=DEGREE,
    )
    assert iss.value(SPACE + "owner") == Resource(COUNTRY + "ISS")
    assert iss.value(SPACE + "decay_date") is None  # still up
    assert pulled.stub(Resource(SITE + "TYMSC")).label() == "TYMSC"  # no names here
    assert pulled.label(SPACE + "apogee") == "apogee"


# ----------------------------------------------------------- Space-Track


SPACETRACK_SATCAT_CSV = (
    "INTLDES,NORAD_CAT_ID,OBJECT_TYPE,SATNAME,COUNTRY,LAUNCH,SITE,DECAY,PERIOD,"
    "INCLINATION,APOGEE,PERIGEE,RCS_SIZE\n"
    "1998-067A,25544,PAYLOAD,ISS (ZARYA),ISS,1998-11-20,TTMTR,,92.9,51.64,422,416,LARGE\n"
)


def space_track(routes, cache=None, wall=None):
    client = SpaceTrackClient(
        identity="analyst@example.org",
        password="s3cret",
        user_agent="remmi-tests/1.0",
        cache=cache,
    )
    fake, clock = Fake({"/ajaxauth/login": [""], **routes}), Clock()
    wire(client, fake, clock, wall)
    return client, fake, clock


def test_space_track_logs_in_once_and_never_shows_the_password():
    client, fake, _ = space_track({"/class/gp/": [GP_CSV]})
    client.gp([25544])
    client.gp([25545])
    logins = [sent for sent in fake.sent if "/ajaxauth/login" in sent[1]]
    assert len(logins) == 1
    assert logins[0][2]["data"] == {
        "identity": "analyst@example.org",
        "password": "s3cret",
    }
    assert "s3cret" not in repr(client)
    query = fake.sent[1][1]
    assert query.endswith(
        "/basicspacedata/query/class/gp/NORAD_CAT_ID/25544/format/csv/emptyresult/show",
    )


def test_space_track_logs_in_again_when_its_session_expires():
    client, fake, _ = space_track(
        {"/class/satcat/": [Reply("Unauthorized", 401), SPACETRACK_SATCAT_CSV]},
    )
    client._client.retries = 0
    table = client.satcat([25544])
    assert table["SATNAME"][0] == "ISS (ZARYA)"
    assert sum("/ajaxauth/login" in sent[1] for sent in fake.sent) == 2


def test_space_track_login_failures_say_so():
    client, _, _ = space_track({})
    client._client._session().routes["/ajaxauth/login"] = ['{"Login":"Failed"}']
    with pytest.raises(ServiceError, match="login failed"):
        client.gp([25544])


def test_space_track_keeps_under_its_budget():
    client, fake, clock = space_track({"/class/gp/": [GP_CSV]})
    client._client.max_wait = 3600 * 2
    for number in range(30):
        client.gp([number])
    host = client._client._host(client._client.url())
    assert host.limits == {60.0: 25, 3600.0: 250}
    # 31 requests (a login, 30 queries): the 26th waits for the minute to turn.
    assert clock.waits and clock.waits[0] == pytest.approx(60.0)


def test_query_paths_in_space_tracks_syntax():
    path = query_path(
        "GP_History",
        {
            "norad_cat_id": [25544, 25545],
            "EPOCH": "2026-01-01--2026-02-01",
            "DECAY_DATE": None,
        },
        orderby="EPOCH asc",
        limit=10,
    )
    assert path == (
        "/basicspacedata/query/class/gp_history/NORAD_CAT_ID/25544,25545"
        "/EPOCH/2026-01-01--2026-02-01/DECAY_DATE/null-val/orderby/EPOCH%20asc"
        "/limit/10/format/csv/emptyresult/show"
    )
    assert "%3Enow-30" in query_path("gp", {"EPOCH": ">now-30"})  # > encoded


def test_history_of_a_period_over_is_kept_for_good(tmp_path):
    wall = [1_000_000.0]
    client, fake, _ = space_track(
        {"/class/gp_history/": [GP_CSV]},
        cache=ResponseCache(tmp_path / "cache.sqlite"),
        wall=wall,
    )
    client.gp_history(25544, "2020-01-01", "2020-02-01")
    wall[0] += 365 * 86400  # a year on: still kept
    client.gp_history(25544, "2020-01-01", "2020-02-01")
    queries = [sent for sent in fake.sent if "/class/" in sent[1]]
    assert len(queries) == 1
    assert "/EPOCH/2020-01-01--2020-02-01/" in queries[0][1]
    assert "/orderby/EPOCH%20asc/" in queries[0][1]


def test_space_track_names_owners_and_sites_for_stubs():
    client, fake, _ = space_track(
        {
            "/class/satcat/": [SPACETRACK_SATCAT_CSV],
            "/class/boxscore/": [
                "COUNTRY,SPADOC_CD\nINTERNATIONAL SPACE STATION,ISS\n"
            ],
            "/class/launch_site/": [
                "SITE_CODE,LAUNCH_SITE\nTTMTR,Tyuratam Missile and Space Center\n"
            ],
        },
    )
    pulled = client.pull([25544])
    iss = pulled.entity("25544")
    assert iss.value(SPACE + "rcs_size") == "LARGE"
    assert pulled.label(Resource(COUNTRY + "ISS")) == "INTERNATIONAL SPACE STATION"
    assert pulled.label(Resource(SITE + "TTMTR")) == "Tyuratam Missile and Space Center"
    with pytest.raises(ValueError, match="identity and password"):
        SpaceTrackClient(identity="", password="")


def test_numbers_go_100_to_a_query():
    client, fake, _ = space_track({"/class/satcat/": [SPACETRACK_SATCAT_CSV]})
    client.satcat(range(1, 251))
    queries = [sent[1] for sent in fake.sent if "/class/satcat/" in sent[1]]
    assert [
        query.split("NORAD_CAT_ID/")[1].split("/")[0].count(",") + 1
        for query in queries
    ] == [
        100,
        100,
        50,
    ]
