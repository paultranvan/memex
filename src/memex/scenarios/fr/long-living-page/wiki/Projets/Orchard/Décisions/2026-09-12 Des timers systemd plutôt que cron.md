---
type: decision
titre: Des timers systemd plutôt que cron
date: 2026-09-12
statut: active
---

## Contexte

Une tâche qui tourne chaque nuit peut être lancée par cron ou par un timer systemd.

## Décision

Chaque tâche est un timer systemd.

## Pourquoi

Une exécution manquée parce que le serveur était éteint est rattrapée, et la sortie de chaque exécution est dans le journal.
