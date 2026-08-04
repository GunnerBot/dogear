FROM python:3.11-slim

WORKDIR /app

# Copy the package before installing: the flat layout pins packages = ["app",
# "app.routers"], so setuptools needs the `app/` dir present at build time.
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir .

COPY alembic.ini ./
COPY alembic ./alembic

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
