FROM huchukato/comfyui-base:cu130@sha256:3067070a486189f2afc70ca53384e867114f7772a2ef0a4ea48b6a154101898f
ENV COMFYUI_DIR=/opt/comfyui-baked HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
ENV PATH=/opt/comfyui-baked/.venv-cu130/bin:/usr/local/cuda/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
WORKDIR /opt/comfyui-baked
RUN set -eux; \
    test -f main.py; python3 -c "import torch; assert torch.version.cuda == '13.0'"; \
    git init custom_nodes/piflow; \
    git -C custom_nodes/piflow fetch --depth 1 https://github.com/Lakonik/ComfyUI-piFlow.git f259c78d494b16536626617104383ec0d88c0960; \
    git -C custom_nodes/piflow checkout --detach FETCH_HEAD; rm -rf custom_nodes/piflow/.git; \
    python3 -m pip install --no-cache-dir runpod==1.9.1 aiohttp Pillow av imageio-ffmpeg; \
    if [ -f custom_nodes/piflow/requirements.txt ]; then python3 -m pip install --no-cache-dir -r custom_nodes/piflow/requirements.txt; fi
COPY pih3_export.py /opt/comfyui-baked/custom_nodes/pih3_export/__init__.py
COPY handler.py workflow.json models-manifest.json verify_image.py /opt/serverless/
RUN timeout 180 python3 /opt/serverless/verify_image.py
ENTRYPOINT ["python3","-u","/opt/serverless/handler.py"]
