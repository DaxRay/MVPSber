FROM python:3.11-slim
WORKDIR /lab
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY banklab /lab/banklab
COPY web /lab/web
COPY scripts /lab/scripts
COPY research-lock.json /lab/research-lock.json
COPY upstream /lab/upstream
RUN mkdir -p /lab/data/runtime /lab/data/runs
CMD ["python", "-m", "banklab.bank", "--host", "0.0.0.0", "--port", "8000"]
