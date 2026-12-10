from fastapi import FastAPI

from app.api.routes import router


app = FastAPI(title="CardAce", docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
