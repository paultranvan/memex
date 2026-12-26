---
type: decision
titre: Page d'état générée en fichier statique
date: 2026-09-05
statut: active
---

## Contexte

La page d'état est ce qu'on ouvre quand quelque chose ne va pas.

## Décision

C'est un seul fichier statique, refait après chaque tour de contrôles.

## Pourquoi

Elle doit rester lisible quand la base, le serveur d'application et tout le reste sont en panne.
