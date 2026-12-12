FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
WORKDIR /app
COPY crm/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY crm /app/crm
USER 10001:10001
CMD ["uvicorn", "crm.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
