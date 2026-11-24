# Biblioteka i polecenie startu są w obrazie bazowym (README biblioteki, sekcja „Obraz bazowy”).
FROM ghcr.io/instap-8/fsm-workflow-on-changes:0.1.0
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
