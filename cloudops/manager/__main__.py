import uvicorn

uvicorn.run("cloudops.manager.service:app", host="0.0.0.0", port=8081, workers=1, limit_concurrency=32)
