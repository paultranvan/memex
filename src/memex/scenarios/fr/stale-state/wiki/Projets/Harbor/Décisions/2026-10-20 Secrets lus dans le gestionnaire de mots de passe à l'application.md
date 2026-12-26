---
type: decision
titre: Secrets lus dans le gestionnaire de mots de passe à l'application
date: 2026-10-20
statut: active
---

## Contexte

Les serveurs ont besoin de jetons et de mots de passe qui ne doivent pas traîner dans le dépôt.

## Décision

Ils sont lus dans le gestionnaire de mots de passe quand un serveur est appliqué, et écrits nulle part ailleurs.

## Pourquoi

Un dépôt est cloné sur plusieurs machines ; un secret dedans est un secret sur toutes.
