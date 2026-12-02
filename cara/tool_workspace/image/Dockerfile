# syntax=docker/dockerfile:1
FROM scratch AS releases-amd64
ADD --checksum=sha256:a74857da765948ef69fb61c68a9a5c9fb79307d5f2abf59ca2a0fa3958d8553f https://github.com/mathisarends/spoti/releases/download/v0.3.0/spoti_linux_amd64.tar.gz /spoti.tgz
ADD --checksum=sha256:93914e1e0762e29aecb9613850ce1fb748fc96253eecb73f6d6a24e04154aab2 https://github.com/mathisarends/huego/releases/download/v0.3.0/huego_linux_amd64.tar.gz /huego.tgz
ADD --checksum=sha256:8af3567397b37822cf3260cd4d79cfa9fdffad5cdcf4a963c7506a2f5a4910db https://github.com/steipete/sonoscli/releases/download/v0.3.6/sonoscli_0.3.6_linux_amd64.tar.gz /sonos.tgz

FROM scratch AS releases-arm64
ADD --checksum=sha256:a6840bdfde426865f1010d20035b02d97176981e32da42ef93df3a0aebb8fa0e https://github.com/mathisarends/spoti/releases/download/v0.3.0/spoti_linux_arm64.tar.gz /spoti.tgz
ADD --checksum=sha256:f9693f323fed171ece2d3d1cd56e23c899c46c041e59b98f9c7d6b64ed91a597 https://github.com/mathisarends/huego/releases/download/v0.3.0/huego_linux_arm64.tar.gz /huego.tgz
ADD --checksum=sha256:2b419de3e7cacbf61576242464ab7ca2d594f5b7f2278f9c4d26a96a2f9b72ea https://github.com/steipete/sonoscli/releases/download/v0.3.6/sonoscli_0.3.6_linux_arm64.tar.gz /sonos.tgz

FROM releases-${TARGETARCH} AS releases
FROM python:3.14-slim-bookworm
RUN pip install --no-cache-dir 'harnessed[skills]==0.31.0'
RUN --mount=from=releases,target=/archives \
    mkdir -p /opt/cara/bin && \
    tar -xOzf /archives/spoti.tgz spoti > /opt/cara/bin/spoti && \
    tar -xOzf /archives/huego.tgz huego > /opt/cara/bin/huego && \
    tar -xOzf /archives/sonos.tgz ./sonos > /opt/cara/bin/sonos && \
    chmod 755 /opt/cara/bin/*
ARG PACKAGES=""
RUN if [ -n "$PACKAGES" ]; then apt-get update && apt-get install -y --no-install-recommends $PACKAGES && rm -rf /var/lib/apt/lists/*; fi
COPY worker.py /opt/cara/worker.py
COPY skills /opt/cara/skills
WORKDIR /workspace
ENV HOME=/workspace/.home
ENV PATH="${PATH}:/workspace/bin:/workspace/.home/.local/bin:/opt/cara/bin"
USER 1000:1000
ENTRYPOINT ["python", "-I", "-u", "/opt/cara/worker.py"]
