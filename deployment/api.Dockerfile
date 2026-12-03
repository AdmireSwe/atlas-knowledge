FROM ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d AS uv
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS python

FROM python AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_NO_CACHE=1
WORKDIR /opt/atlas
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src/ src/
ARG LOCAL_MODELS=false
RUN --mount=type=secret,id=build_ca \
    if [ -f /run/secrets/build_ca ]; then export SSL_CERT_FILE=/run/secrets/build_ca; fi; \
    case "$LOCAL_MODELS" in \
      false) uv sync --locked --no-dev --no-editable ;; \
      true) uv sync --locked --no-dev --no-editable --all-extras ;; \
      *) exit 2 ;; esac && chmod -R a+rX .venv

FROM python
RUN --mount=type=bind,source=deployment/patch-bookworm.sh,target=/tmp/patch-bookworm.sh,ro \
    --mount=type=secret,id=build_ca /bin/sh /tmp/patch-bookworm.sh api
# The runtime executes the locked environment copied from the build stage.
RUN python -m pip uninstall --yes pip && rm -rf /usr/local/lib/python3.12/ensurepip
WORKDIR /opt/atlas
COPY --from=build /opt/atlas/.venv .venv
COPY --chmod=0444 deployment/launcher.py launcher.py
ENV PATH="/opt/atlas/.venv/bin:${PATH}" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN python -c "from ctypes import CDLL; CDLL('libseccomp.so.2')"
USER 10001:10001
ENTRYPOINT ["python", "/opt/atlas/launcher.py"]
CMD ["serve"]
