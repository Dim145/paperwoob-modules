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
import time
from secrets import token_urlsafe
from urllib.parse import parse_qsl, urljoin, urlsplit

from woob.browser import URL, need_login
from woob.browser.exceptions import ClientError
from woob.browser.mfa import TwoFactorBrowser
from woob.exceptions import (
    ActionNeeded,
    AuthMethodNotImplemented,
    BrowserIncorrectPassword,
    BrowserUnavailable,
    CaptchaQuestion,
    OfflineOTPQuestion,
    OTPSentType,
    SentOTPQuestion,
)
from woob.tools.pkce import PKCEData

from .pages import AccountsPage, FileLinkPage, LoginPage, PayslipsPage


AUTH_URL = "https://login.payfit.com"
APP_URL = "https://app.payfit.com"
# Public identifier of PayFit's web application.
CLIENT_ID = "6cniDP8MgkConfXsyoKpF80aYtpVFtSY"

# What the login screens say about the browser: no passkey, no security key.
CAPABILITIES = {
    "js-available": "true",
    "is-brave": "false",
    "webauthn-available": "false",
    "webauthn-platform-available": "false",
    "allow-passkeys": "false",
}

SENT_CODES = {
    "mfa-email-challenge": (OTPSentType.EMAIL, "Code sent by PayFit by e-mail"),
    "mfa-sms-challenge": (OTPSentType.SMS, "Code sent by PayFit by SMS"),
    "mfa-voice-challenge": (OTPSentType.PHONE_CALL, "Code given by PayFit by phone"),
}
APP_CODE = "mfa-otp-challenge"

# Errors trying again cannot solve: too many attempts, leaked password.
BLOCKING_ERRORS = ("user-blocked", "ip-blocked", "same-user-login", "password-breached")

MAX_REDIRECTS = 10
MAX_SCREENS = 10


class PayFitBrowser(TwoFactorBrowser):
    BASEURL = "https://api.payfit.com/"

    accounts = URL(r"/individuals-bff/accounts$", AccountsPage)
    payslips = URL(r"/payroll-bff/employee-space/payslip/definitive", PayslipsPage)
    file_link = URL(r"/files/file/(?P<file_id>[^/?]+)/presigned-url", FileLinkPage)

    # PayFit decides whether a code is needed.
    HAS_CREDENTIALS_ONLY = True

    # The access token is short-lived: the refresh token gives a new one.
    __states__ = ("refresh_token", "account")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.AUTHENTICATION_METHODS = {"code": self.handle_code}
        self.access_token = None
        self.expires_at = 0
        self.refresh_token = None
        # Employer the tokens were asked for: its entry in PayFit's list of accounts.
        self.account = None
        # Login in progress: what was sent to /authorize, screen asking a code.
        self.attempt = None
        self.challenge = None

    @property
    def logged(self):
        return self.challenge is None and self.access_token is not None and time.time() < self.expires_at - 60

    def locate_browser(self, state):
        # The last address is an API call: nothing to go back to.
        pass

    def clear_init_cookies(self):
        # Cookies hold PayFit's session and "remember this browser".
        pass

    def raise_for_status(self, response):
        # A refused password or code is a login screen with an HTTP 400.
        if response.url.startswith(f"{AUTH_URL}/u/") and 400 <= response.status_code < 500:
            return
        super().raise_for_status(response)

    # Login

    def init_login(self):
        self.challenge = None
        if not self.renew_tokens():
            self.sign_in()

    def renew_tokens(self):
        if not self.refresh_token:
            return False
        try:
            self.request_tokens(self.account, grant_type="refresh_token", refresh_token=self.refresh_token)
        except ClientError as e:
            if e.response.status_code not in (400, 401, 403):
                raise
            self.logger.info("PayFit no longer accepts the stored session")
            self.refresh_token = self.account = None
            return False
        return True

    def sign_in(self, account=None):
        """Log in, for one employer if ``account`` is given.

        Without employer, the tokens only give the list of accounts. PayFit's
        session cookie, when still valid, skips every screen.
        """
        pkce = PKCEData.build()
        self.attempt = {"account": account, "state": token_urlsafe(32), "verifier": pkce.verifier}
        params = {
            "client_id": CLIENT_ID,
            "audience": self.BASEURL.rstrip("/"),
            "redirect_uri": APP_URL,
            "scope": "openid profile email offline_access",
            "response_type": "code",
            "response_mode": "query",
            "state": self.attempt["state"],
            "code_challenge": pkce.challenge,
            "code_challenge_method": pkce.method,
            **self.account_choice(account),
        }
        self.go_through_screens(self.open_screen(f"{AUTH_URL}/authorize", params=params))

    def account_choice(self, account):
        # The whole entry of the list: PayFit ignores anything else silently.
        return {"accountChoice": json.dumps(account, separators=(",", ":"))} if account else {}

    def open_screen(self, url, **kwargs):
        """Return the next login screen, or None once the login is complete."""
        for _ in range(MAX_REDIRECTS):
            response = self.open(url, allow_redirects=False, **kwargs)
            if not response.is_redirect:
                return LoginPage(self, response)

            url, kwargs = urljoin(response.url, response.headers["Location"]), {}
            target = urlsplit(url)
            origin = f"{target.scheme}://{target.netloc}"
            if origin == APP_URL:
                self.finish_login(dict(parse_qsl(target.query)))
                return None
            if origin != AUTH_URL:
                raise AuthMethodNotImplemented(
                    f"PayFit sends this account to another login service ({target.netloc}), which is not supported"
                )
        raise BrowserUnavailable("PayFit's login redirects endlessly")

    def go_through_screens(self, page):
        for _ in range(MAX_SCREENS):
            if page is None:
                return
            page = self.open_screen(page.url, data=self.answer(page))
        raise BrowserUnavailable("PayFit's login does not end")

    def answer(self, page):
        """What to send to a login screen."""
        screen = page.screen
        self.check_screen(page)
        fields = page.get_fields()
        if screen == "login-identifier":
            return {**fields, "username": self.username, **CAPABILITIES}
        if screen == "login-password":
            return {**fields, "username": self.username, "password": self.password, **CAPABILITIES}
        if screen == "mfa-detect-browser-capabilities":
            return {"action": "pick-authenticator", **fields, **CAPABILITIES}
        if screen == APP_CODE or screen in SENT_CODES:
            self.ask_code(page)
        if "enroll" in screen:
            raise ActionNeeded("PayFit asks to set up its two-step verification: log in once on its website")
        raise AuthMethodNotImplemented(f"PayFit shows a login screen this module does not know: {screen}")

    def check_screen(self, page):
        """Raise the error a login screen shows, if any."""
        code, message = page.get_error()
        message = message or f"PayFit refused the login ({code})"
        if code:
            if code in BLOCKING_ERRORS:
                raise ActionNeeded(message)
            if page.screen == APP_CODE or page.screen in SENT_CODES:
                raise BrowserIncorrectPassword(message, bad_fields=["code"])
            if code.startswith("wrong-") or code in ("invalid-email-format", "invalid-username"):
                raise BrowserIncorrectPassword(message, bad_fields=["login", "password"])
            raise BrowserUnavailable(message)
        if page.has_captcha():
            raise CaptchaQuestion()
        if page.response.status_code >= 400:
            raise BrowserUnavailable(f"PayFit's login failed on {page.screen} (HTTP {page.response.status_code})")

    def ask_code(self, page):
        self.check_interactive()
        self.challenge = page
        if page.screen == APP_CODE:
            raise OfflineOTPQuestion("code", message="Code shown by your authentication application for PayFit")
        medium, message = SENT_CODES[page.screen]
        raise SentOTPQuestion("code", medium_type=medium, message=message)

    def handle_code(self):
        page, self.challenge = self.challenge, None
        code = "".join(self.config["code"].get().split())
        self.config["code"].set(self.config["code"].default)  # valid once
        if page is None:
            raise BrowserIncorrectPassword("PayFit no longer waits for this code", bad_fields=["code"])

        data = {**page.get_fields(), "code": code, "action": "default"}
        if page.can_remember_browser():
            data["rememberBrowser"] = "true"
        self.go_through_screens(self.open_screen(page.url, data=data))

    def finish_login(self, answer):
        attempt, self.attempt = self.attempt, None
        if "error" in answer:
            raise BrowserUnavailable(f"PayFit refused the login: {answer.get('error_description') or answer['error']}")
        if answer.get("state") != attempt["state"] or not answer.get("code"):
            raise BrowserUnavailable("PayFit's login ended with an unexpected answer")
        self.request_tokens(
            attempt["account"],
            grant_type="authorization_code",
            code=answer["code"],
            code_verifier=attempt["verifier"],
        )

    def request_tokens(self, account, **data):
        response = self.open(
            f"{AUTH_URL}/oauth/token",
            data={"client_id": CLIENT_ID, "redirect_uri": APP_URL, **data, **self.account_choice(account)},
        )
        tokens = response.json()
        self.access_token = tokens["access_token"]
        self.expires_at = time.time() + tokens.get("expires_in", 0)
        # Each refresh token may be usable once: keep the last one received.
        self.refresh_token = tokens.get("refresh_token", self.refresh_token)
        self.account = account

    # Documents

    def call(self, url, headers=None, **kwargs):
        # The token goes to the API only, never to the storage serving the files.
        headers = {"Accept": "application/json", "Authorization": f"Bearer {self.access_token}", **(headers or {})}
        return url.go(headers=headers, **kwargs)

    def call_as_employee(self, account, url, **kwargs):
        """PayFit's tokens are for one employer at a time."""
        # The rest of the entry changes every month.
        if self.account is None or self.account["account"] != account["account"]:
            self.sign_in(account)
        try:
            return self.call(url, **kwargs)
        except ClientError as e:
            if e.response.status_code != 401:
                raise
        # A renewed token may have lost the employer.
        self.sign_in(account)
        try:
            return self.call(url, **kwargs)
        except ClientError as e:
            if e.response.status_code != 401:
                raise
            raise BrowserUnavailable("PayFit does not open the space of this employee")

    @need_login
    def iter_subscription(self):
        return self.call(self.accounts).iter_subscriptions()

    @need_login
    def iter_documents(self, subscription):
        account = subscription._account
        page = self.call_as_employee(account, self.payslips, params={"employeeId": account["account"]["employeeId"]})
        return page.iter_documents(subscription)

    @need_login
    def download_document(self, document):
        page = self.call_as_employee(
            document._account,
            self.file_link,
            file_id=document._file_id,
            params={"attachment": "1"},
            headers={"x-payfit-company-id": document._account["account"]["companyId"]},
        )
        content = self.open(page.get_link(), referrer=False).content
        if b"%PDF-" not in content[:1024]:
            raise BrowserUnavailable("PayFit did not send a PDF file")
        return content
