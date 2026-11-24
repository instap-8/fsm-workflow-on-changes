import logging

from .worker import run

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
# httpx loguje każde żądanie na INFO - przy odpytywaniu to szum.
logging.getLogger("httpx").setLevel(logging.WARNING)
run()
