# Obraz bazowy projektów workflow: biblioteka i polecenie startu. Projekt dokłada w /app
# katalog handlers/ (i lib/) - README, sekcja „Obraz bazowy”.
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1
# Także dla `pip install -r requirements.txt` w projektach: bez cache w warstwie i bez ostrzeżeń
# o roocie i nowej wersji pip w logu buildu.
ENV PIP_NO_CACHE_DIR=1 PIP_ROOT_USER_ACTION=ignore PIP_DISABLE_PIP_VERSION_CHECK=1
# Źródła tylko na czas instalacji (rw: pip buduje w katalogu, zapis przepada), w obrazie
# zostaje sama zainstalowana paczka.
RUN --mount=type=bind,source=.,target=/src,rw pip install /src
WORKDIR /app
CMD ["python", "-m", "fsm_workflow_on_changes"]
