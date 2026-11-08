FROM python:3.12-slim
WORKDIR /app
COPY agent/pyproject.toml agent/pyproject.toml
COPY agent/vdrgov agent/vdrgov
COPY contracts/out contracts/out
ENV VDRGOV_ARTIFACTS=/app/contracts/out
RUN pip install --no-cache-dir ./agent
ENTRYPOINT ["vdrgov"]
