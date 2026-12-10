"""Manual probe: verify intra-op settings in every executor thread, after loading."""

import asyncio
import importlib
import json
import threading

from app.core.config import Settings
from app.services.embeddings import SentenceTransformerEmbedder, available_cpus


async def main() -> None:
    embedder = SentenceTransformerEmbedder(Settings(cache_embedding_workers=5))
    barrier = threading.Barrier(embedder.workers)
    torch = importlib.import_module("torch")

    def sample() -> dict[str, int]:
        barrier.wait(timeout=10)
        return {"native_id": threading.get_native_id(), "intraop": torch.get_num_threads()}

    try:
        await embedder.start()
        results = await asyncio.gather(
            *(
                asyncio.get_running_loop().run_in_executor(embedder.scheduler.executor, sample)
                for _ in range(embedder.workers)
            )
        )
        print(json.dumps({"available_cpus": available_cpus(), "workers": results}))
    finally:
        await embedder.close()


if __name__ == "__main__":
    asyncio.run(main())
