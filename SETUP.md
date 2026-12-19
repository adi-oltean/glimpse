# Local setup and privacy

Use [the generated demo](README.md) to explore the application without connecting services. These instructions cover a separate, operator-managed environment.

## Storage

* Keep the code, private configuration and private data in separate checkouts. Use absolute paths for `GLIMPSE_CONFIGS_DIR` and `GLIMPSE_DATA_DIR` in a local `.env` file. They default to `glimpse-config/` and `glimpse-data/` inside the application checkout. Never point a published example repository at live inputs.
* The configuration tree contains `jobs/`, `agent-crews/`, `agents/` and `ranking/`. The [agent specification](docs/specs/agents.md) describes their layout. Define your own job IDs, model identifiers, criteria and prompt files. The demo identifiers cannot be used for inference.
* The data tree holds `candidates/`, generated evaluations, feedback, StateDB files, logs and caches. Treat the search index, logs, annotations and backups as sensitive. Avoid committing personal data and credentials, including to the examples. Use synthetic examples only for issues, tests and screenshots.

## Local services

1. Run `./scripts/setup-local.sh`. Copy `.env.template` to `.env` if you have no local settings yet. Restrict access to the file and choose a random Typesense key. The template contains no credentials.
2. Use a fresh, private configuration and data directory. To run the web app and index against local files with Docker Compose, run `docker compose up --build`. The web UI binds to [localhost](http://127.0.0.1:8000) and Typesense binds to loopback on port 8108. Wait for StateDB to warm up. Run `docker compose down` to stop the services. The search volume persists.
3. The Compose stack does not run import or model workers. For a host-based pipeline use a dedicated environment with Typesense, and build the document parser with `docker build -t pdf-parser docker/pdf-parser/`. Set the relevant Greenhouse and Anthropic credentials. Check model availability and costs before running `.venv/bin/python scripts/run_pipeline.py`. That command also starts StateDB if needed. Run only one StateDB per data directory. Avoid mixing host and container instances.
4. Greenhouse actions can change real applications. They require an explicit operator ID and Harvest credentials. Omit write credentials for read-only work. Leave Slack credentials blank to disable notifications.

## Before operational use

The web app assumes a trusted local operator. It serves sensitive records, accepts edits and renders résumé content. It has no authentication or tenant isolation. Treat imported documents and model output as untrusted. The text extractor has a host fallback if Docker is unavailable. Isolate parsing and review HTML sanitization before loading external documents.

Live workers can send résumé text to a model provider, send operational details to Slack and incur charges. Review authorization, applicant privacy, retention and human oversight before connecting a hiring workflow. The example scores are generated to exercise the UI. They do not validate any hiring criteria.
