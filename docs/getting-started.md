# Getting started

Trove runs behind one private Perkeep/Caddy stack.

## Start

Clone the repository. Copy the example environment file and set the OpenRouter
model and API key.

```bash
git clone https://github.com/joshmcarthur/trove-project.git
cd trove-project
cp .env.example .env
```

The example environment uses the full image and OpenRouter:

```dotenv
TROVE_IMAGE=ghcr.io/joshmcarthur/trove-project:latest-full
TROVE_DECISION_PROVIDER=openrouter
TROVE_DECISION_MODEL=google/gemini-2.5-flash
TROVE_DECISION_API_KEY=
```

Set `TROVE_DECISION_API_KEY` in `.env`. The file is ignored by Git. Keep the key
out of source control. Then start the stack:

```bash
docker compose -f deploy/perkeep/compose.yaml up --detach --wait
```

Perkeep is the archive and is available at `/` through Caddy. Trove is an
independent observer and tool runtime. Perkeep remains usable while Trove is
absent.

Open `http://127.0.0.1:3179/ui/` for the Perkeep UI.

For Dockhand, use `deploy/perkeep/compose.yaml` as the Compose file and set the
variables from `.env.example` in the deployment environment. Store
`TROVE_DECISION_API_KEY` as a secret. The Trove service uses the private
network for Perkeep access and a separate egress network for internet access.

## Capture

Use a Perkeep client, iOS app, or Shortcut to create a capture permanode and
claim `trove-consider=true`. There is no mandatory `/ingest/` endpoint and no
Trove bearer token.

## Image variants

The published `latest`, semantic-version, and SHA tags contain the core runtime.
They remain the backward-compatible image. Explicit `latest-core`,
`VERSION-core`, and `sha-SHA-core` tags identify the same core variant.

The `latest-full`, `VERSION-full`, and `sha-SHA-full` tags contain the core
runtime, all workspace tools, and all workspace providers. The current tools
cover colour extraction, document text, OCR, and video metadata. The current
provider is OpenRouter.

Build either variant locally with its Docker target:

```bash
docker build --target core --tag trove-core .
docker build --target full --tag trove-full .
```

Packages declare non-Python runtime dependencies with
[PEP 725](https://peps.python.org/pep-0725/) external dependency metadata. The
full image accepts Debian DepURLs and installs the matching apt packages:

```toml
[external]
dependencies = [
  "dep:deb/debian/example-package",
]
```

The full Docker build rejects malformed DepURLs and unsupported package
ecosystems instead of guessing a package-manager mapping.

## Derived tools

Build a focused tool image when the full variant is not required:

```bash
docker build --build-arg TROVE_CORE_IMAGE=trove-core:local \
  --file deploy/tool-images/Dockerfile.colours \
  --tag trove-colours .
docker build --build-arg TROVE_CORE_IMAGE=trove-core:local \
  --file deploy/tool-images/Dockerfile.ocr \
  --tag trove-ocr .
```

## Operations

See [Perkeep backup and restore](https://github.com/joshmcarthur/trove-project/blob/main/deploy/perkeep/README.md),
[migration and rollback](migration-and-rollback.md), and
[production acceptance](perkeep-production-acceptance.md).
