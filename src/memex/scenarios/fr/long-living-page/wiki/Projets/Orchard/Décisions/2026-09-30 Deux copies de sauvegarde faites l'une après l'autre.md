---
type: decision
titre: Deux copies de sauvegarde faites l'une après l'autre
date: 2026-09-30
statut: active
---

## Contexte

La sauvegarde va vers un disque local et vers un stockage objet.

## Décision

Les deux copies sont faites l'une après l'autre, chacune depuis la source, et la seconde tourne quoi qu'ait fait la première.

## Pourquoi

Un disque local plein ou absent ne doit pas laisser la nuit sans aucune sauvegarde.
