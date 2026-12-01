# Zygos / Astra → AgentArts runtime image (must be built on ARM64 / Kunpeng)
# Formal flow: Python Host + Node TS AgentLoop (engine=ts), MaaS client.

FROM node:24-bookworm-slim AS nodebin

FROM python:3.10-slim-bookworm

ENV DOCKER_CONTAINER=true \
    HUAWEICLOUD_SDK_REGION=cn-southwest-2 \
    ASTRA_SOLVER_ENGINE=ts \
    ASTRA_PROFILE=cloud \
    ASTRA_MAX_MODEL_CALLS=48 \
    ASTRA_MAX_WORK_UNITS=12 \
    ASTRA_MAX_EFFECTS=2 \
    ASTRA_MAX_REVIEWS=1 \
    ASTRA_MAX_METHOD_LOADS=2 \
    ASTRA_MAX_REPAIRS=1 \
    ASTRA_MAX_CONSENSUS=2 \
    ASTRA_MAX_R0=0 \
    ASTRA_PROBLEM_SECONDS=600 \
    ASTRA_TS_MIN_PROBLEM_SECONDS=180 \
    AGENT_RUN_PORT=8080 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DEBIAN_FRONTEND=noninteractive

# Node binary for the packaged stdio-runtime bundle
COPY --from=nodebin /usr/local/bin/node /usr/local/bin/node
COPY --from=nodebin /usr/local/lib/node_modules /usr/local/lib/node_modules

# Huawei apt mirrors (Kunpeng ECS often stalls on default Debian mirrors)
RUN set -eux; \
    sed -i 's|deb.debian.org|mirrors.huaweicloud.com|g; s|security.debian.org|mirrors.huaweicloud.com|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || \
    sed -i 's|deb.debian.org|mirrors.huaweicloud.com|g; s|security.debian.org|mirrors.huaweicloud.com|g' /etc/apt/sources.list; \
    groupadd -g 1000 appuser; \
    useradd -u 1000 -g 1000 -m -s /bin/bash appuser; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates libgomp1 libgfortran5; \
    rm -rf /var/lib/apt/lists/*; \
    node -v

WORKDIR /app

COPY requirements.txt requirements-agentarts.txt ./
RUN pip install --no-cache-dir -r requirements-agentarts.txt \
    -i https://repo.huaweicloud.com/repository/pypi/simple \
    --trusted-host repo.huaweicloud.com

COPY --chown=appuser:appuser . .

RUN chmod -R a+rX /app \
    && test -f /app/release/stdio-runtime.bundle.mjs \
    && test -f /app/app.py

EXPOSE 8080
USER appuser

CMD ["python", "-m", "app"]
