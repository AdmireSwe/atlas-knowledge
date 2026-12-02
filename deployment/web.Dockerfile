FROM node:24-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS build
WORKDIR /build
COPY frontend/package*.json ./
RUN --mount=type=secret,id=build_ca \
    if [ -f /run/secrets/build_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/build_ca; fi; \
    npm ci --no-fund --no-audit
COPY frontend/ ./
RUN npm run build && chmod -R a+rX dist && \
    node -e "require('node:fs').writeFileSync('/tmp/public-ca.pem', require('node:tls').rootCertificates.join('\n') + '\n')"

FROM debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e
# The minimal Debian base has the archive signing keys. Supply HTTPS trust for apt.
COPY --from=build /tmp/public-ca.pem /etc/ssl/certs/ca-certificates.crt
RUN --mount=type=bind,source=deployment/patch-bookworm.sh,target=/tmp/patch-bookworm.sh,ro \
    --mount=type=secret,id=build_ca /bin/sh /tmp/patch-bookworm.sh web
COPY --from=build /build/dist/ /usr/share/nginx/html/
COPY --chmod=0444 deployment/nginx.conf /etc/nginx/nginx.conf
USER 101:101
ENTRYPOINT ["nginx"]
CMD ["-g", "daemon off;"]
