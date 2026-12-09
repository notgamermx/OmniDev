FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git nodejs npm \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 1000 sandbox \
    && useradd -m -u 1000 -g 1000 -s /bin/sh sandbox
WORKDIR /workspace
ENV PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
