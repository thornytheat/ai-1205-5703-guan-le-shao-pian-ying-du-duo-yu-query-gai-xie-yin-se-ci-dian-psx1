FROM python:3.11-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    REED_STATE_DIR=/tmp/musical_reed_query_state \
    REED_CONFIG_PATH=/app/configs/reed_policy.json

COPY src ./src
COPY configs ./configs
COPY sample_data ./sample_data
COPY tests ./tests
COPY docs ./docs
COPY README.md ./README.md

EXPOSE 8000

CMD ["python3", "-m", "musical_reed_query.server", "--host", "0.0.0.0", "--port", "8000"]
