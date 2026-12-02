FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS public-trust
FROM pgvector/pgvector:pg17@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd

# The minimal database base omits the public CA bundle required for signed HTTPS updates.
COPY --from=public-trust /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt

# The upstream entrypoint uses gosu only when started as root. The named data volume
# inherits the postgres directory ownership from this image on initial creation.
RUN --mount=type=bind,source=deployment/patch-bookworm.sh,target=/tmp/patch-bookworm.sh,ro \
    --mount=type=secret,id=build_ca \
    /bin/sh /tmp/patch-bookworm.sh postgres && rm /usr/local/bin/gosu
USER postgres
