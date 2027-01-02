# Dependency vulnerability check

```bash
spectra analyze . --check-deps
```

Matches the exact dependency versions in your lockfiles against advisories published on
[OSV.dev](https://osv.dev) and lists the hits in their own report section, labelled "not
scored". No model is involved. The findings change no grade, finding count, `--fail-on`
result or policy gate.

For a dedicated scanner with call analysis and remediation, run
[OSV-Scanner](https://google.github.io/osv-scanner/) next to Spectra.

## What leaves your machine

The check is off by default because it sends data to `api.osv.dev`, a Google service:

- **Sent:** ecosystem, name and version of each package, then the ids of matching advisories.
- **Not sent:** source code, file paths, repository name or URL, or anything from a file
  that `.gitignore` or `.spectraignore` excludes.

Packages that a lockfile ties to a private registry, a Git URL or a local path are skipped.
Three cases can't be detected, so exclude those names yourself:

- npm packages in `pnpm-lock.yaml` whose private registry is set only in your user-level
  `.npmrc`. A project-level `.npmrc` is honored.
- Pinned requirements whose private index is set only in your pip config or environment.
- Private Go modules. `go.mod` does not say which modules are private.

```bash
spectra analyze . --check-deps --check-deps-exclude '@acme/*' --check-deps-exclude 'github.com/acme/*'
```

Each run writes an `egress.advisory_lookup` audit event with the host and the package
counts before the first request.

## What is read

| File | Notes |
|---|---|
| `uv.lock` | All packages from PyPI |
| `requirements*.txt`, `requirements*.lock`, `requirements/*.txt` | Only `==` pins. A custom index makes the whole file private |
| `package-lock.json`, `npm-shrinkwrap.json` | Version 2 and 3 (npm 7 or later) |
| `pnpm-lock.yaml` | All packages from the npm registry |
| `go.mod` | Complete from `go 1.17`. Older files don't list indirect modules |

Other lockfiles, such as `poetry.lock`, `yarn.lock` and `Cargo.lock`, are named in the report
as not supported yet. Dependencies declared in `pyproject.toml` or `package.json` that no
lockfile resolves are listed as not checked.

## Reading the result

| JSON `dependency_audit.status` | Meaning |
|---|---|
| `complete` | Every dependency found was looked up |
| `partial` | Some were not. See `unchecked` and `unread_files` |
| `failed` | OSV.dev answered nothing ([SPEC-015](error-codes.md#spec-015)) |
| `dependency_audit` is `null` | The check did not run |

- A hit means the version is in the advisory's affected range. It does not mean your code
  reaches the vulnerable part.
- Severity is the advisory database's own rating. Advisories without one are `unrated`.
- Malicious-package reports (`MAL-` ids) are listed first.
- `--classification public` leaves the section out of the HTML, JSON and SARIF files. It
  does not stop the lookup.
- Waivers do not apply to these findings yet.
