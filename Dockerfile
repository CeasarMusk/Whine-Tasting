FROM python:3.14-slim
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* && useradd --uid 1000 --create-home app
USER app
# Only used when AI is switched on. This is the version Whine Tasting was tested with.
RUN curl -fsSL https://claude.ai/install.sh | bash -s 2.1.358
ENV PATH=/home/app/.local/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    WHINE_HOST=0.0.0.0 DISABLE_AUTOUPDATER=1
WORKDIR /app
COPY *.py config.toml ./
COPY static ./static
EXPOSE 8321
CMD ["python", "whine.py", "serve"]
