"""Local evaluation server with a separate database for every test run."""

import os
import tempfile
from pathlib import Path

import uvicorn

if __name__ == "__main__":
    root = Path(os.getenv("LOCALAPPDATA") or tempfile.gettempdir()) / "TomatoLive"
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="eval-", dir=root))
    os.environ.update(
        DB=str(folder / "orders.db"),
        EVAL_ENABLED="1",
        SQLITE_SYNC="NORMAL",
        WEBHOOK_SECRET="whsec_aiopen_r2_test",
    )
    print("Evaluation database", os.environ["DB"], flush=True)
    uvicorn.run(
        "api:app",
        host="127.0.0.1",
        port=int(os.getenv("PORT", "8000")),
        access_log=False,
    )
