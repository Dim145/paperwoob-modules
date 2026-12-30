"""Our patch of the scaleway module, on answers shaped like its billing API."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal, getcontext
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from conftest import REPOSITORY
from woob.capabilities.base import NotAvailable, empty
from woob.core.modules import ModulesLoader


def money(units: int, nanos: int = 0) -> dict[str, Any]:
    return {"currency_code": "EUR", "units": units, "nanos": nanos}


def invoice(number: int, **changes: Any) -> dict[str, Any]:
    return {
        "id": f"invoice-{number}",
        "organization_name": "Example",
        "start_date": "2026-11-01T00:00:00Z",
        "stop_date": "2026-12-01T00:00:00Z",
        "issued_date": "2026-12-02T08:00:00Z",
        "due_date": "2027-01-01T00:00:00Z",
        "total_untaxed": money(10),
        "total_taxed": money(12),
        "total_tax": money(2),
        "state": "paid",
        "number": number,
        "seller_name": "Scaleway",
        **changes,
    }


@pytest.fixture
def documents(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Runs ``iter_documents`` against a simulated API, through woob's browser."""
    ModulesLoader(str(REPOSITORY / "modules")).get_or_load_module("scaleway")
    from woob_modules.scaleway.browser import ScalewayBrowser  # noqa: PLC0415

    def run(invoices: list[dict[str, Any]]) -> tuple[list[Any], list[int]]:
        pages: list[int] = []

        def send(_self: Any, request: requests.PreparedRequest, **_: Any) -> requests.Response:
            address = urlsplit(str(request.url))
            assert address.path == "/billing/v2beta1/invoices"
            query = {name: int(values[0]) for name, values in parse_qs(address.query).items()}
            assert set(query) == {"page", "page_size"}
            pages.append(query["page"])
            start = (query["page"] - 1) * query["page_size"]
            response = requests.Response()
            response.status_code = 200
            response.request = request
            response.url = str(request.url)
            page = invoices[start : start + query["page_size"]]
            answer = {"total_count": len(invoices), "invoices": page}
            response._content = json.dumps(answer).encode()
            return response

        monkeypatch.setattr(requests.Session, "send", send)
        secret = SimpleNamespace(get=lambda: "generated")
        browser = ScalewayBrowser({"access_key": secret, "secret_key": secret})
        return list(browser.iter_documents()), pages

    return run


def test_an_invoice_without_dates_does_not_stop_the_others(documents: Any) -> None:
    missing = dict.fromkeys(("start_date", "stop_date", "issued_date", "due_date"))
    found, _ = documents([invoice(1, due_date=None), invoice(2, **missing), invoice(3)])
    assert [item.id for item in found] == ["invoice-1", "invoice-2", "invoice-3"]
    assert found[0].duedate is NotAvailable
    assert found[0].label == "20261202 invoice Scaleway #1 - Example - 2026-11"
    assert empty(found[1].date)
    assert found[1].label == "undated invoice Scaleway #2 - Example - no period"
    assert found[2].duedate.date() == date(2027, 1, 1)


def test_every_page_is_read(documents: Any) -> None:
    found, pages = documents([invoice(number) for number in range(120)])
    assert len({item.id for item in found}) == 120
    assert pages == [1, 2, 3]


def test_no_invoice(documents: Any) -> None:
    assert documents([]) == ([], [1])


def test_amounts_are_exact(documents: Any) -> None:
    precision = getcontext().prec
    found, _ = documents([invoice(1, total_taxed=money(12345, 670000000), total_tax=None)])
    assert found[0].total_price == Decimal("12345.67")
    assert found[0].currency == "EUR"
    assert empty(found[0].vat)
    assert getcontext().prec == precision


def test_drafts_are_skipped(documents: Any) -> None:
    found, _ = documents([invoice(1, state="draft"), invoice(2, state="outdated"), invoice(3)])
    assert [item.id for item in found] == ["invoice-3"]
