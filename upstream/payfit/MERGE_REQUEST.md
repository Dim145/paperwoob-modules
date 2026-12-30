# fix(payfit): support the current login and API

PayFit closed the API the module uses: every endpoint answers 403, starting
with `POST /auth/signin`. This rewrites the module on what its web application
does now.

**Login** (`login.payfit.com`, hosted by Auth0)

- Authorization code with PKCE, with the public client identifier of the web
  application.
- E-mail, password, then a code when PayFit asks for one: e-mail, SMS or phone
  call (`SentOTPQuestion`), authentication application (`OfflineOTPQuestion`).
- The refresh token and the cookies are stored, "remember this browser"
  included, so next runs need no password or code while PayFit accepts them.
- Clear errors for what is not supported: CAPTCHA, Google or company login,
  push notifications, account that must first set up its two-step verification.

**Documents**

- One subscription per employer. PayFit's tokens are for one employer at a
  time; selecting one takes a new authorization request with the whole entry of
  the list of accounts (anything less is ignored without any error).
- The endpoint of the employee space gives the month of each payslip instead of
  a creation date: `date` is now the last day of that month, and the label
  follows (`Bulletin de paie 2026-11`).

## Tests

- With a real account on 2026-12-30, on woob 3.7: login with the code of an
  authentication application, list and download of every payslip (one
  employer), then a second run without any question. The code submitted here
  behaves the same: only type annotations and woob's code style were added
  since.
- `modules/payfit/tests` runs the module on a simulated website.
- **Not tried with a real account**: codes by e-mail, SMS or phone, and several
  employers.

`requirements.txt` asks for woob 3.7, the oldest version it was run with.

Written with the help of an AI assistant (Claude), see the commit trailer.
