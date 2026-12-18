FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.lock.txt ./
RUN pip install --no-cache-dir -r requirements.lock.txt
COPY pyproject.toml ./
COPY fieldbot ./fieldbot
RUN pip install --no-deps . && useradd --uid 10001 --create-home app
COPY deploy ./deploy
USER 10001:10001
EXPOSE 3100
CMD ["python", "deploy/run_server.py"]
