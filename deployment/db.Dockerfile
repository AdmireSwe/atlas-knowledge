FROM pgvector/pgvector:pg17@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd

# The upstream entrypoint uses gosu only when started as root. The named data volume
# inherits the postgres directory ownership from this image on initial creation.
RUN --mount=type=bind,source=deployment/patch-bookworm.sh,target=/tmp/patch-bookworm.sh,ro \
    --mount=type=secret,id=build_ca \
    /bin/sh /tmp/patch-bookworm.sh postgres && rm /usr/local/bin/gosu
USER postgres
