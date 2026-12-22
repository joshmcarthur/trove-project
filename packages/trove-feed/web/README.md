# Perkeep feed UI

A web app over the Perkeep HTTP API, for the pinned Perkeep v0.12. The
`trove-feed` package serves its build at `/trove/feed/`, on the same origin as
Perkeep. The browser calls Perkeep itself, so the app reads no data from Trove.

## Develop against a throwaway Perkeep

Run from the repository root. The project name `trove-dev` and port 3199 keep
this stack apart from your real archive.

```bash
TROVE_PERKEEP_PORT=3199 docker compose -p trove-dev -f deploy/perkeep/compose.yaml up -d --wait perkeep proxy
```

```bash
npm --prefix packages/trove-feed/web ci && npm --prefix packages/trove-feed/web run dev
```

Open `http://localhost:5173/trove/feed/`. The dev server passes every other path
to the throwaway Perkeep (`PERKEEP_ORIGIN` changes it). It does not send the
security headers that `trove-feed` sends.

The user name is `owner`. Show the password with:

```bash
docker compose -p trove-dev -f deploy/perkeep/compose.yaml exec perkeep cat /var/lib/perkeep/.config/perkeep/owner-password
```

Seed it with fake records:

```bash
PERKEEP_PASSWORD=$(docker compose -p trove-dev -f deploy/perkeep/compose.yaml exec -T perkeep cat /var/lib/perkeep/.config/perkeep/owner-password) uv run --all-extras python deploy/perkeep/seed.py
```

## New records

"New", or the bar on a phone, writes the same record shape as `capture` in
trove-perkeep. No record gets a `dateCreated`, so a photo keeps the date inside
it. A draft that fails stays on the page, and Save finishes the same record. If
the page is closed first, a record that has its content stays in the feed.

## Change records

The record view edits the title, caption (`description`) and tags, hides the
record, and marks a link as read (`read`). Hidden records are listed at
`#/hidden`. Each write has Undo, which adds claims and deletes nothing.

## Organise

"Select" on a list tags the selected records, adds them to a set, or downloads
their files as one zip (Perkeep's `download/` handler). A set is a permanode
with a `title` and `camliMember` claims, so a set starts from a selection. Undo
of a new set hides it. The feed shows the records tagged `important`, and those
of this day in the 10 years before. Unsorted lists the records with no title and
no tag.

Perkeep v0.12 can stop answering searches when searches and uploads run at the
same time: its index keeps a lock. Restart Perkeep to free it. The live tests
can cause this, so if they time out, restart the throwaway `perkeep` service.

## Develop handlers

Name a folder of [handlers](../HANDLERS.md) when you start the dev server:

```bash
TROVE_FEED_HANDLERS="$PWD/packages/trove-feed/examples/handlers" npm --prefix packages/trove-feed/web run dev
```

The dev server serves the folder as `trove-feed` does, but reads it on each
request, so reload the page to see a change. It does not serve the handlers of
installed packages.

## Test

```bash
npm --prefix packages/trove-feed/web test
```

The test that needs a real Perkeep runs only with `PERKEEP_ORIGIN` and
`PERKEEP_PASSWORD` set. It writes records, so point it at the throwaway stack.

## Deploy

The `full` Trove image builds the app. To try your checkout in the whole stack,
build the image and name it with `TROVE_IMAGE`:

```bash
docker build --target full -t trove:dev .
```
