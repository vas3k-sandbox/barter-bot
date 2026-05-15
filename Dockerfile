FROM python:3.13-alpine

WORKDIR /app

RUN pip install uv

COPY pyproject.toml .
RUN uv sync --no-dev

COPY main.py settings.py ./

ENV PYTHONUNBUFFERED=1

CMD ["uv", "run", "python", "main.py"]
