# 面板专用 Web，复用中心反代模板，公网入口和证书交给应用商店的外部网关。
ARG BASE=scratch
FROM ${BASE}
ENV CADDY_SITE_ADDRESS=:8080
ENV XRAYC_API_UPSTREAM=api:3000
COPY Caddyfile /etc/caddy/Caddyfile
COPY web/ /srv/xrayc/frontend/
ARG PANEL_VERSION
LABEL org.opencontainers.image.version="${PANEL_VERSION}" org.opencontainers.image.title="XrayC Panel Web"
