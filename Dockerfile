FROM python:3.12-slim AS build
WORKDIR /app
COPY pyproject.toml ./
COPY gateway ./gateway
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY --from=build /install /usr/local
COPY gateway ./gateway
COPY config ./config
RUN useradd --uid 1000 --create-home gateway
USER gateway
EXPOSE 8000
# PORT lets PaaS hosts choose the port; defaults to 8000.
CMD ["sh", "-c", "exec uvicorn gateway.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
