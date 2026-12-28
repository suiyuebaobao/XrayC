# 面板专用运行镜像。只从固定架构的基础镜像、发行二进制及白名单资源构建。
# 与根 Dockerfile 复用 PostgreSQL 16 工具和接入节点安装脚本，不携带节点镜像或用户配置。
ARG DB_TOOLS=scratch
ARG BASE=scratch
FROM ${DB_TOOLS} AS pg-client
FROM ${BASE}
RUN apt-get -o Acquire::Retries=3 update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    bash ca-certificates curl libpq5 libreadline8 openssh-client sshpass rsync openssl \
 && rm -rf /var/lib/apt/lists/*
COPY --from=pg-client /usr/lib/postgresql/16 /usr/lib/postgresql/16
COPY --from=pg-client /usr/share/postgresql/16 /usr/share/postgresql/16
ENV API_BIND=0.0.0.0:3000
ENV PATH="/usr/lib/postgresql/16/bin:${PATH}"
RUN psql --version && pg_dump --version && pg_restore --version && pg_isready --version && curl --version
WORKDIR /app
COPY migrations/ ./migrations/
COPY scripts/ ./scripts/
COPY bin/ /usr/local/bin/
ARG PANEL_VERSION
LABEL org.opencontainers.image.version="${PANEL_VERSION}" org.opencontainers.image.title="XrayC Panel API and Worker"
CMD ["xrayc-api"]
