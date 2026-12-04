# Production container: reproducible build, invariant tests gate the image.
# Base image pinned by tag AND digest; Python deps pinned by version AND hash.
FROM python:3.12.7-slim-bookworm@sha256:60d9996b6a8a3689d36db740b49f4327be3be09a21122bd02fb8895abb38b50d

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=0 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.lock .
RUN pip install --require-hashes --no-deps -r requirements.lock

COPY pyproject.toml README.md ./
COPY src ./src
COPY tests ./tests
COPY data ./data

# The image does not build unless every unit / edge-case / invariant test passes.
RUN python -m pytest -q -p no:cacheprovider

RUN useradd --create-home --uid 10001 app && chown -R app /app
USER app

# `serve` mode: web dashboard + JSON API (docker run -p 8080:8080 IMAGE serve --host 0.0.0.0)
EXPOSE 8080

ENTRYPOINT ["python", "-m", "bondengine"]
CMD ["run", "--data", "data/sample", "--out", "out"]
