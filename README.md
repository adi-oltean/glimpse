# Glimpse

Browse and compare engineering applications in a local web UI. Search résumé text with Typesense, filter by role, inspect score breakdowns and try different rankings. A separate pipeline can import applications from Greenhouse.

## Run the synthetic demo

Use Linux or WSL2 with Python 3.12 or 3.13, venv, Bash and a running Docker daemon. From the application checkout run

```bash
./scripts/setup-demo.sh
```

Open [the local app](http://127.0.0.1:8001). Search for `Python`, open a profile and compare the résumé with its simulated evaluations. Try the job filters and the two axes on the scatter plot. To see all 3,000 candidates, enable **Include interns** and turn off **Skip rejected**.

Setup installs Python packages into `.venv` and generates 3,000 fictional profiles, 1,000 for each of three engineering roles. It starts StateDB, an isolated Typesense container on a random loopback port, and the web app. The initial install needs network access. No accounts, API keys or model calls are needed. The demo blocks Greenhouse actions. Scores are simulated and have no predictive meaning.

Every name includes `Demo`, such as `Sam Demo Example-0001`. Each résumé identifies the candidate and work history as generated. Applications cover roughly two years. Turn on **Recent only** to see the last 90 days or compare the judge’s fit score with application age in the scatter plot. Scores range from 1 to 10.

Press Ctrl+C to stop. The disposable search index is discarded. Local feedback remains in `.demo/glimpse-data`. Restart with `./scripts/run-demo.sh`. Set `DEMO_PORT` to use another web port.

Setup reuses an existing demo, including older, smaller datasets. To try the larger sample without losing edits, stop the demo, move the entire `.demo` directory to an unused private backup location outside this checkout, then run `./scripts/setup-demo.sh` again.

## Three repositories

| Repository | Contents | Demo checkout |
| --- | --- | --- |
| `glimpse` | Application, tests and generator | Project root |
| `glimpse-config` | Generated jobs, agents, prompts and ranking weights | `.demo/glimpse-config` |
| `glimpse-data` | Fictional profiles, applications, résumés, scores and provenance | `.demo/glimpse-data` |

The generator starts with templates and a seed. It reads no applicant records or live configuration. To use the published examples directly, run the following **before** the first setup from a clone whose origin points to the application repository.

```bash
base=$(git remote get-url origin)
git clone "${base%.git}-config.git" .demo/glimpse-config
git clone "${base%.git}-data.git" .demo/glimpse-data
./scripts/setup-demo.sh
```

To generate another pair in a new directory, choose a date and seed for reproducible output.

```bash
./scripts/setup-local.sh
.venv/bin/python -m scripts.generate_demo --output /tmp/glimpse-example --as-of 2026-12-18 --count 3000 --seed 42
```

Set `--count` to choose between 1 and 10,000 profiles. Without `--as-of`, application dates are relative to the current UTC date. The generator refuses to replace existing folders. Both demo directories carry a `.synthetic` marker. Keep them separate from live work. Local comments, annotations and edits can contain private information, so avoid committing them to the published examples.

## Tests

```bash
./scripts/setup-local.sh
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q
# With the demo running in another terminal
TEST_DEMO=1 .venv/bin/python -m pytest -q
```

Unit tests use temporary configuration and data. The service checks use the demo socket and localhost. Set the same `DEMO_PORT` in both terminals if you changed the web port.

## Working with live data

Read [setup and security notes](SETUP.md) first. The app has no built-in sign-in. Never expose the API or search port to the public internet. Use separate private repositories for real information. See the [architecture notes](docs/specs/README.md) for the file layout and worker model.

## License

The application is distributed under the [MIT License](LICENSE). The bundled Markdown renderer retains its [upstream notices](frontend/static/marked.LICENSE.md). External services and packages retain their own terms.
