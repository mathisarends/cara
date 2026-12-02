FROM python:3.14-slim-bookworm
RUN pip install --no-cache-dir 'harnessed[skills]==0.31.0'
ARG PACKAGES=""
RUN if [ -n "$PACKAGES" ]; then apt-get update && apt-get install -y --no-install-recommends $PACKAGES && rm -rf /var/lib/apt/lists/*; fi
COPY worker.py /opt/cara/worker.py
WORKDIR /workspace
ENV HOME=/workspace/.home
ENV PATH="${PATH}:/workspace/bin:/workspace/.home/.local/bin"
USER 1000:1000
ENTRYPOINT ["python", "-I", "-u", "/opt/cara/worker.py"]
