"""Entry point: `python main.py` or `uvicorn main:app --reload`."""
import uvicorn

from app.api import app  # re-exported so `uvicorn main:app` works

if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=False)
