FROM python:3.12-slim

# Package index: pypi.org by default. Point it at your organisation's Azure Artifacts feed (upstream = PyPI) when
# public PyPI is blocked, e.g. --build-arg PIP_INDEX_URL=https://pkgs.dev.azure.com/<org>/<project>/_packaging/<feed>/pypi/simple/
ARG PIP_INDEX_URL=https://pypi.org/simple/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080 PIP_INDEX_URL=${PIP_INDEX_URL} \
    PYTHON_ENVIRONMENT=Production

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py agent-prompt.txt ToolingManifest.json ./
COPY tools ./tools

RUN useradd --uid 10001 --no-create-home app
USER app
EXPOSE 8080
CMD ["python", "start.py"]
