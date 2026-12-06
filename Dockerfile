FROM python:3.12-slim
# libltdl7 + Kerberos libs are runtime dependencies of the mssql-python driver on Debian.
RUN apt-get update && apt-get install -y --no-install-recommends libltdl7 libkrb5-3 libgssapi-krb5-2 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY data/invitations ./data/invitations
COPY data/runs ./data/runs
RUN uv sync --frozen --no-dev && useradd -r -u 10001 app
USER app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["uvicorn", "biddesk.api:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
