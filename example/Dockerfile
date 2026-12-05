# Biblioteka i polecenie startu są w obrazie bazowym (README biblioteki, sekcja „Obraz bazowy”).
FROM ghcr.io/instap-8/fsm-workflow-on-changes:0.4.1
COPY requirements.txt .
# pip check: zależność sprzeczna z biblioteką zatrzymuje build, a nie tylko ostrzega.
RUN pip install -r requirements.txt && pip check
COPY . .
