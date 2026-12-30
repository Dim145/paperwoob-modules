# paperwoob-modules

A small signed store of [woob](https://woob.tech/) modules for
[paperwoob](https://github.com/Dim145/paperwoob).

woob's modules are fixed in its git repository, but its official store is not
rebuilt often. This store publishes, for a few document modules:

- the version of woob's git repository, once reviewed;
- fixes that woob does not have yet (`patches/`).

It is not a copy of the official store: a module leaves as soon as woob
publishes the same files.

| Module | Why it is here |
|---|---|
| `bouygues` | Login fixed by woob on 2026-11-08, not published in its store |
| `payfit` | Our patch: PayFit's current login (password, then a code by e-mail, SMS or application) and its current API; woob's version no longer works |
| `scaleway` | Our patch: invoices without a due date, every page of invoices, exact amounts from 10,000 |

Checked with a real account on 2026-12-30: `payfit` (one employer, code of an
authentication application) and `scaleway`. `bouygues` has not been yet.

## Use it in paperwoob

1. Set `PAPERWOOB_ALLOW_CUSTOM_REPOSITORIES=true` and restart paperwoob.
2. In **woob modules > Repositories**, add
   `https://dim145.github.io/paperwoob-modules/` with a priority above 0 (the
   official store's), for example 10.
3. Compare the fingerprint paperwoob shows with the SHA-256 of
   [`keyring/trusted.gpg`](keyring/) in this repository, then confirm.

Installed modules are then updated from here like any other, following their
update policy.

**What you trust.** A module receives the credentials of the website it reads.
By adding this store you trust its maintainer's key as well as woob's code;
paperwoob still runs modules in confined workers. While a module is here, this
version is used even if the official store has a newer one.

## How it works

```
woob's git ──(1st and 15th of the month, or by hand)──> pull request
           ──(review and merge)──> tests ──(approval)──> signature ──> GitHub Pages
```

- `store.toml` lists the modules. `store.lock.json` records, for each one, the
  woob commit, the published version and the SHA-256 of its files.
- `modules/` is generated: woob's files at that commit, plus
  `patches/<module>/*.patch`. Never edit it by hand; the CI rebuilds it and
  refuses any difference.
- **Follow woob** (`sync.yml`) runs twice a month, or from
  *Actions > Follow woob > Run workflow*. It tests woob's changes, then opens a
  pull request. It fails when a patch no longer applies or a test breaks. It
  opens an issue when a module can leave the store.
- **Publish the store** (`publish.yml`) runs when modules change on `main`. The
  signing job waits for the owner's approval; it never runs module code.

GitHub disables scheduled workflows after 60 days without activity in the
repository: if *Follow woob* stops, enable it again in the *Actions* tab.

## Maintenance

Needs git, GnuPG, Python 3.12 or later and, for the tests, `uv sync`.

| To | Do |
|---|---|
| Follow another module | Add it to `store.toml`, run `python3 tools/store.py sync` |
| Fix a module | Add `patches/<module>/NNNN-name.patch` (paths from the root, `a/modules/...`), run `python3 tools/store.py sync --keep-upstream`, propose the fix to woob |
| Try a module with your own account, before it is published | `scripts/try-module.sh MODULE` (on your computer only, with a paperwoob checkout next to this repository) |
| Drop a module | Remove it from `store.toml`, delete its patches, run `sync` |
| Check everything | `uv run pytest` and `python3 tools/store.py check` |

A module that needs a Python library missing from the paperwoob image fails the
tests. `woob` in `pyproject.toml` must stay at the version of that image.

### First publication

With `gh` logged in as the owner of the repository:

1. `scripts/setup-github.sh OWNER/REPOSITORY`: the `signing` environment (main
   only, with your approval), GitHub Pages, pull requests opened by workflows,
   protection of `main`.
2. `scripts/new-signing-key.sh OWNER/REPOSITORY BACKUP_FILE`: creates the
   signing key, gives it to that environment and writes an encrypted backup.
   Keep the backup away from this computer.
3. Commit `keyring/`, push, and approve the signing job.

If the key leaks: delete the secret and unpublish GitHub Pages first, then
create a new key. Every user must check and accept the new fingerprint.

## Licences

Modules and patches are under the licence written in each file (LGPL-3.0 or
later for the current ones), copyright of their authors; patched files say so.
The texts are in [`LICENSES/`](LICENSES/) and are published with the store. The
rest of this repository is under the [MIT licence](LICENSE).
