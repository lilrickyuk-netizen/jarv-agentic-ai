# JAI's video-clip service (30 November 2026): WanGP (github.com/deepbeepmeep/Wan2GP, WanGP Community License 2.0:
# free for private and internal use, generated videos usable for any lawful purpose) on Richard's NVIDIA GPU, behind
# JAI's small API (server.py). Text-to-video, image-to-video and talking clips from a photo and a voice; models are
# downloaded by WanGP the first time each is used, into the wangp_models volume, never into the image.
#
# As JAI's image generator: slim Python with PyTorch's CUDA 12.8 build, which runs on any NVIDIA driver from the CUDA 12
# family, so no driver update (WanGP's own Dockerfile also uses torch 2.10.0+cu128). Python 3.11, as WanGP's installation
# guide gives for RTX 20XX-50XX. Attention is PyTorch's own (sdpa, set in server.py): SageAttention would need the CUDA
# toolkit to compile its kernels and changes speed, not quality.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/data/hf HOME=/home/wangp SDL_AUDIODRIVER=dummy

RUN apt-get update && apt-get install -y --no-install-recommends git curl ffmpeg libgl1 libglib2.0-0 \
        libportaudio2 libsndfile1 build-essential \
    && rm -rf /var/lib/apt/lists/* && useradd --create-home --uid 1000 wangp

ARG WANGP_REF=4f8d5edd93eca2d4f0474d9c21fa913c8ced3fa4
ARG TORCH_INDEX=https://download.pytorch.org/whl/cu128
RUN git clone https://github.com/deepbeepmeep/Wan2GP.git /opt/wangp \
    && git -C /opt/wangp checkout --quiet "$WANGP_REF" && rm -rf /opt/wangp/.git
RUN pip install --retries 10 --timeout 120 "torch==2.10.0+cu128" "torchvision==0.25.0+cu128" "torchaudio==2.10.0+cu128" \
        --index-url "$TORCH_INDEX" \
    && pip install --retries 10 --timeout 120 -r /opt/wangp/requirements.txt \
        "fastapi>=0.115,<1" "uvicorn[standard]>=0.30,<1" \
    && python -c "import torch, fastapi; print('torch', torch.__version__)"
COPY server.py /opt/jai/server.py
RUN mkdir -p /data /opt/wangp/ckpts && chown -R wangp:wangp /opt/wangp /data /opt/jai

USER wangp
WORKDIR /opt/wangp
ENV PYTHONPATH=/opt/wangp WANGP_ROOT=/opt/wangp WANGP_DATA=/data
EXPOSE 8790
HEALTHCHECK --interval=30s --timeout=5s --start-period=180s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8790/health || exit 1
CMD ["python", "-m", "uvicorn", "--app-dir", "/opt/jai", "server:app", "--host", "0.0.0.0", "--port", "8790"]
