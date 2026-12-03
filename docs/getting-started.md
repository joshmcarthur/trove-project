# Getting started

Trove runs behind one private Perkeep/Caddy stack.

## Start

```bash
docker compose -f deploy/perkeep/compose.yaml up --detach --wait
```

Perkeep is the archive and is available at `/` through Caddy. Trove is an
independent observer and tool runtime. Perkeep remains usable while Trove is
absent.

Open `http://127.0.0.1:3179/ui/` for the Perkeep UI.

## Capture

Use a Perkeep client, iOS app, or Shortcut to create a capture permanode and
claim `trove-consider=true`. There is no mandatory `/ingest/` endpoint and no
Trove bearer token.

## Derived tools

Core builds do not include optional native tool dependencies.

```bash
docker build --tag trove-core .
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
