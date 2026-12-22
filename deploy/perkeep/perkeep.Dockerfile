# syntax=docker/dockerfile:1
# Perkeep v0.12 with one fix: claims-deadlock.patch. Delete both files and pin
# the upstream image again when a release has the fix.
#
#   docker build -f deploy/perkeep/perkeep.Dockerfile -t trove-perkeep:v0.12-claimsfix deploy/perkeep

# The Go of Perkeep's own Dockerfile, on the Debian that the image below uses.
FROM golang:1.25.4-trixie@sha256:a02d35efc036053fdf0da8c15919276bf777a80cbfda6a35c5e9f087e652adfc AS build
WORKDIR /go/src/perkeep.org
# The commit of the v0.12 tag.
ADD --keep-git-dir=true https://github.com/perkeep/perkeep.git#9112586dde66ef8b3dedd36a9d553af2c39978e8 .
COPY claims-deadlock.patch /tmp/
RUN git apply /tmp/claims-deadlock.patch
RUN go run make.go -targets=perkeep.org/server/perkeepd

# The image compose.yaml pins, with only perkeepd replaced.
FROM ghcr.io/perkeep/perkeep@sha256:742fa93e8c1e30a6f44a4ac6e5c98770ca8e56ff3ce968e1091b86ba61f8ea2a
COPY --from=build /go/bin/perkeepd /home/keepy/bin/perkeepd
