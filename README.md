# thesis-api

## Usage

### Run Locally

```commandline
uvicorn app.main:app --reload
```

### Endpoints for docs

Access OpenAPI docs

Swagger UI → http://localhost:8000/docs
ReDoc → http://localhost:8000/redoc
Health → http://localhost:8000/healthz

### Docker commands

```commandline
docker build --no-cache -t thesis-api:latest .
docker compose build --no-cache
docker compose up -d
docker compose -f docker-compose.yml -f docker-compose.dev.yml up
docker compose logs -f
docker compose down
```