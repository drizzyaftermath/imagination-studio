# Ours (Choppers): a runtime image for Imagination Studio on a RunPod Pod. Upstream ships no runtime image (its
# Dockerfile.ghcr is a carrier of prebuilt engines for a DGX Spark and a Mac), so this is the machine its NVIDIA Linux
# install expects (docs/rtx-pro-6000.md: Ubuntu 24.04, CUDA 13 toolkit, git, ffmpeg, curl), the studio's code
# unchanged in /opt/imagination, and our parts in /opt/choppers. No models and no Python environment in the image:
# choppers/entry.sh runs the studio's own installer into the volume (/workspace/imagination) on the first start.
# Built by .github/workflows/choppers-image.yml as ghcr.io/drizzyaftermath/imagination-studio:latest.
FROM nvidia/cuda:13.0.3-devel-ubuntu24.04
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 LANG=C.UTF-8
# git/ffmpeg/curl: the installer's own needs; unzip: Finish; build tools: the CUDA engines; the libraries Playwright's
# Chromium needs (motion graphics)
RUN apt-get update && apt-get install -y --no-install-recommends \
      git ffmpeg curl ca-certificates unzip xz-utils sudo build-essential cmake pkg-config python3 python3-venv \
      procps less nano tmux \
      libnss3 libnspr4 libatk1.0-0t64 libatk-bridge2.0-0t64 libcups2t64 libxkbcommon0 libxcomposite1 libxdamage1 \
      libxfixes3 libxrandr2 libgbm1 libpango-1.0-0 libcairo2 libasound2t64 libdrm2 fonts-liberation \
 && rm -rf /var/lib/apt/lists/*
# ttyd: our web terminal (RunPod's own needs RunPod's /start.sh, which this image hasn't). The project's own static
# build from its GitHub release, checksum checked, so it doesn't depend on a distribution packaging it.
RUN curl -fsSL -o /usr/local/bin/ttyd https://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd.x86_64 \
 && echo "8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55  /usr/local/bin/ttyd" | sha256sum -c - \
 && chmod +x /usr/local/bin/ttyd
# uv: the installer makes the studio's Python 3.12 environment with it (in the volume, so a new Pod reuses it)
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/
# Tailscale (tailscale.sh): the project's own static binaries from its official image, pinned
COPY --from=docker.io/tailscale/tailscale:v1.98.10 /usr/local/bin/tailscale /usr/local/bin/tailscaled /usr/local/bin/
COPY . /opt/imagination
COPY choppers/pyshim /opt/choppers/pyshim
COPY choppers/pod_guard.py choppers/entry.sh choppers/link_models.py choppers/status_page.py choppers/tailscale.sh choppers/keep_signins.sh choppers/build_cache.sh /opt/choppers/
RUN chmod +x /opt/choppers/entry.sh \
 && tailscale version && bash -n /opt/choppers/tailscale.sh && bash -n /opt/choppers/keep_signins.sh && bash -n /opt/choppers/build_cache.sh \
 && CHOPPERS_RUN=/tmp/guardtest CHOPPERS_GUARD_CONFIG=/dev/null CHOPPERS_GUARD_FOR=imagination python3 /opt/choppers/pod_guard.py status \
 && IMAGINATION_DATA=/tmp/guardtest SPARK_MODELS=/tmp/guardtest/models IMAGINATION_SHARED_MODELS=/tmp/none python3 /opt/choppers/link_models.py \
 && rm -rf /tmp/guardtest
EXPOSE 7870 7681
CMD ["bash", "/opt/choppers/entry.sh"]
