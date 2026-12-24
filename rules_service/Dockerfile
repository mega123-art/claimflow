FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.168.4 uvicorn==0.58.0 pydantic==2.14.4 pyyaml==6.0.5

COPY . ./rules_service

# Do not run as the admin user
USER nobody
CMD ["uvicorn", "rules_service.app:app", "--host", "0.0.0.0", "--port", "8001"]
