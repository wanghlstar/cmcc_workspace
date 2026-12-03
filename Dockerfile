# syntax=docker/dockerfile:1
FROM --platform=$BUILDPLATFORM node:24-bookworm-slim AS web-build
# 本地构建可用 --build-arg 换成国内镜像源；默认保持官方源
ARG NPM_REGISTRY=https://registry.npmjs.org
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm config set registry "$NPM_REGISTRY" && npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run typecheck && npm run build

FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    LANG=C.UTF-8 \
    TZ=Asia/Shanghai \
    LINGXI_DATA_DIR=/data \
    LINGXI_HOST=0.0.0.0 \
    LINGXI_PORT=5500
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tzdata libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 lingxi \
    && useradd --uid 10001 --gid lingxi --no-create-home --home-dir /data lingxi \
    && install -d -m 0700 -o lingxi -g lingxi /data
ARG PIP_INDEX_URL=https://pypi.org/simple
COPY requirements.txt ./
RUN pip install --no-cache-dir -i "$PIP_INDEX_URL" -r requirements.txt
COPY app.py activity_packages.py runtime_paths.py ./
COPY workspace ./workspace
COPY features ./features
COPY templates ./templates
COPY static ./static
COPY --from=web-build /static/ui ./static/ui
COPY recharge ./recharge
COPY activities ./activities
USER 10001:10001
VOLUME ["/data"]
EXPOSE 5500
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import json, os, urllib.request; opener = urllib.request.build_opener(urllib.request.ProxyHandler({})); result = json.load(opener.open('http://127.0.0.1:' + os.environ['LINGXI_PORT'] + '/api/access/status', timeout=3)); assert result['local'] is True"]
CMD ["python", "-X", "utf8", "app.py"]
