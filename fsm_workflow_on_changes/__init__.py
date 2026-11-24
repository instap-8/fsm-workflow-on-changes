"""Worker procesów FSM Instapa na strumieniu zmian.

Projekt workflow ma tylko konfigurację (`INSTAP_URL`, `INSTAP_KEY`, czasy - README) i katalog `handlers/`;
uruchamia go `python -m fsm_workflow_on_changes`. Handler sięga do instancji przez
`from fsm_workflow_on_changes import instap`.
"""
