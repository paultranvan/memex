---
type: decision
titre: La chaîne de fabrication demande avant de fusionner
date: 2026-11-10
statut: active
---

## Contexte

La chaîne de fabrication peut ouvrir et relire une pull request sans personne.

## Décision

Elle ne fusionne jamais seule : un message avec un bouton arrive dans Telegram, et la fusion l'attend.

## Pourquoi

Une relecture par un agent attrape les erreurs, pas un changement dont personne ne voulait.
