# fix(scaleway): read every invoice

Three independent fixes in `iter_documents`, one per commit:

1. **Invoices without a due date.** The API returns `null` for the due date of
   some invoices: `datetime.fromisoformat(None)` raised a `TypeError` and no
   document was returned at all. Every date and amount is optional in
   [Scaleway's SDK](https://pkg.go.dev/github.com/scaleway/scaleway-sdk-go/api/billing/v2beta1#Invoice),
   so each may now be `NotAvailable`.
2. **Only the first page was read.** The API is paginated with `page` and
   `page_size`; `per_page` is not one of its parameters.
3. **Amounts rounded to 6 significant digits** (12345.67 became 12345.7). The
   precision of the decimal context was not restored either, so it stayed at 6
   for the whole process.

Identifiers and labels of the invoices already read do not change.

## Tests

- The `TypeError` was seen with a real account on 2026-12-01, with the
  published module.
- `modules/scaleway/tests` covers the three fixes on a simulated API; each fix has
  a test which fails without it.
- The fixed module works with a real account (2026-12-30, woob 3.7). The code
  submitted here behaves the same: only type annotations and woob's code style
  were added since.

Written with the help of an AI assistant (Claude), see the commit trailers.
