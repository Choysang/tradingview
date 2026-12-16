"""HTTP compatibility checks that do not need a database."""
import json
from collections import Counter
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID

import pytest
from fastapi import Request

from pulse import contracts
from pulse.api import routes_ext_a, routes_ext_b, routes_ext_c
from pulse.api.envelope import ApiError


def request(**params):
    return Request({"type": "http", "query_string": urlencode(params, doseq=True).encode()})


def test_registry_loads_each_schema_once_and_reuses_it_for_queries(monkeypatch):
    reads = Counter()
    read = Path.read_text

    def counted(path, *args, **kwargs):
        if path.name.endswith(".schema.json"):
            reads[path.name] += 1
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted)
    contracts.validator.cache_clear()
    contracts._registry.cache_clear()
    contracts.v3_schema.cache_clear()
    contracts._backfills.cache_clear()
    contracts.validator("ResponseMeta")
    contracts.validator("LiveScreenerResponse", contracts.backfill_id("live"))
    contracts.validator("queryJobRunsRequest", contracts.EXT_ID)
    for _ in range(2):
        assert routes_ext_b.params_of("listSavedScreens", request(**{"page.limit": "5"})) == {"page": {"limit": 5}}
    assert reads["extension.schema.json"] == reads["backfill_live.schema.json"] == 1
    assert max(reads.values()) == 1
    with pytest.raises(KeyError, match="unknown contract definition"):
        contracts.validator("NoSuchRequest")
    with pytest.raises(KeyError):
        contracts.validator("ResponseMeta", "urn:missing")


def test_valid_array_and_nullable_parameter_shapes():
    scope = json.dumps({"scope_kind": "market", "scope_key": "main", "membership_snapshot_id": None})
    req = request(scope=scope, accepted_schema_versions=["3.0.0", '["3.1.0"]'])
    assert routes_ext_a.params_of("streamRegisteredUpdates", req)["accepted_schema_versions"] == ["3.0.0", "3.1.0"]
    iid = str(UUID(int=1))
    params = routes_ext_c.query_params("listTradePlans", request(instrument_id=iid, page='{"limit":3}'))
    assert params == {"instrument_id": iid, "account_id": None, "page": {"limit": 3}}


@pytest.mark.parametrize("parse, op", [
    (routes_ext_a.params_of, "queryMarketToday"),
    (routes_ext_b.params_of, "listSavedScreens"),
    (routes_ext_c.query_params, "listTradePlans"),
])
def test_unknown_parameters_return_sorted_field_errors(parse, op):
    with pytest.raises(ApiError) as exc:
        parse(op, request(z=1, a=2))
    assert (exc.value.status, exc.value.code) == (400, "INVALID_CONTRACT")
    assert [(e["path"], e["code"]) for e in exc.value.field_errors] == [
        ("/a", "unknown_parameter"), ("/z", "unknown_parameter")
    ]


@pytest.mark.parametrize("params", [
    {"page": "text", "page.limit": "3"},
    {"page": "[]", "page.limit": "3"},
    {"page.limit": "--12"},
    {"page.limit": "²"},
    {"page.limit": "0"},
    {"page.limit": "9" * 5000},
    {"page": "{"},
])
def test_invalid_dotted_parameters_are_client_errors(params):
    with pytest.raises(ApiError) as exc:
        routes_ext_b.params_of("listSavedScreens", request(**params))
    assert (exc.value.status, exc.value.code) == (400, "INVALID_CONTRACT")


def test_extension_integer_filters_use_the_schema_including_nullable_refs():
    uid = str(UUID(int=1))
    query = request(strategy_id=uid, strategy_version="3")
    assert routes_ext_b.params_of("queryStrategyVersion", query)["strategy_version"] == 3
    filters = request(release_id=uid, scope=json.dumps({"scope_kind": "market", "scope_key": "main", "membership_snapshot_id": None}),
                      window=json.dumps({"start": "2026-11-01T00:00:00Z", "end": "2026-11-02T00:00:00Z"}),
                      cluster_id=uid, cluster_revision="2", page='{"limit":2}')
    assert routes_ext_c.query_params("queryEventClusters", filters)["cluster_revision"] == 2


def test_registration_refuses_different_content_under_an_existing_version():
    from unittest.mock import Mock

    from pulse.application.bootstrap import _register_schema

    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {"schema_hash": "different"}
    with pytest.raises(RuntimeError, match="differs"):
        _register_schema(conn, contracts.EXT_ID, contracts.schema(contracts.EXT_ID)["x-contract-version"], "additive-extension-of-v3")
    assert conn.execute.call_count == 1


@pytest.mark.parametrize("invalid", [[], None, {}, {"a": -1}, {"a": True}, {"a": 1.2}, {"a": "2"}, {"a": 10**30}])
def test_malformed_ranking_cursor_is_a_client_error(invalid):
    from uuid import uuid4

    from pulse.api.routes_decision import _enc, _ranking_page

    ranking, release = uuid4(), uuid4()
    doc = {"r": str(ranking), "rel": str(release), **invalid} if isinstance(invalid, dict) else invalid
    with pytest.raises(ApiError) as error:
        _ranking_page(None, ranking, _enc(doc), release)
    assert (error.value.status, error.value.code) == (400, "CURSOR_INVALID")


def test_ranking_cursor_checks_release_before_reading_page():
    from uuid import uuid4

    from pulse.api.routes_decision import _enc, _ranking_page

    ranking = uuid4()
    cursor = _enc({"r": str(ranking), "rel": str(uuid4()), "a": 2})
    with pytest.raises(ApiError) as error:
        _ranking_page(None, ranking, cursor, uuid4())
    assert (error.value.status, error.value.code) == (409, "CURSOR_RELEASE_MISMATCH")
