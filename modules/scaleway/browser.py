# Copyright(C) 2022      Jeremy Demange (scrapfast.io)
#
# This file is part of a woob module.
#
# This woob module is free software: you can redistribute it and/or modify
# it under the terms of the GNU Lesser General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This woob module is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Lesser General Public License for more details.
#
# You should have received a copy of the GNU Lesser General Public License
# along with this woob module. If not, see <http://www.gnu.org/licenses/>.
#
# Modified by the paperwoob contributors on 2026-12-30: missing dates and
# amounts, every page of invoices, amounts no longer rounded to 6 digits.

import base64
import decimal
from datetime import datetime

import requests

from woob.browser import URL, LoginBrowser, StatesMixin
from woob.capabilities.base import NotAvailable
from woob.capabilities.bill import Bill, Subscription


def parse_date(value):
    # Every date of an invoice is optional in the API.
    return datetime.fromisoformat(value) if value else NotAvailable


def parse_money(value):
    # Cf https://pkg.go.dev/github.com/scaleway/scaleway-sdk-go/scw#Money for detail on expressing amounts
    # NB: using `decimal` to remove rounding errors etc...
    if not value:
        return NotAvailable
    return decimal.Decimal(value["units"]) + decimal.Decimal(value["nanos"]) / decimal.Decimal("1000000000")


class ScalewayBrowser(LoginBrowser, StatesMixin):
    BASEURL = "https://api.scaleway.com"
    TIMEOUT = 60
    PAGE_SIZE = 50

    login = URL(r"/account/v1/jwt")
    apikey = URL(r"iam/v1alpha1/api-keys/(?P<accessKey>*)")
    invoices = URL(r"/billing/v2beta1/invoices")

    def __init__(self, config, *args, **kwargs):
        super().__init__("login", "password", *args, **kwargs)
        self.config = config
        self.access_key = self.config["access_key"].get()
        self.secret_key = self.config["secret_key"].get()

    def build_request(self, *args, **kwargs) -> requests.Request:
        kwargs.setdefault("headers", {})["X-Auth-Token"] = self.secret_key
        return super().build_request(*args, **kwargs)

    def get_subscription_list(self):
        # self.profile.go(idAccount=self.idaccount)
        self.apikey.go(accessKey=self.access_key)
        result = self.response.json()
        sub = Subscription()
        sub.id = result["access_key"]
        sub.subscriber = sub.label = result["description"]
        yield sub

    def iter_invoices(self):
        page = 1
        seen = 0
        while True:
            self.invoices.go(params={"page": page, "page_size": self.PAGE_SIZE})
            result = self.response.json()
            yield from result["invoices"]
            seen += len(result["invoices"])
            if not result["invoices"] or seen >= result["total_count"]:
                return
            page += 1

    def iter_documents(self, subscription=""):
        for invoice in self.iter_invoices():
            if invoice["state"] in ["draft", "outdated"]:
                continue
            bouleEt = Bill()
            bouleEt.currency = (invoice["total_taxed"] or {}).get("currency_code", NotAvailable)
            bouleEt.startdate = parse_date(invoice["start_date"])
            bouleEt.finishdate = parse_date(invoice["stop_date"])
            bouleEt.duedate = parse_date(invoice["due_date"])
            bouleEt.date = parse_date(invoice["issued_date"])
            bouleEt.id = invoice["id"]
            bouleEt.total_price = parse_money(invoice["total_taxed"])
            bouleEt.vat = parse_money(invoice["total_tax"])
            bouleEt.pre_tax_price = parse_money(invoice["total_untaxed"])
            bouleEt.url = f"https://api.scaleway.com/billing/v2beta1/invoices/{bouleEt.id}/download"
            bouleEt.format = "pdf"
            bouleEt.label = "{} invoice {} #{} - {} - {}".format(
                bouleEt.date.strftime("%Y%m%d") if bouleEt.date else "undated",
                invoice["seller_name"],
                invoice["number"],
                invoice["organization_name"],
                bouleEt.startdate.strftime("%Y-%m") if bouleEt.startdate else "no period",
            )
            yield bouleEt

    def download_document(self, document):
        json_doc = self.open(document.url).json()
        b64_content = json_doc.get("content", None)
        content = None
        if b64_content:
            content = base64.b64decode(b64_content)
        return content
