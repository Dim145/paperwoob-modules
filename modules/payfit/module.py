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

from woob.capabilities.base import find_object
from woob.capabilities.bill import (
    CapDocument,
    Document,
    DocumentCategory,
    DocumentNotFound,
    DocumentTypes,
    SubscriptionNotFound,
)
from woob.tools.backend import BackendConfig, Module
from woob.tools.value import ValueBackendPassword, ValueTransient

from .browser import PayFitBrowser


__all__ = ["PayFitModule"]


class PayFitModule(Module, CapDocument):
    NAME = "payfit"
    DESCRIPTION = "PayFit"
    MAINTAINER = "Florent Fourcot"
    EMAIL = "woob@flo.fourcot.fr"
    LICENSE = "LGPLv3+"

    BROWSER = PayFitBrowser
    CONFIG = BackendConfig(
        ValueBackendPassword("login", label="Your Email address", masked=False, regexp=".+@.+"),
        ValueBackendPassword("password", label="Password"),
        ValueTransient("code", regexp=r"\s*(\d\s*){6}"),
        ValueTransient("request_information"),
    )

    accepted_document_types = (DocumentTypes.PAYSLIP,)
    document_categories = {DocumentCategory.SAFE_DEPOSIT_BOX}

    def create_default_browser(self):
        return self.create_browser(self.config, self.config["login"].get(), self.config["password"].get())

    def iter_subscription(self):
        return self.browser.iter_subscription()

    def get_subscription(self, _id):
        return find_object(self.browser.iter_subscription(), id=_id, error=SubscriptionNotFound)

    def iter_documents(self, subscription):
        if isinstance(subscription, str):
            subscription = self.get_subscription(subscription)
        return self.browser.iter_documents(subscription)

    def get_document(self, _id):
        for subscription in self.iter_subscription():
            if _id.endswith(f"-{subscription.id}"):
                return find_object(self.iter_documents(subscription), id=_id, error=DocumentNotFound)
        raise DocumentNotFound()

    def download_document(self, document):
        if not isinstance(document, Document):
            document = self.get_document(document)
        return self.browser.download_document(document)
