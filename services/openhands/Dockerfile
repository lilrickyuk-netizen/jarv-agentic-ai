# JAI's engineering sandbox: the OpenHands Software Agent SDK (MIT) 1.58.2 with the toolchain JAI's own agents use
# (git, Node 24 with npm, pnpm and yarn, uv with Python 3.12 to 3.14, Task, Terraform, Helm, Syft, Trivy, Gitleaks,
# a C compiler, jq, ripgrep, mise for any other language, and ffmpeg with headless Chromium for video work). The service (app/server.py) runs as root and holds the tokens; the
# agent's shell runs as the unprivileged user "openhands" (uid 1000, the owner of the workspace folders), so it
# cannot read them. No Docker socket, no database and no other service's secrets are in this container.
ARG NODE_IMAGE=node:24.21.0-bookworm-slim
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.12.17
ARG MISE_IMAGE=ghcr.io/jdx/mise:2026.10.4
ARG DENO_IMAGE=denoland/deno:bin-2.9.8
FROM ${NODE_IMAGE} AS node
FROM ${UV_IMAGE} AS uv
FROM ${MISE_IMAGE} AS mise
FROM ${DENO_IMAGE} AS deno
# whisper.cpp's whisper-cli (MIT), built from its official source at a pinned release for short-editing's word
# timings (Melvynx/video-agent-skills: it looks for whisper-cli on the PATH on Linux). Built here so cmake and the
# sources stay out of the sandbox; generic CPU code (GGML_NATIVE off) so the image runs on any x86-64 machine.
FROM python:3.12-slim-bookworm AS whisper
ARG WHISPER_CPP_VERSION=v1.9.6
ARG WHISPER_CPP_COMMIT=96ec4d9823e9d0211944172da35f9f29134af990
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates git cmake build-essential \
    && git clone -q --depth 1 --branch "${WHISPER_CPP_VERSION}" https://github.com/ggml-org/whisper.cpp.git /src \
    && test "$(git -C /src rev-parse HEAD)" = "${WHISPER_CPP_COMMIT}" \
    && cmake -S /src -B /build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF \
       -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF \
    && cmake --build /build -j"$(nproc)" --target whisper-cli \
    && install -m 0755 /build/bin/whisper-cli /usr/local/bin/whisper-cli

FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 LITELLM_LOCAL_MODEL_COST_MAP=True

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl git openssh-client build-essential jq unzip ripgrep tmux procps less \
    && rm -rf /var/lib/apt/lists/*

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && ln -s ../lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack \
    && corepack enable --install-directory /usr/local/bin pnpm yarn \
    && npm cache clean --force
COPY --from=uv /uv /uvx /usr/local/bin/
COPY --from=mise /usr/local/bin/mise /usr/local/bin/mise
ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_LINK_MODE=copy npm_config_package_import_method=copy \
    COREPACK_ENABLE_DOWNLOAD_PROMPT=0 MISE_YES=1
RUN uv python install 3.12 3.13 3.14 && chmod -R a+rX /opt/uv-python

ARG TASK_VERSION=3.52.0
ARG TERRAFORM_VERSION=1.16.3
ARG HELM_VERSION=4.3.0
ARG SYFT_VERSION=1.55.0
ARG TRIVY_VERSION=0.76.1
ARG GITLEAKS_VERSION=8.30.1
RUN set -eu; cd /tmp \
    && curl -fsSLO "https://github.com/go-task/task/releases/download/v${TASK_VERSION}/task_linux_amd64.tar.gz" \
    && curl -fsSLO "https://github.com/go-task/task/releases/download/v${TASK_VERSION}/task_checksums.txt" \
    && grep " task_linux_amd64.tar.gz$" task_checksums.txt | sha256sum -c - \
    && tar -xzf task_linux_amd64.tar.gz -C /usr/local/bin task \
    && curl -fsSLO "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/terraform_${TERRAFORM_VERSION}_linux_amd64.zip" \
    && curl -fsSLO "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/terraform_${TERRAFORM_VERSION}_SHA256SUMS" \
    && grep " terraform_${TERRAFORM_VERSION}_linux_amd64.zip$" "terraform_${TERRAFORM_VERSION}_SHA256SUMS" | sha256sum -c - \
    && unzip -o -q "terraform_${TERRAFORM_VERSION}_linux_amd64.zip" terraform -d /usr/local/bin \
    && curl -fsSLO "https://get.helm.sh/helm-v${HELM_VERSION}-linux-amd64.tar.gz" \
    && curl -fsSLO "https://get.helm.sh/helm-v${HELM_VERSION}-linux-amd64.tar.gz.sha256sum" \
    && sha256sum -c "helm-v${HELM_VERSION}-linux-amd64.tar.gz.sha256sum" \
    && tar -xzf "helm-v${HELM_VERSION}-linux-amd64.tar.gz" --strip-components=1 -C /usr/local/bin linux-amd64/helm \
    && curl -fsSLO "https://github.com/anchore/syft/releases/download/v${SYFT_VERSION}/syft_${SYFT_VERSION}_linux_amd64.tar.gz" \
    && curl -fsSLO "https://github.com/anchore/syft/releases/download/v${SYFT_VERSION}/syft_${SYFT_VERSION}_checksums.txt" \
    && grep " syft_${SYFT_VERSION}_linux_amd64.tar.gz$" "syft_${SYFT_VERSION}_checksums.txt" | sha256sum -c - \
    && tar -xzf "syft_${SYFT_VERSION}_linux_amd64.tar.gz" -C /usr/local/bin syft \
    && curl -fsSLO "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_checksums.txt" \
    && TRIVY_TGZ="$(grep -Eio "trivy_${TRIVY_VERSION}_linux[-_](64bit|amd64)\.tar\.gz" "trivy_${TRIVY_VERSION}_checksums.txt" | head -1)" \
    && test -n "$TRIVY_TGZ" \
    && curl -fsSLO "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/${TRIVY_TGZ}" \
    && grep " ${TRIVY_TGZ}$" "trivy_${TRIVY_VERSION}_checksums.txt" | sha256sum -c - \
    && tar -xzf "${TRIVY_TGZ}" -C /usr/local/bin trivy \
    && curl -fsSLO "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_checksums.txt" \
    && GITLEAKS_TGZ="$(grep -Eio "gitleaks_${GITLEAKS_VERSION}_linux_(x64|amd64)\.tar\.gz" "gitleaks_${GITLEAKS_VERSION}_checksums.txt" | head -1)" \
    && test -n "$GITLEAKS_TGZ" \
    && curl -fsSLO "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/${GITLEAKS_TGZ}" \
    && grep " ${GITLEAKS_TGZ}$" "gitleaks_${GITLEAKS_VERSION}_checksums.txt" | sha256sum -c - \
    && tar -xzf "${GITLEAKS_TGZ}" -C /usr/local/bin gitleaks \
    && rm -rf /tmp/* \
    && task --version && terraform version && helm version --short && syft version && trivy --version && gitleaks version

# After the toolchain, so adding these never makes Docker download the pinned tools again.
# Video and browser work (BRAG Slim launch videos, rendering a project's real UI): ffmpeg, headless Chromium and
# fonts, so a specialist can draw frames in a browser and render the MP4 itself.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg chromium fonts-liberation fonts-dejavu-core fonts-noto-core fonts-noto-color-emoji \
        libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
ENV CHROME_PATH=/usr/bin/chromium PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium PUPPETEER_SKIP_DOWNLOAD=1 \
    JAI_SKILLS_DIR=/jai/skills

# The agent's user, and git for it: commits it makes are authored as JAI; the workspace folders belong to the
# Windows user, so git is told they are safe.
RUN useradd --create-home --uid 1000 --shell /bin/bash openhands \
    && git config --system user.name "JAI" && git config --system user.email "jai@jarv.local" \
    && git config --system safe.directory '*' && git config --system init.defaultBranch main

RUN pip install "openhands-sdk==1.58.2" "openhands-tools==1.58.2" "fastapi>=0.115,<1" "uvicorn[standard]>=0.30,<1" \
        "httpx>=0.28,<1" "pytest>=8,<10"

# Hyperframes, the renderer the BRAG and Hyperframes skills call as `npx hyperframes`: installed once at the version
# that renders in this sandbox, which npx then uses instead of fetching the newest (npx runs an installed package
# when the command names no version). 17 November: 0.9.64 hung at capture start with 0 frames, render after render;
# 0.9.58 rendered each 22-second ad in about 73 seconds. 0.9.65 (17 November) changes nothing in capture. Raise it
# only after a render of the newer version passes here. It comes after the large installs above, so a rebuild for
# a new version downloads only Hyperframes (18 November: putting it earlier re-downloaded OpenHands, and a slow
# connection timed the build out).
ARG HYPERFRAMES_VERSION=0.9.58
RUN npm install -g "hyperframes@${HYPERFRAMES_VERSION}" && npm cache clean --force

# Hyperframes' voice: `hyperframes tts` runs Kokoro through kokoro-onnx (MIT) and soundfile (BSD-3-Clause) in Python.
# Installed once here in their own environment, which Hyperframes uses through HYPERFRAMES_PYTHON (its documented
# override), so a video no longer installs them in every run and they cannot clash with OpenHands' packages. The
# agent's shell is a login shell (su openhands -), which keeps none of the image's environment, so the setting is
# also in /etc/profile.d. The voice models (about 340 MB) download once into the sandbox home, which is kept.
ARG KOKORO_ONNX_VERSION=0.6.1
ARG SOUNDFILE_VERSION=0.14.0
RUN python3 -m venv /opt/kokoro \
    && /opt/kokoro/bin/pip install "kokoro-onnx==${KOKORO_ONNX_VERSION}" "soundfile==${SOUNDFILE_VERSION}" \
    && /opt/kokoro/bin/python -c "import kokoro_onnx, soundfile" \
    && chmod -R a+rX /opt/kokoro \
    && printf 'export HYPERFRAMES_PYTHON=/opt/kokoro/bin/python\n' > /etc/profile.d/jai-voice.sh \
    && chmod 644 /etc/profile.d/jai-voice.sh
ENV HYPERFRAMES_PYTHON=/opt/kokoro/bin/python

# OpenMontage (calesthio/OpenMontage, AGPL-3.0): an agent-run video studio (character animation, animated explainers,
# starting from a reference video), at a pinned commit in /opt/openmontage, owned by the agent's user because the
# studio keeps its working files in its own folder; its projects go into the mission's folder
# (OPENMONTAGE_PROJECTS_DIR). Its Python environment has its own requirements plus what its reference-video analysis
# and character renders import (faster-whisper, PySceneDetect with OpenCV, Playwright with its Chromium). It renders
# through the Hyperframes installed above. Its Remotion composer is installed further down (22 November).
# Its face tracker (tools/analysis/face_tracker.py) asks for "pip install mediapipe opencv-python" and calls
# MediaPipe's mp.solutions.face_detection, falling back to OpenCV's Haar cascade (25 November, mission 1d110524: the
# sandbox had neither, opencv-python-headless 5.1 has no cascade classifier, and the agent downgraded OpenCV and NumPy
# at run time). MediaPipe 0.10.21 is the last release with mp.solutions (0.10.30 and later dropped it) and needs
# NumPy below 2; it brings opencv-contrib-python, which has both the cascade and what PySceneDetect needs, so
# PySceneDetect is installed without its own OpenCV. The set was tested: the face tracker runs with MediaPipe, and
# OpenMontage's test suite gives the same result as with NumPy 2.
ARG MEDIAPIPE_VERSION=0.10.21 OPENCV_CONTRIB_VERSION=4.11.0.86 NUMPY_VERSION=1.26.4
ARG OPENMONTAGE_COMMIT=2e003e65fa99a0f329478a2c1cdcf26bc481933a
RUN git clone --quiet https://github.com/calesthio/OpenMontage.git /opt/openmontage \
    && git -C /opt/openmontage checkout --quiet "${OPENMONTAGE_COMMIT}" \
    && rm -rf /opt/openmontage/.git \
    && python3 -m venv /opt/openmontage/.venv \
    && /opt/openmontage/.venv/bin/pip install -r /opt/openmontage/requirements.txt \
        "faster-whisper>=1.1,<2" "scenedetect>=0.6.4,<0.7" "playwright>=1.49,<2" \
        "mediapipe==${MEDIAPIPE_VERSION}" "opencv-contrib-python==${OPENCV_CONTRIB_VERSION}" \
        "numpy==${NUMPY_VERSION}" \
    && /opt/openmontage/.venv/bin/python -c "import cv2, mediapipe as mp; mp.solutions.face_detection; \
cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_frontalface_default.xml')" \
    && PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright /opt/openmontage/.venv/bin/python -m playwright install \
        --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && chown -R openhands:openhands /opt/openmontage && chmod -R a+rX /opt/ms-playwright \
    && printf 'export OPENMONTAGE_HOME=/opt/openmontage\nexport PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright\n' \
        > /etc/profile.d/jai-studio.sh && chmod 644 /etc/profile.d/jai-studio.sh
ENV OPENMONTAGE_HOME=/opt/openmontage PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright

# Research before content (22 November). yt-dlp (Unlicense) lists a niche's channels and their Shorts with view
# counts, free and with no account, for the outlier research (video-agent-skills' studio-script viral research), and
# OpenMontage's own reference-video tools need it too: its video_downloader and video_analyzer import yt_dlp, and its
# transcript_fetcher imports youtube-transcript-api, neither of which its requirements.txt installs, so a reference
# given as a link could not be opened. YouTube needs a JavaScript runtime: Deno, yt-dlp's default runtime and the
# one OpenMontage's install instructions name, copied from Deno's official binary image as its README shows.
# yt-dlp[default] brings yt-dlp-ejs, YouTube's challenge solver. PyAV is held below 19 (23 November): PyAV 19.0.0
# (29 September 2026) removed av.open's metadata_errors option, which every faster-whisper release up to 1.2.1 passes
# when it reads a file, so OpenMontage's transcription failed on every video; PyAV 18.1 still has it. The command-line yt-dlp has its own environment, so
# its dependencies never touch the sandbox service's. 25 November (mission 84779dd7): 2026.10.26 failed YouTube's n
# challenge ("n challenge solving failed", only audio or 240p-480p offered); 2026.11.23 asks for YouTube's "tv"
# player script instead of the "main" one whose challenge yt-dlp-ejs could not solve, and adds the ios_producer
# fallback client. It pins yt-dlp-ejs 0.8.0 (brought by [default]) and asks for Deno 2.9.8 or newer (its deno extra).
ARG YT_DLP_VERSION=2026.11.23
ARG YOUTUBE_TRANSCRIPT_API_VERSION=1.2.5
COPY --from=deno /deno /usr/local/bin/deno
COPY --from=whisper /usr/local/bin/whisper-cli /usr/local/bin/whisper-cli
RUN whisper-cli --help 2>&1 | grep -q -- "--output-json-full"
RUN deno --version \
    && python3 -m venv /opt/yt-dlp \
    && /opt/yt-dlp/bin/pip install --no-cache-dir "yt-dlp[default]==${YT_DLP_VERSION}" \
    && ln -s /opt/yt-dlp/bin/yt-dlp /usr/local/bin/yt-dlp \
    && yt-dlp -v 2>&1 | grep -q "JS runtimes: deno-" \
    && /opt/openmontage/.venv/bin/pip install --no-cache-dir "yt-dlp[default]==${YT_DLP_VERSION}" \
        "youtube-transcript-api==${YOUTUBE_TRANSCRIPT_API_VERSION}" "av>=18.1,<19" \
    && /opt/openmontage/.venv/bin/python -c "import numpy, cv2, mediapipe as mp; \
assert numpy.__version__ == '${NUMPY_VERSION}' and cv2.__version__ == '${OPENCV_CONTRIB_VERSION}'.rsplit('.', 1)[0], (numpy.__version__, cv2.__version__); \
mp.solutions.face_detection" \
    && chown -R openhands:openhands /opt/openmontage/.venv

# OpenMontage's Remotion composer (22 November): the second half of OpenMontage's own setup (its README: requirements,
# then `npm install` in remotion-composer), left out on 18 November. Without it the studio had no word-level captions,
# title, stat-card or transition components, and the agent wrote its own caption and layout code instead, slowly and
# badly. Installed exactly as its package-lock.json pins it (npm ci), with the headless Chrome Remotion renders with
# (`remotion browser ensure`), so a render needs no download. OpenMontage's render_demo.py renders its zero-key demos
# with it. Remotion is free for individuals and companies of up to three people (remotion.dev/license).
RUN cd /opt/openmontage/remotion-composer \
    && npm ci --no-audit --no-fund \
    && npx remotion browser ensure \
    && npm cache clean --force \
    && chown -R openhands:openhands /opt/openmontage/remotion-composer

# Microsoft's Playwright CLI (Apache-2.0), the `playwright-cli` command its skill drives (24 November, audit batch 1:
# the skill was offered and the command was installed nowhere). Pinned to 0.1.24, the version in package.json at the
# skill pack's pinned commit (skill_packs.PACKS["playwright-cli"], b217248), so the skill and the command match. It
# opens the sandbox's own Chromium (PLAYWRIGHT_MCP_EXECUTABLE_PATH, its documented setting) without Chrome's sandbox,
# which needs user namespaces a container does not give; its update notice is off because the version is pinned.
# Also in /etc/profile.d, because the agent's login shell keeps none of the image's environment.
ARG PLAYWRIGHT_CLI_VERSION=0.1.24
RUN npm install -g "@playwright/cli@${PLAYWRIGHT_CLI_VERSION}" && npm cache clean --force \
    && printf 'export PLAYWRIGHT_MCP_EXECUTABLE_PATH=/usr/bin/chromium\nexport PLAYWRIGHT_MCP_SANDBOX=false\nexport NO_UPDATE_NOTIFIER=1\n' \
        > /etc/profile.d/jai-playwright-cli.sh && chmod 644 /etc/profile.d/jai-playwright-cli.sh
ENV PLAYWRIGHT_MCP_EXECUTABLE_PATH=/usr/bin/chromium PLAYWRIGHT_MCP_SANDBOX=false NO_UPDATE_NOTIFIER=1

# The Claude Agent SDK (MIT) with the Claude Code engine it bundles, for JAI's non-development work (24 November, audit
# batch 3: app/claude_run.py). Pinned to the version its tests ran against (with its bundled Claude Code 2.1.331);
# it installs beside OpenHands 1.58.2 with no conflict. After the large installs above, so changing it downloads only
# this layer.
ARG CLAUDE_AGENT_SDK_VERSION=0.2.188
RUN pip install "claude-agent-sdk==${CLAUDE_AGENT_SDK_VERSION}" \
    && python -c "import claude_agent_sdk, openhands.sdk"

# Richard's character videos (30 November): his cartoon character (studio/kits/plexecute-character) talks on screen,
# lip-synced to a voice. Rhubarb Lip Sync (MIT, Daniel Wolf) turns speech into mouth shapes A to H and X; the official
# 1.14.0 Linux release, checked against its SHA-256, with its speech models in res/ beside the binary. faster-whisper's
# base.en model (MIT, in OpenMontage's environment) is downloaded once here for the word timings of captions and
# expressions, so a mission never waits for it (writable: Hugging Face keeps its lock files beside the model).
# Before the studio's own files, so changing a kit never downloads these.
ARG RHUBARB_VERSION=1.14.0
ARG RHUBARB_SHA256=a9a9074862cff47b2d59b8bf399a678a3b0b74f9452ad6ad94cb292913dd8667
RUN curl -fsSL -o /tmp/rhubarb.zip \
        "https://github.com/DanielSWolf/rhubarb-lip-sync/releases/download/v${RHUBARB_VERSION}/Rhubarb-Lip-Sync-${RHUBARB_VERSION}-Linux.zip" \
    && echo "${RHUBARB_SHA256}  /tmp/rhubarb.zip" | sha256sum -c - \
    && unzip -q /tmp/rhubarb.zip -d /opt && rm /tmp/rhubarb.zip \
    && ln -s "/opt/Rhubarb-Lip-Sync-${RHUBARB_VERSION}-Linux/rhubarb" /usr/local/bin/rhubarb \
    && chmod -R a+rX "/opt/Rhubarb-Lip-Sync-${RHUBARB_VERSION}-Linux" \
    && rhubarb --version | grep -q "${RHUBARB_VERSION}" \
    && mkdir -p /opt/jai-whisper \
    && /opt/openmontage/.venv/bin/python -c "from faster_whisper import WhisperModel; \
WhisperModel('base.en', device='cpu', compute_type='int8', download_root='/opt/jai-whisper')" \
    && chmod -R a+rwX /opt/jai-whisper
ENV JAI_PUPPET_WHISPER_DIR=/opt/jai-whisper
# The studio's character kits and jai-puppet (studio/puppet/jai_puppet.py), run in OpenMontage's environment, which has
# faster-whisper with PyAV below 19. Also in /etc/profile.d, because the agent's login shell keeps none of the image's
# environment.
COPY studio /opt/jai-studio
RUN printf '#!/bin/sh\nexec /opt/openmontage/.venv/bin/python /opt/jai-studio/puppet/jai_puppet.py "$@"\n' \
        > /usr/local/bin/jai-puppet && chmod 755 /usr/local/bin/jai-puppet && chmod -R a+rX /opt/jai-studio \
    && printf 'export JAI_PUPPET_WHISPER_DIR=/opt/jai-whisper\n' > /etc/profile.d/jai-puppet.sh \
    && chmod 644 /etc/profile.d/jai-puppet.sh \
    && jai-puppet tags | grep -q head_in_hands

# Blender 4.5 LTS (GPL), Blender's own Linux build at a pinned version and checksum (1 December 2026: Richard asked
# for it, so JAI can make 3D scenes and characters). Here it builds scenes and makes quick low-resolution checks
# headless (`blender -b`, Cycles on the CPU, EEVEE and Workbench through Mesa's software OpenGL). Renders started with
# start_render run on a GPU rented for them (apps/backend/app/core/creative/blender_render.py: "blender etc must use
# the rented gpu"), with the same Blender build, never on Richard's card.
ARG BLENDER_VERSION=4.5.17
ARG BLENDER_SHA256=b7d09d1aa7c346fed1e56390e815dbf1589d47324734fbad9e2007fe75ca0b8d
RUN apt-get update && apt-get install -y --no-install-recommends \
        xz-utils libx11-6 libxi6 libxrender1 libxfixes3 libxxf86vm1 libxkbcommon0 libsm6 libice6 libvulkan1 \
        libegl1 libgl1-mesa-dri libegl-mesa0 \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL --retry 5 --retry-all-errors -o /tmp/blender.tar.xz \
        "https://download.blender.org/release/Blender${BLENDER_VERSION%.*}/blender-${BLENDER_VERSION}-linux-x64.tar.xz" \
    && echo "${BLENDER_SHA256}  /tmp/blender.tar.xz" | sha256sum -c - \
    && mkdir -p /opt/blender && tar -xJf /tmp/blender.tar.xz -C /opt/blender --strip-components=1 \
    && rm /tmp/blender.tar.xz && ln -s /opt/blender/blender /usr/local/bin/blender \
    && blender -b --version | grep -q "Blender ${BLENDER_VERSION}"

# Astryx (MIT), Meta's React design system, through its own CLI (2 December 2026, Richard: "yes astrxdesign"): component,
# hook and template docs, page scaffolding, themes and codemods for the agents that build React interfaces. The agents
# run commands, so the CLI itself, not its MCP server (which is for tools that cannot). Pinned like HyperFrames;
# a project gets its own version with `npm install @astryxdesign/core` and `astryx init`.
ARG ASTRYX_CLI_VERSION=0.7.17
RUN npm install -g "@astryxdesign/cli@${ASTRYX_CLI_VERSION}" && npm cache clean --force \
    && astryx --version | grep -q "${ASTRYX_CLI_VERSION}"

WORKDIR /jai
COPY app ./app
COPY tests ./tests
# jai-check: checks the way an agent should see them (failures only, passing runs cached while nothing changed).
RUN printf '#!/bin/sh\nexec python3 /jai/app/jai_check.py "$@"\n' > /usr/local/bin/jai-check \
    && chmod 755 /usr/local/bin/jai-check && chmod -R a+rX /jai/app
# jai-compare: a reference video beside your own version at the same seconds (scenes, measuring grid, side by side,
# and the frames of a drawn page encoded to MP4). It uses OpenMontage's Python, which has Playwright.
RUN printf '#!/bin/sh\nexec /opt/openmontage/.venv/bin/python /jai/app/jai_compare.py "$@"\n' \
        > /usr/local/bin/jai-compare && chmod 755 /usr/local/bin/jai-compare \
    && jai-compare --help | grep -q "side"
EXPOSE 8010
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8010/health || exit 1
CMD ["uvicorn", "app.server:app", "--host", "0.0.0.0", "--port", "8010", "--no-access-log"]
