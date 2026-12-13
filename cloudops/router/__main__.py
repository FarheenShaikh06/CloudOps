import uvicorn

uvicorn.run("cloudops.router.service:app", host="0.0.0.0", port=8080, workers=1, limit_concurrency=64)
