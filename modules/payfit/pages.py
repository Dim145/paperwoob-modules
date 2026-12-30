# Copyright(C) 2021      Florent Fourcot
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
# Modified by the paperwoob contributors on 2026-12-30: PayFit's current login
# (Auth0, with a code by e-mail, SMS or application) and its current API.

import json
import re
from base64 import b64decode
from calendar import monthrange
from datetime import date
from functools import cached_property
from urllib.parse import urlsplit

from woob.browser.filters.standard import CleanText
from woob.browser.pages import HTMLPage, JsonPage
from woob.capabilities.bill import Document, DocumentTypes, Subscription
from woob.exceptions import BrowserUnavailable


class LoginPage(HTMLPage):
    """A screen of PayFit's login, hosted by Auth0.

    PayFit draws some screens itself, from data given in a script of the page;
    Auth0 draws the others as ordinary forms.
    """

    CONTEXT = re.compile(r"universal_login_context\s*=[^;]*?atob\(\s*[\"']([A-Za-z0-9+/=]+)[\"']")

    @cached_property
    def context(self):
        found = self.CONTEXT.search(self.text)
        return json.loads(b64decode(found[1])) if found else {}

    @property
    def screen(self):
        """Name of the screen, from its address: /u/login/password is login-password."""
        return urlsplit(self.url).path.removeprefix("/u/").strip("/").replace("/", "-")

    def _get(self, *keys):
        value = self.context
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return value

    def get_fields(self):
        """Hidden fields the screen sends back."""
        if self.context:
            return {"state": self._get("transaction", "state")}
        for form in self.doc.xpath('//form[.//input[@name="state"]]'):
            return {el.get("name"): el.get("value", "") for el in form.xpath('.//input[@type="hidden"][@name]')}
        raise BrowserUnavailable(f"PayFit's login screen {self.screen} has no form")

    def get_error(self):
        """Code and text of the error the screen shows."""
        for error in self._get("transaction", "errors") or ():
            return error.get("code") or "unknown", error.get("message") or ""
        for el in self.doc.xpath("//*[@data-error-code]"):
            return el.get("data-error-code") or "unknown", CleanText(".")(el)
        return None, ""

    def has_captcha(self):
        return bool(
            "captcha" in self.screen
            or self._get("screen", "captcha")
            or self.doc.xpath('//input[@name="captcha"] | //*[@data-captcha-provider]')
        )

    def can_remember_browser(self):
        return bool(
            self._get("screen", "data", "show_remember_device") or self.doc.xpath('//input[@name="rememberBrowser"]')
        )


class AccountsPage(JsonPage):
    def iter_subscriptions(self):
        for element in self.doc:
            account = element["account"]
            # The other accounts administrate a company.
            if account.get("userRole") != "employee" or not account.get("employeeId"):
                continue
            if element.get("isBlocked"):
                self.logger.warning("PayFit blocks one of the accounts: it is left out")
                continue

            subscription = Subscription(f"{account['employeeId']}-{account['companyId']}")
            company = element.get("companyInfo") or {}
            subscription.label = company.get("name") or company.get("loginDescription") or "PayFit"
            subscription._account = element
            yield subscription


class PayslipsPage(JsonPage):
    def iter_documents(self, subscription):
        for payslip in sorted(self.doc, key=lambda element: element["payPeriod"], reverse=True):
            if not payslip.get("payslipFileId"):
                continue
            # Months are counted from January 2015, which is number 1.
            year, month = divmod(payslip["payPeriod"] - 1, 12)
            year, month = year + 2015, month + 1

            document = Document(f"{payslip['payslipFileId']}-{subscription.id}")
            document.date = date(year, month, monthrange(year, month)[1])
            document.label = f"Bulletin de paie {year}-{month:02}"
            document.type = DocumentTypes.PAYSLIP
            document.format = "pdf"
            document._file_id = payslip["payslipFileId"]
            document._account = subscription._account
            yield document


class FileLinkPage(JsonPage):
    def get_link(self):
        """Temporary address of a file, which needs no token."""
        link = self.doc["url"]
        if self.doc.get("signMethod") != "aws":
            link = f"{self.browser.BASEURL}files{link}"
        if urlsplit(link).scheme != "https":
            raise BrowserUnavailable("PayFit gave an unexpected address for a file")
        return link
