"""Our rewrite of the payfit module, against a simulated login (Auth0) and API."""

from __future__ import annotations

import json
from base64 import b64encode
from collections.abc import Callable
from datetime import date
from hashlib import sha256
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
import requests
from conftest import REPOSITORY
from woob.browser.exceptions import ClientError
from woob.capabilities.bill import DocumentTypes
from woob.core.woob import WoobBase
from woob.exceptions import (
    ActionNeeded,
    AuthMethodNotImplemented,
    BrowserIncorrectPassword,
    BrowserUnavailable,
    CaptchaQuestion,
    NeedInteractiveFor2FA,
    OfflineOTPQuestion,
    OTPSentType,
    SentOTPQuestion,
)

LOGIN = "login.payfit.com"
API = "api.payfit.com"
STORAGE = "files.example.invalid"
PDF = b"%PDF-1.7 a payslip"


def employee(number: int, **changes: Any) -> dict[str, Any]:
    """An entry of the list of accounts."""
    ids = {"companyId": f"company{number}", "employeeId": f"emp{number}"}
    return {
        "account": {"userRole": "employee", "collaboratorId": f"person{number}", **ids},
        "accountInfo": {"roleName": "Employee", "locale": "fr-FR"},
        "companyInfo": {"id": ids["companyId"], "name": f"Company {number}", "absoluteMonth": 144},
        **changes,
    }


class PayFit:
    """What PayFit answers, as seen on its public pages and in its web application."""

    def __init__(self) -> None:
        self.password = "generated-password"
        self.code = "123456"
        self.code_screen = ""  # e.g. mfa-email-challenge
        self.code_again = False  # also when an employer is selected
        self.screen: dict[str, Any] = {}  # added to the data of the e-mail screen
        self.password_error = ("wrong-email-credentials", "Wrong email or password")
        self.after_password = ""  # address the password screen leads to
        self.answer: dict[str, str] = {}  # changes to the answer of the login
        self.refresh_status = 200
        self.employers = [employee(1)]
        self.sign_method = "aws"
        self.file = PDF
        self.attempt: dict[str, str] = {}
        self.account: dict[str, str] | None = None  # employer of the last token
        self.renewal_forgets = False  # ... which a renewed token may lose
        self.ignores_choice = False
        self.month = 144
        self.tokens = 0
        self.lifetime = 3600
        self.seen: list[tuple[str, str]] = []  # host and path of each request
        self.forms: list[dict[str, str]] = []

    @property
    def paths(self) -> list[str]:
        return [path for _, path in self.seen]

    def send(
        self, session: requests.Session, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        url = urlsplit(str(request.url))
        assert url.scheme == "https"
        self.seen.append((url.netloc, url.path))
        query = dict(parse_qsl(url.query))
        form = dict(parse_qsl(str(request.body or "")))
        if request.method == "POST":
            self.forms.append(form)
        # Each secret goes where it must, and nowhere else.
        public = url.netloc != API or url.path.startswith("/files/custom/")
        assert public != ("Authorization" in request.headers)
        assert "password" not in form or url.path == "/u/login/password"
        response = requests.Response()
        response.request, response.url = request, str(request.url)
        response.status_code = 200
        if url.netloc == LOGIN:
            assert options["allow_redirects"] is False or url.path == "/oauth/token"
            self.login(session, url.path, query, form, response)
        elif public:
            assert url.netloc in (API, STORAGE)
            response._content = self.file
        else:
            assert request.headers["Authorization"] == f"Bearer access-{self.tokens}"
            company = request.headers.get("x-payfit-company-id")
            self.api(url.path, query, company, response)
        return response

    # Login

    def redirect(self, response: requests.Response, target: str) -> None:
        response.status_code = 302
        response._content = b""
        response.headers["Location"] = target

    def page(self, response: requests.Response, html: str, status: int = 200) -> None:
        response.status_code = status
        response.headers["Content-Type"] = "text/html; charset=utf-8"
        response._content = f"<!DOCTYPE html><html><body>{html}</body></html>".encode()

    def drawn(self, response: requests.Response, *errors: tuple[str, str], **screen: Any) -> None:
        """A screen PayFit draws itself: only data in a script."""
        transaction = {
            "state": "login-state",
            "errors": [{"code": code, "message": message} for code, message in errors],
        }
        context = json.dumps({"transaction": transaction, "screen": screen}).encode()
        script = (
            "window.universal_login_context=JSON.parse(new TextDecoder('utf-8').decode("
            f'Uint8Array.from(atob("{b64encode(context).decode()}"),c=>c.charCodeAt(0))));'
        )
        self.page(response, f"<script>{script}</script>", 400 if errors else 200)

    def form(self, response: requests.Response, error: str = "") -> None:
        """A screen drawn by Auth0: an ordinary form."""
        shown = f'<span data-error-code="invalid-code">{error}</span>' if error else ""
        self.page(
            response,
            '<form method="POST"><input type="hidden" name="state" value="login-state">'
            f'<input type="text" name="code">{shown}'
            '<input type="checkbox" name="rememberBrowser" value="true"></form>',
            400 if error else 200,
        )

    def login(  # noqa: PLR0911, PLR0912 - one branch per address
        self,
        session: requests.Session,
        path: str,
        query: dict[str, str],
        form: dict[str, str],
        response: requests.Response,
    ) -> None:
        if path == "/authorize":
            assert query["audience"] == f"https://{API}"
            assert query["code_challenge_method"] == "S256"
            self.attempt = query
            known = "auth0" in session.cookies.get_dict(LOGIN)
            if known and self.code_again:
                return self.redirect(response, f"/u/{self.code_screen}?state=login-state")
            target = "/authorize/resume" if known else "/u/login/identifier"
            return self.redirect(response, f"{target}?state=login-state")
        if path == "/authorize/resume":
            session.cookies.set("auth0", "session", domain=LOGIN)
            answer = {"code": "one-time", "state": self.attempt["state"], **self.answer}
            return self.redirect(response, f"https://app.payfit.com?{urlencode(answer)}")
        if path == "/oauth/token":
            return self.token(form, response)
        if form:
            assert form["state"] == "login-state"
        if path == "/u/login/identifier":
            if not form:
                return self.drawn(response, **self.screen)
            assert form["username"] == "someone@example.invalid"
            return self.redirect(response, "/u/login/password?state=login-state")
        if path == "/u/login/password":
            if not form:
                return self.drawn(response)
            if form["password"] != self.password:
                return self.drawn(response, self.password_error)
            screen = (
                "/u/mfa-detect-browser-capabilities" if self.code_screen else "/authorize/resume"
            )
            return self.redirect(response, self.after_password or f"{screen}?state=login-state")
        if path == "/u/mfa-detect-browser-capabilities" and form:
            assert (form["action"], form["webauthn-available"]) == ("pick-authenticator", "false")
            return self.redirect(response, f"/u/{self.code_screen}?state=login-state")
        if path == f"/u/{self.code_screen}":
            if not form:
                return self.form(response)
            if form["code"] != self.code:
                return self.form(response, "The code is invalid")
            return self.redirect(response, "/authorize/resume?state=login-state")
        return self.page(
            response, '<form><input type="hidden" name="state" value="login-state"></form>'
        )

    def token(self, form: dict[str, str], response: requests.Response) -> None:
        if form["grant_type"] == "refresh_token":
            if self.refresh_status != 200:
                response.status_code = self.refresh_status
                response._content = b'{"error": "invalid_grant"}'
                return
            assert form["refresh_token"] == f"refresh-{self.tokens}"
            choice = form.get("accountChoice")
        else:
            assert form["code"] == "one-time"
            digest = sha256(form["code_verifier"].encode()).digest()
            challenge = self.attempt["code_challenge"].replace("-", "+").replace("_", "/")
            assert b64encode(digest).decode().rstrip("=") == challenge
            choice = self.attempt.get("accountChoice")
        # Anything but an entry of the list is ignored, without any error.
        self.account = json.loads(choice).get("account") if choice else None
        renewed = form["grant_type"] == "refresh_token"
        if self.ignores_choice or (renewed and self.renewal_forgets):
            self.account = None
        self.tokens += 1
        tokens = {"access_token": f"access-{self.tokens}", "expires_in": self.lifetime}
        tokens["refresh_token"] = f"refresh-{self.tokens}"
        response._content = json.dumps(tokens).encode()

    # API

    def api(
        self, path: str, query: dict[str, str], company: object, response: requests.Response
    ) -> None:
        answer: Any
        if path == "/individuals-bff/accounts":
            admin = {"userRole": "admin", "companyId": "company1", "individualId": "someone"}
            answer = [
                *self.employers,
                employee(1, account=admin),
                employee(9, isBlocked=True),
            ]
            for entry in answer:
                entry["companyInfo"]["absoluteMonth"] = self.month
        elif self.account is None:
            response.status_code, response.reason = 401, "Unauthorized"
            answer = {"statusCode": 401, "message": "connected user is not an employee"}
        elif path == "/payroll-bff/employee-space/payslip/definitive":
            assert query == {"employeeId": self.account["employeeId"]}
            ids = {key: self.account[key] for key in ("companyId", "employeeId")}
            answer = [
                {**ids, "payPeriod": period, "payslipFileId": f"file-{period}"}
                for period in (132, 143)
            ]
            answer.append({**ids, "payPeriod": 144, "payslipFileId": None})
        else:
            assert company == self.account["companyId"]
            assert query == {"attachment": "1"}
            assert path == "/files/file/file-143/presigned-url"
            link = f"https://{STORAGE}/143" if self.sign_method == "aws" else "/custom/143"
            answer = {"url": link, "signMethod": self.sign_method}
        response._content = json.dumps(answer).encode()


@pytest.fixture
def payfit(monkeypatch: pytest.MonkeyPatch) -> PayFit:
    website = PayFit()

    def send(session: Any, request: Any, **options: Any) -> requests.Response:
        return website.send(session, request, **options)

    monkeypatch.setattr(requests.Session, "send", send)
    return website


type Open = Callable[..., Any]


@pytest.fixture
def backend(payfit: PayFit) -> Open:
    def build(password: str = payfit.password, *, interactive: bool = True) -> Any:
        params = {"login": "someone@example.invalid", "password": password}
        woob = WoobBase(modules_path=str(REPOSITORY / "modules"))
        built = woob.build_backend("payfit", params)
        if interactive:
            built.config["request_information"].set({})
        return built

    return build


def test_documents(payfit: PayFit, backend: Open) -> None:
    module = backend(interactive=False)  # no code asked: nobody needed
    (subscription,) = module.iter_subscription()
    assert (subscription.id, subscription.label) == ("emp1-company1", "Company 1")

    latest, oldest = module.iter_documents(subscription)
    assert latest.id == "file-143-emp1-company1"
    assert (latest.date, latest.label) == (date(2026, 11, 30), "Bulletin de paie 2026-11")
    assert (latest.type, latest.format) == (DocumentTypes.PAYSLIP, "pdf")
    assert oldest.date == date(2025, 12, 31)

    assert module.download_document(latest) == PDF
    assert module.download_document(latest.id) == PDF
    assert payfit.paths.count("/u/login/password") == 2  # shown, sent: one login only


@pytest.mark.parametrize(
    ("screen", "medium"),
    [
        ("mfa-email-challenge", OTPSentType.EMAIL),
        ("mfa-sms-challenge", OTPSentType.SMS),
        ("mfa-otp-challenge", None),
    ],
)
def test_code(payfit: PayFit, backend: Open, screen: str, medium: str | None) -> None:
    payfit.code_screen = screen
    module = backend()
    with pytest.raises(SentOTPQuestion if medium else OfflineOTPQuestion) as question:
        module.check_credentials()
    assert [field.id for field in question.value.fields] == ["code"]
    assert question.value.fields[0].label
    assert getattr(question.value, "medium_type", None) == medium

    module.config["code"].set("123 456")
    assert module.check_credentials()
    expected = {"state": "login-state", "code": "123456", "action": "default"}
    assert payfit.forms[-2] == {**expected, "rememberBrowser": "true"}
    assert not module.config["code"].get()  # used once
    assert len(list(module.iter_subscription())) == 1
    assert payfit.paths.count(f"/u/{screen}") == 2


def test_code_without_anyone(payfit: PayFit, backend: Open) -> None:
    payfit.code_screen = "mfa-sms-challenge"
    with pytest.raises(NeedInteractiveFor2FA):
        list(backend(interactive=False).iter_subscription())


def test_wrong_code(payfit: PayFit, backend: Open) -> None:
    payfit.code_screen = "mfa-otp-challenge"
    module = backend()
    with pytest.raises(OfflineOTPQuestion):
        list(module.iter_subscription())
    module.config["code"].set("654321")
    with pytest.raises(BrowserIncorrectPassword, match="The code is invalid") as error:
        list(module.iter_subscription())
    assert error.value.bad_fields == ["code"]

    module.config["code"].set("123456")  # its screen is gone
    with pytest.raises(BrowserIncorrectPassword, match="no longer waits") as error:
        list(module.iter_subscription())
    assert error.value.bad_fields == ["code"]
    with pytest.raises(OfflineOTPQuestion):  # a new login works
        list(module.iter_subscription())


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("wrong-email-credentials", BrowserIncorrectPassword),
        ("user-blocked", ActionNeeded),
        ("password-breached", ActionNeeded),
        ("custom-script-error-code", BrowserUnavailable),
    ],
)
def test_refused_password(
    payfit: PayFit, backend: Open, code: str, expected: type[Exception]
) -> None:
    payfit.password_error = (code, "Text shown")
    with pytest.raises(expected, match="Text shown") as error:
        list(backend("other-password").iter_subscription())
    if isinstance(error.value, BrowserIncorrectPassword):
        assert error.value.bad_fields == ["login", "password"]


def test_captcha(payfit: PayFit, backend: Open) -> None:
    payfit.screen = {"captcha": {"provider": "auth0", "image": "data:"}}
    with pytest.raises(CaptchaQuestion):
        list(backend().iter_subscription())
    assert not payfit.forms  # nothing was sent


@pytest.mark.parametrize(
    ("address", "expected", "text"),
    [
        ("/u/mfa-push-challenge-push?state=s", AuthMethodNotImplemented, "mfa-push-challenge-push"),
        ("/u/mfa-otp-enrollment-qr?state=s", ActionNeeded, "set up"),
        ("https://accounts.example.invalid/sso", AuthMethodNotImplemented, "accounts.example"),
    ],
)
def test_unsupported_logins(
    payfit: PayFit, backend: Open, address: str, expected: type[Exception], text: str
) -> None:
    payfit.after_password = address
    with pytest.raises(expected, match=text):
        list(backend().iter_subscription())


@pytest.mark.parametrize(
    "answer", [{"state": "someone-else"}, {"error": "access_denied", "error_description": "No"}]
)
def test_unexpected_end_of_login(payfit: PayFit, backend: Open, answer: dict[str, str]) -> None:
    payfit.answer = answer
    with pytest.raises(BrowserUnavailable):
        list(backend().iter_subscription())
    assert "/oauth/token" not in payfit.paths


def test_several_employers(payfit: PayFit, backend: Open) -> None:
    payfit.employers = [employee(1), employee(2)]
    module = backend()
    first, second = module.iter_subscription()
    for subscription in (first, second):
        document = next(iter(module.iter_documents(subscription)))
        assert document.id.endswith(subscription.id)
        assert module.download_document(document) == PDF
    assert payfit.account == employee(2)["account"]
    assert module.get_document("file-132-emp1-company1").date == date(2025, 12, 31)
    assert payfit.paths.count("/u/login/password") == 2


def test_code_asked_again_for_an_employer(payfit: PayFit, backend: Open) -> None:
    payfit.code_screen, payfit.code_again = "mfa-email-challenge", True
    module = backend()
    with pytest.raises(SentOTPQuestion):
        list(module.iter_subscription())
    module.config["code"].set(payfit.code)
    (subscription,) = module.iter_subscription()
    with pytest.raises(SentOTPQuestion):
        module.iter_documents(subscription)
    module.config["code"].set(payfit.code)
    assert len(list(module.iter_documents(subscription))) == 2


def reopened(module: Any, backend: Open) -> Any:
    """The next run: only what woob stores is left."""
    state = json.loads(json.dumps(module.browser.dump_state()))
    assert "access-" not in str(state)
    assert module.config["password"].get() not in str(state)
    again = backend(interactive=False)
    again.browser.load_state(state)
    return again


def test_next_run_needs_no_login(payfit: PayFit, backend: Open) -> None:
    payfit.code_screen = "mfa-sms-challenge"
    module = backend()
    with pytest.raises(SentOTPQuestion):
        module.check_credentials()
    module.config["code"].set(payfit.code)
    (subscription,) = module.iter_subscription()
    list(module.iter_documents(subscription))

    payfit.seen.clear()
    module = reopened(module, backend)
    (subscription,) = module.iter_subscription()
    assert len(list(module.iter_documents(subscription))) == 2
    logins = [path for host, path in payfit.seen if host == LOGIN]
    assert logins == ["/oauth/token"]


@pytest.mark.parametrize("forgets", [False, True])
def test_next_month(payfit: PayFit, backend: Open, forgets: bool) -> None:
    """Neither the date in the account nor a token without employer asks for a password."""
    module = backend()
    (subscription,) = module.iter_subscription()
    list(module.iter_documents(subscription))
    payfit.month, payfit.renewal_forgets = 145, forgets
    payfit.seen.clear()
    module = reopened(module, backend)
    (subscription,) = module.iter_subscription()
    assert len(list(module.iter_documents(subscription))) == 2
    assert ("/authorize" in payfit.paths) == forgets
    assert "/u/login/password" not in payfit.paths


def test_employee_space_closed(payfit: PayFit, backend: Open) -> None:
    payfit.ignores_choice = True
    module = backend()
    (subscription,) = module.iter_subscription()
    with pytest.raises(BrowserUnavailable, match="does not open the space"):
        module.iter_documents(subscription)


def test_expired_token_is_renewed(payfit: PayFit, backend: Open) -> None:
    payfit.lifetime = 30  # too short to be used safely
    module = backend()
    (subscription,) = module.iter_subscription()
    assert payfit.tokens == 1
    list(module.iter_documents(subscription))
    assert payfit.paths.count("/u/login/password") == 2
    assert payfit.tokens == 3  # renewed, then the employer selected


def test_expired_session(payfit: PayFit, backend: Open) -> None:
    module = backend()
    module.check_credentials()
    payfit.refresh_status = 403
    module = reopened(module, backend)
    module.browser.session.cookies.clear()
    assert len(list(module.iter_subscription())) == 1
    assert payfit.paths.count("/u/login/password") == 4


def test_a_temporary_failure_keeps_the_session(payfit: PayFit, backend: Open) -> None:
    module = backend()
    module.check_credentials()
    payfit.refresh_status = 429
    module = reopened(module, backend)
    with pytest.raises(ClientError):
        module.check_credentials()
    assert module.browser.refresh_token == "refresh-1"


def test_files(payfit: PayFit, backend: Open) -> None:
    module = backend()
    (subscription,) = module.iter_subscription()
    document = next(iter(module.iter_documents(subscription)))
    payfit.sign_method = "custom"
    assert module.download_document(document) == PDF
    assert payfit.seen[-1] == (API, "/files/custom/143")

    payfit.file = b"<Error>expired</Error>"
    with pytest.raises(BrowserUnavailable, match="PDF"):
        module.download_document(document)
