# API Drift

**Know when an API response shape changes, without uploading or storing response values.**

API Drift is a small Python CLI for comparing observed JSON API responses before and after a release. It runs locally, makes no network requests at runtime, and has no third-party runtime dependencies.

## Install

Python 3.10 or later and Git are required for installation from the repository.

```sh
python -m pip install git+https://github.com/borayeim-blip/api-drift.git
api-drift --version
```

From a local checkout: `python -m pip install .`. You can also use `python -m api_drift` instead of the console command.

## Quick start

Save representative API responses as local JSON files. Synthetic examples are included.

```sh
api-drift snapshot examples/before.json -o baseline.json
api-drift compare baseline.json examples/after-compatible.json
api-drift compare baseline.json examples/after-breaking.json --format markdown -o report.md
```

The baseline contains only observed types, keys, and whether a key was present in every observed object. It does **not** contain scalar values. Compare against another shape-only snapshot using `--current-snapshot`. Use `-` for one stdin input or for stdout output; omit `-o` for stdout. Output files are created exclusively, never overwritten. JSON reports are the default; Markdown reports are intended for human review.

### Interpretation

| Observed change | Severity |
| --- | --- |
| A key is removed | Breaking |
| Value types change, including new/missing alternatives | Breaking |
| A previously always-present key is now missing from some observed objects | Breaking |
| Key added | Nonbreaking |
| Previously optional key becomes always present | Info |
| Empty array gains items or populated array becomes empty | Info (unknown item shape) |

Numeric integers and floating-point numbers share JSON type `number`; boolean and null are separate. Array members are aggregated across observations: union of types and properties, intersection of required keys for objects. Order and length are ignored. Root path is the empty JSON Pointer; nested paths use escaped pointer syntax (`~0` and `~1`); `*` denotes aggregate array items (a literal object key named `*` shares this notation).

Exit codes:

* `0`: snapshot created or comparison reports no observed breaking change.
* `1`: observed breaking changes detected; report is still produced.
* `2`: usage error, unreadable/malformed input, invalid snapshot, limit exceeded, or output error.

## Privacy and limits

No HTTP requests, credentials, response bodies, or scalar values are included in reports or snapshot files. **Property names are retained** for meaningful comparison; dynamic keys, identifiers, and even key names can be sensitive. Use sanitized representative samples and inspect snapshots/reports before sharing. The CLI rejects duplicate keys and nonstandard or non-finite numbers. Error messages omit raw input.

This is sample-based drift detection, not an exhaustive API contract or JSON Schema validator. It cannot infer semantic validity, pagination, status codes, HTTP headers, constraints, authentication behavior, array ordering, distinct object variants/correlations, or the type of an empty array. A key or type absent in a sample may be a legitimate optional field; a successful report does not prove every consumer is compatible. Compare representative samples and interpret results conservatively.

Limits: 5 MiB UTF-8 input per file (including snapshots), 100,000 parsed nodes, maximum 48 nested levels (snapshots have extra schema nesting and therefore may hit this earlier), 10,000 changes per comparison. Extremely nested malformed JSON is rejected.

## Development

```sh
python -m venv .venv
# Activate your virtual environment using your OS-specific command, then:
python -m pip install .
python -m unittest discover -s tests -v
```

CI tests the installed CLI on Linux, macOS and Windows with Python 3.10 and 3.12. MIT license, YEIM BORA.
