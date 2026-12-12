FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# RapidOCR/OpenCV 运行库；ONNX Runtime 需要 libgomp1
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install -i "$PIP_INDEX_URL" -r requirements.txt

# 预取 RapidOCR 模型；失败不阻断构建，运行时首次识别会再试
RUN python -c "from rapidocr_onnxruntime import RapidOCR; RapidOCR()" || echo "RapidOCR 模型将在运行时首次下载"

COPY app ./app
EXPOSE 8090
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8090"]
