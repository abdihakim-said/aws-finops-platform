# Contributing

This tool finds waste, writes a plan, and changes nothing until a named person approves that plan. A new check or provider has to keep that rule.

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): v3 phases, models, providers, checks, and the optional AI reviewer.
- [docs/v4/README.md](docs/v4/README.md): planning pack for the v4 real-time control plane. Nothing in that pack is built yet.
- [SECURITY.md](SECURITY.md): IAM split, keep-tag deny, and how to report a security issue.

## Safety rules for a new check

1. Scanning is read-only. A check must not modify, tag, stop or delete anything.
2. If the safe fix needs context the tool does not have, make the finding report-only (`action=None`). Deleting disks, stopping databases, removing load balancers, and stopping AI or GPU endpoints stay report-only.
3. Honour the keep marker: `finops:keep=true` on AWS and Azure, `finops-keep=true` on Google Cloud.
4. When a lookup fails, skip the resource. Do not treat a throttle or a missing metric as "probably idle" unless the service publishes nothing when idle (AWS load balancers). RDS, SageMaker, Azure and GCP idle checks treat missing metrics as unknown.
5. Every actionable finding needs a live re-check at apply time. If the re-check cannot be completed, skip the action.
6. AI review (`finops explain`) is advisory. It must never approve, apply, or bypass a guardrail.

## Adding a check to an existing provider

1. Add a read-only function in `finops/checks.py` (AWS) or `finops/providers/azure.py` / `finops/providers/gcp.py`.
2. Return `Finding` objects. Set `cloud` to `aws`, `azure` or `gcp`. Leave `monthly_saving_usd` as `None` when the billed size or price cannot be estimated honestly.
3. Register the function on the provider's actionable or report-only tuple.
4. If the finding is actionable, add an apply re-check that repeats the scan conditions against live state.
5. Add tests that cover the happy path, the keep marker, young resources, missing metrics, and a world-change skip at apply.

## Adding a new cloud provider

1. Add `finops/providers/<cloud>.py` with a mockable client protocol, an in-memory client for tests, and a live client that imports the vendor SDK only when used.
2. If the SDK is missing, raise `MissingSDK` with a `pip install 'aws-finops[<cloud>]'` hint.
3. Implement `scan()` and `apply()` on a provider class and register it in `finops/providers/__init__.py`.
4. Keep `finops scan` without `--cloud` on the AWS path so existing CLI users and Lambda handlers stay unchanged.
5. Extend `finops demo --cloud` so the new provider can be shown with no credentials.

## Running tests

```bash
pip install -e ".[dev]"
pytest -q
python examples/demo.py
ruff check .
```

The full suite and the offline demo need no cloud credentials and no paid API keys. `finops explain --offline` is the review path that CI runs.

## Pull requests

Open a pull request against `main`. Include the tests for the new check, and say which findings are actionable and which are report-only.
